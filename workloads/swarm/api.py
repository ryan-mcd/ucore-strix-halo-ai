#!/usr/bin/python3 -I
"""Authenticated Chat Completions adapter for the paired swarm."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.client import HTTPException
import base64
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import sys
import threading
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import activity
import coordinator
import swarm

MODEL = swarm.SWARM_MODELS[None]
MUSE_MODEL = swarm.SWARM_MODELS['muse']
QWEN_MODEL = swarm.SWARM_MODELS['qwen4']
PORT = 9071
MAX_OUTPUT = swarm.COORDINATOR_OUTPUT


def worker_profiles(catalog):
    """Resolve the alias at startup so a failed request cannot change engines."""
    profiles = {}
    for engine, model in swarm.SWARM_MODELS.items():
        worker, slots = swarm.select_worker(engine, catalog)
        if slots:
            profiles[model] = (slots, worker)
    if swarm.MUSE_POOL_ID in catalog['models']:
        if (swarm.muse_limit(catalog) != 4 or
                catalog['models'][swarm.MUSE_POOL_ID] != swarm.muse_pool_spec()):
            raise ValueError('Expected the four-lane libosmos pool')
        profiles[swarm.ALL_MUSE_MODEL] = (4, swarm.MUSE_POOL)
    return profiles


def parse(body, profiles):
    if (not isinstance(body, dict) or not isinstance(body.get('model'), str)
            or body['model'] not in profiles):
        raise ValueError('Unknown swarm model')
    stream = body.get('stream', False)
    limit = body.get('max_completion_tokens', body.get('max_tokens', MAX_OUTPUT))
    options = body.get('stream_options', {})
    if options is None:
        options = {}
    if (type(stream) is not bool or not isinstance(options, dict) or
            type(limit) is not int or limit < 1 or body.get('n', 1) != 1):
        raise ValueError('Expected a single completion with a positive token budget')
    if body.get('response_format') not in (None, {'type': 'text'}):
        raise ValueError('Structured response formats are unsupported')
    messages = coordinator.history(body.get('messages'))
    return (body['model'], messages, *coordinator.client_tools(body), min(limit, MAX_OUTPUT), stream,
            options.get('include_usage') is True)


class Server(ThreadingHTTPServer):
    def __init__(self, port, key, client_key, view_key, profiles, history):
        self.authorization = ('Bearer ' + key).encode()
        self.viewer = b'Basic ' + base64.b64encode(('viewer:' + view_key).encode())
        self.history = history
        self.next_cleanup = time.monotonic() + 3600
        self.client_key = client_key
        self.profiles = profiles
        self.busy = threading.Lock()
        super().__init__(('127.0.0.1', port), Handler)

    def service_actions(self):
        if time.monotonic() >= self.next_cleanup:
            self.next_cleanup = time.monotonic() + 3600
            try:
                self.history.prune()
            except sqlite3.Error:
                print('Swarm history cleanup failed', file=sys.stderr)

    def handle_error(self, request, client_address):
        # Do not print tracebacks containing request content.
        print('Swarm connection failed', file=sys.stderr)


class Handler(BaseHTTPRequestHandler):
    timeout = 15
    streaming = False

    def log_message(self, *args):
        pass

    def reply(self, code, value):
        data = json.dumps(value).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def error(self, code, message):
        payload = dict(error=dict(message=message, code=code,
                                  type='invalid_request_error' if code < 500 else 'server_error'))
        if self.streaming:
            self.event(payload)
        else:
            self.reply(code, payload)

    def authorized(self, path):
        token = self.headers.get('Authorization', '').encode()
        if not secrets.compare_digest(token, self.server.authorization):
            self.error(401, 'Invalid backend credential')
        elif self.path != path:
            self.error(404, 'Unknown endpoint')
        else:
            return True
        return False

    def do_GET(self):
        if self.path.partition('?')[0] in ('/activity', '/activity.json'):
            return self.activity()
        if self.authorized('/v1/models'):
            self.reply(200, dict(object='list', data=[
                dict(id=model, object='model', created=0, owned_by='ai-box')
                for model in self.server.profiles]))

    def activity(self):
        if not secrets.compare_digest(self.headers.get('Authorization', '').encode(), self.server.viewer):
            self.send_response(401)
            self.send_header('WWW-Authenticate', 'Basic realm="Swarm activity"')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        path, _, query = self.path.partition('?')
        if query and not re.fullmatch(r'before=[1-9][0-9]{0,17}', query):
            return self.error(400, 'Invalid history cursor')
        before = int(query[7:]) if query else None
        try:
            rows, older = self.server.history.page(before)
        except sqlite3.Error:
            return self.error(503, 'Activity history unavailable')
        html = path == '/activity'
        data = activity.dashboard(rows, before, older) if html else json.dumps(rows).encode()
        self.send_response(200)
        if older:
            self.send_header('Link', f'<{path}?before={older}>; rel="next"')
        self.send_header('Content-Type', 'text/html; charset=utf-8' if html else 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if not self.authorized('/v1/chat/completions'):
            return
        if not self.server.busy.acquire(blocking=False):
            return self.error(429, 'Another swarm is running')
        try:
            self.handle_chat()
        finally:
            self.server.busy.release()

    def handle_chat(self):
        try:
            if 'Transfer-Encoding' in self.headers or self.headers.get_content_type() != 'application/json':
                raise ValueError
            size = int(self.headers['Content-Length'])
            if size > swarm.MAX_BODY:
                return self.error(413, 'Request exceeds the 8 MiB gateway limit')
            if size <= 0:
                raise ValueError
            body = json.loads(self.rfile.read(size))
        except (TypeError, ValueError, RecursionError):
            return self.error(400, 'Expected a JSON body with Content-Length')
        try:
            request = parse(body, self.server.profiles)
            del body
        except ValueError as exc:
            return self.error(400, str(exc))
        try:
            self.generate(*request)
        except swarm.TooLarge as exc:
            self.error(413, str(exc))
        except TimeoutError:
            self.error(504, 'Swarm timed out')
        except (OSError, HTTPException, ValueError, KeyError, TypeError, IndexError, RecursionError):
            self.error(502, 'Swarm failed to complete the task')

    def event(self, data):
        self.wfile.write(b'data: ' + json.dumps(data).encode() + b'\n\n')

    def generate(self, model, messages, tools, choice, parallel, limit, stream, include_usage):
        slots, worker = self.server.profiles[model]
        base = dict(id='chatcmpl-' + uuid.uuid4().hex, created=int(time.time()), model=model,
                    object='chat.completion.chunk' if stream else 'chat.completion')
        context = swarm.worker_context(worker, slots)
        deadline = time.monotonic() + swarm.SWARM_DEADLINE

        def chunk(delta, reason=None):
            self.event(dict(base, choices=[dict(index=0, delta=delta, finish_reason=reason)]))

        def begin():
            if time.monotonic() >= deadline:
                raise TimeoutError
            if not self.streaming:
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Cache-Control', 'no-cache')
                self.end_headers()
                self.streaming = True
                chunk(dict(role='assistant'))

        def emit(text):
            begin()
            chunk(dict(content=text))

        trace = activity.Trace(base['id'], model, worker, slots)
        self.server.history.add(trace)
        status = 'failed'
        try:
            message, reason, usage = coordinator.generate(
                self.server.client_key, messages, tools, choice, parallel,
                slots, limit, deadline, emit if stream else None, worker, context, trace)
            status = reason
        finally:
            trace.finish(status)
            try:
                self.server.history.save(trace.snapshot())
            except sqlite3.Error:
                # A storage failure must not turn a successful tool call into a retry.
                print('Swarm history write failed', file=sys.stderr)
        if stream:
            begin()
            for index, call in enumerate(message.get('tool_calls', [])):
                chunk(dict(tool_calls=[dict(call, index=index)]))
            chunk({}, reason)
            if include_usage:
                self.event(dict(base, choices=[], usage=usage))
            self.wfile.write(b'data: [DONE]\n\n')
        else:
            self.reply(200, dict(base, usage=usage, choices=[
                dict(index=0, message=message, finish_reason=reason)]))


if __name__ == '__main__':
    if os.geteuid() == 0:
        sys.exit('Run as the serving account')
    location = Path.home() / '.config/ai-box'
    catalog = json.loads((location / 'llama-swap/config.json').read_text())
    if catalog.get('coResident') != [swarm.NEMO, swarm.WORKER_ID]:
        sys.exit('Configure the NemoChonk and Qwen4 pair first')
    keys = []
    for name in ('swarm-key', 'swarm-client-key', 'swarm-view-key'):
        path = location / 'bifrost' / name
        if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
            sys.exit('Expected private swarm credentials')
        keys.append(path.read_text().strip())
    if min(map(len, keys)) < 32 or len(set(keys)) != len(keys):
        sys.exit('Invalid swarm credentials')
    history = activity.History(Path.home() / '.local/share/ai-box/swarm/activity.db')
    try:
        with Server(PORT, *keys, worker_profiles(catalog), history) as server:
            server.serve_forever()
    finally:
        history.close()
