"""Opt-in rootless smoke test. Requires Podman, Bifrost and free ports 10001–10003."""
import contextlib
import fcntl
import http.client
import http.server
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

SCRIPT = Path(__file__).resolve()
sys.path.insert(0, str(SCRIPT.parents[1] / 'system_files/usr/share/ai-box'))
import bifrost
import llama_swap

BACKEND = 'dummy-backend-key-for-local-tests-only'
CLIENT = 'sk-bf-dummy-client-key-for-local-tests-only'


class Engine(http.server.BaseHTTPRequestHandler):
    def reply(self, code, body):
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_GET(self):
        self.reply(200 if self.path == '/ready' else 404, {})

    def do_POST(self):
        model = sys.argv[2]
        with (Path.home() / 'calls').open('a') as f:
            f.write(model + ' ' + self.path + '\n')
        if self.headers.get('Authorization') != 'Bearer ' + BACKEND:
            return self.reply(401, {})
        data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if data['model'] != model:
            return self.reply(400, {})
        if data.get('stream'):
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            if self.path == '/v1/responses':
                for index, event in enumerate(('response.created', 'response.completed')):
                    payload = {'type': event, 'sequence_number': index, 'response': {
                        'id': 'resp_test', 'object': 'response', 'model': model, 'output': [],
                        'status': 'completed' if index else 'in_progress'}}
                    self.wfile.write(f'event: {event}\ndata: {json.dumps(payload)}\n\n'.encode())
            else:
                payload = {'id': 'test', 'object': 'chat.completion.chunk', 'model': model,
                           'choices': [{'index': 0, 'delta': {'content': 'OK'}, 'finish_reason': 'stop'}]}
                self.wfile.write(f'data: {json.dumps(payload)}\n\ndata: [DONE]\n\n'.encode())
            return
        if self.path == '/v1/responses':
            return self.reply(200, {'id': 'resp_test', 'object': 'response', 'model': model,
                                    'status': 'completed', 'output': []})
        if self.path == '/v1/embeddings':
            return self.reply(200, {'object': 'list', 'model': model, 'data': [
                {'object': 'embedding', 'index': 0, 'embedding': [0.25, 0.5]}]})
        self.reply(200, {'id': 'test', 'object': 'chat.completion', 'model': model, 'choices': [
            {'index': 0, 'message': {'role': 'assistant', 'content': model}, 'finish_reason': 'stop'}]})

    def log_message(self, *args):
        pass


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def request(port, path, key=None, body=None):
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=15)
    try:
        headers = {'Content-Type': 'application/json'}
        if key:
            headers['Authorization'] = 'Bearer ' + key
        conn.request('POST' if body else 'GET', path, json.dumps(body) if body else None, headers)
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


@contextlib.contextmanager
def service(args, env, port):
    process = subprocess.Popen(args, env=env, cwd=env['HOME'], stdout=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline and process.poll() is None:
            try:
                if request(port, '/health')[0] == 200:
                    break
            except ConnectionError:
                pass
            time.sleep(0.1)
        else:
            raise RuntimeError('Fixture service failed to start')
        yield
    finally:
        process.terminate()
        process.wait(timeout=20)


@contextlib.contextmanager
def container(home, port):
    with patch.object(Path, 'home', return_value=home), \
            patch.object(llama_swap, 'MODEL_DIR', home / 'models'), \
            patch.object(llama_swap, 'runtime', return_value=home / 'runtime'):
        if llama_swap.check():
            raise RuntimeError('Upstream validation failed')
        llama_swap.prepare()
        root = llama_swap.runtime()
    assert (root / 'listen.env').read_text().splitlines() == [
        f'AI_BOX_SWAP_PORT={port}', 'AI_BOX_SWAP_ENGINES=10001-10003']
    # A disposable container with the same pin, mount and restrictions. Leave
    # the host user manager and any installed Quadlets alone.
    cid = subprocess.check_output([
        'podman', 'run', '--rm', '-d', '--pull=never', '--userns=keep-id',
        '--network=pasta:--no-map-gw,--map-guest-addr,none,-T,10001-10003,--host-lo-to-ns-lo,--splice-only',
        f'--publish=127.0.0.1:{port}:8080',
        '--read-only', '--cap-drop=all', '--security-opt=no-new-privileges', '--http-proxy=false',
        '--no-healthcheck', '--entrypoint=/app/llama-swap',
        '-v', f'{root}/router:{llama_swap.MOUNT}:ro,Z', llama_swap.image(),
        '-config', str(llama_swap.MOUNT / 'config.yaml'), '-listen', '127.0.0.1:8080'
    ], text=True).strip()
    try:
        with service([sys.executable, SCRIPT, 'engines'], {'HOME': str(home)}, port):
            yield
    finally:
        subprocess.run(['podman', 'stop', '--ignore', '--time=10', cid], check=True,
                       stdout=subprocess.DEVNULL)


def test(home):
    for engine_port in range(llama_swap.FIRST_PORT, llama_swap.FIRST_PORT + 3):
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(('127.0.0.1', engine_port))
            probe.listen()
    router, gateway = free_port(), free_port()
    while gateway == router:
        gateway = free_port()
    route = {'port': router, 'providers': {
        'local-agent': {'models': ['alpha', 'beta'], 'requests': [
            'chat_completion', 'chat_completion_stream', 'responses', 'responses_stream']},
        'local-chat': {'models': ['alpha'], 'requests': ['chat_completion']},
        'local-vector': {'models': ['vector'], 'requests': ['embedding']},
    }}
    catalog = {'models': {m: {'cmd': f'{sys.executable} "{SCRIPT}" engine {m} ${{PORT}}',
                               'checkEndpoint': '/ready'} for m in ('alpha', 'beta', 'vector')}}
    env = {'HOME': str(home), 'PATH': '/usr/bin:/usr/sbin'}
    root = home / '.config/ai-box'
    root.mkdir(parents=True)
    (home / 'models').mkdir(mode=0o700)
    (root / 'api-key').write_text(BACKEND)
    (root / 'bifrost-backend.json').write_text(json.dumps(route))
    (root / 'llama-swap').mkdir()
    (root / 'llama-swap/config.json').write_text(json.dumps(catalog))
    calls = home / 'calls'
    calls.touch()
    bifrost_env = dict(env, AI_BOX_BACKEND_KEY=BACKEND, AI_BOX_BIFROST_KEY=CLIENT,
                       AI_BOX_BIFROST_ADMIN_PASSWORD='dummy-admin-password-for-tests-only',
                       AI_BOX_BIFROST_ENCRYPTION_KEY='a' * 32, GOMEMLIMIT='450MiB')
    gateway_cmd = [bifrost.BINARY, '-app-dir', str(home), '-host', '127.0.0.1',
                   '-port', str(gateway), '-log-level', 'error']
    # Exercise a transition from the old wildcard route with the same config store.
    (home / 'config.json').write_text(json.dumps(bifrost.configuration(router)))
    with service(gateway_cmd, bifrost_env, gateway):
        assert request(gateway, '/health')[0] == 200
    (home / 'config.json').write_text(json.dumps(bifrost.configuration(**route)))
    with container(home, router), \
         service(gateway_cmd, bifrost_env, gateway):
        for port, wrong in ((router, CLIENT), (gateway, BACKEND)):
            for key in (None, wrong):
                assert request(port, '/v1/models', key)[0] in (401, 403)
        assert request(router, '/running', BACKEND)[0] == 403
        operator = (home / '.config/ai-box/llama-swap/operator-key').read_text().strip()
        assert request(router, '/running', operator)[0] == 200
        assert request(router, '/metrics', operator)[0] == 200
        assert request(router, '/v1/models', operator)[0] == 403
        status, body = request(gateway, '/v1/models', CLIENT)
        assert status == 200, (status, body)
        ids = {m['id'] for m in json.loads(body)['data']}
        assert ids == {'local-agent/alpha', 'local-agent/beta', 'local-chat/alpha',
                       'local-vector/vector'}, ids
        chat = {'messages': [{'role': 'user', 'content': 'test'}]}
        for path, data in [
                ('chat/completions', dict(chat, model='local-agent/vector')),
                ('chat/completions', dict(chat, model='local-chat/beta')),
                ('chat/completions', dict(chat, model='local/alpha')),
                ('chat/completions', dict(chat, model='local-vector/vector')),
                ('responses', {'model': 'local-vector/vector', 'input': 'test'}),
                ('embeddings', {'model': 'local-agent/alpha', 'input': 'test'})]:
            status, body = request(gateway, '/v1/' + path, CLIENT, data)
            assert status >= 400 and not calls.read_text(), (path, status, body)
        # This Bifrost version translates Responses when only Chat is available.
        status, body = request(gateway, '/v1/responses', CLIENT,
                               {'model': 'local-chat/alpha', 'input': 'test'})
        assert status == 200 and calls.read_text().splitlines() == ['alpha /v1/chat/completions'], body
        for path, model, data in [
                ('chat/completions', 'local-agent/alpha', chat),
                ('chat/completions', 'local-chat/alpha', chat),
                ('chat/completions', 'local-agent/alpha', dict(chat, stream=True)),
                ('responses', 'local-agent/beta', {'input': 'test', 'store': False}),
                ('responses', 'local-agent/beta', {'input': 'test', 'store': False, 'stream': True}),
                ('embeddings', 'local-vector/vector', {'input': 'test'}),
                ('chat/completions', 'local-agent/alpha', chat)]:
            status, body = request(gateway, '/v1/' + path, CLIENT, dict(data, model=model))
            assert status == 200, (path, status, body)
            assert calls.read_text().splitlines()[-1] == model.split('/')[1] + ' /v1/' + path
            if data.get('stream'):
                expected = b'response.completed' if path == 'responses' else b'OK'
                assert expected in body, body
        assert (home / 'starts').read_text().splitlines() == ['alpha', 'beta', 'vector', 'alpha']
        status, raw = request(router, '/api/metrics/activity', operator)
        activity = json.loads(raw)
        assert status == 200 and activity['total'] > 1
        assert all(not item['has_capture'] for item in activity['data'])
    print('Bifrost and llama-swap passed authentication, scoped model routing and switching.')


if __name__ == '__main__':
    os.umask(0o077)
    if sys.argv[1:2] == ['engine']:
        # Simulate one shared GPU. Starting before the old engine exits must fail.
        with (Path.home() / 'starts').open('a') as starts:
            fcntl.flock(starts, fcntl.LOCK_EX | fcntl.LOCK_NB)
            starts.write(sys.argv[2] + '\n')
            starts.flush()
            http.server.HTTPServer(('127.0.0.1', int(sys.argv[3])), Engine).serve_forever()
    elif sys.argv[1:2] == ['engines']:
        llama_swap.runtime = lambda: Path.home() / 'runtime'
        llama_swap.MODEL_DIR = Path.home() / 'models'
        sys.exit(llama_swap.main())
    else:
        if os.geteuid() == 0:
            raise SystemExit('Run as a non-root test account')
        with tempfile.TemporaryDirectory() as temporary:
            test(Path(temporary))
