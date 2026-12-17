"""Exercise the installed gateway with a simulated private inference host.

Run with unshare --user --map-root-user --net python3 scripts/check_remote_bifrost.py
"""
import http.server
import json
from pathlib import Path
import subprocess
import tempfile
import threading

from check_llama_swap import BACKEND, CLIENT, SCRIPT, bifrost, free_port, request, service

REMOTE = 'synthetic-remote-secret-for-routing-fixture'


class Backend(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        model = body['model']
        self.server.calls.append((self.path, model))
        if self.headers.get('Authorization') != 'Bearer ' + self.server.key:
            self.send_error(401)
            return
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(json.dumps({
            'id': 'test', 'model': model, 'object': 'chat.completion',
            'choices': [{'index': 0, 'finish_reason': 'stop',
                         'message': {'role': 'assistant', 'content': model}}]
        }).encode())


def check(home):
    route = json.loads((SCRIPT.parents[1] / 'examples/routes/remote-coding.json').read_text())
    address = route['remotes']['cuda-coding']['address']
    links = json.loads(subprocess.check_output(['ip', '-json', 'link', 'show']))
    if len(links) != 1 or links[0]['ifname'] != 'lo' or 'UP' in links[0]['flags']:
        raise RuntimeError('Run this fixture inside a fresh network namespace')
    subprocess.run(['ip', 'link', 'set', 'lo', 'up'], check=True)
    subprocess.run(['ip', 'address', 'add', address + '/32', 'dev', 'lo'], check=True)
    gateway = free_port()
    env = dict(HOME=str(home), PATH='/usr/bin:/usr/sbin',
               AI_BOX_BACKEND_KEY=BACKEND, AI_BOX_BIFROST_KEY=CLIENT,
               AI_BOX_BIFROST_ADMIN_PASSWORD='dummy-admin-password-for-tests-only',
               AI_BOX_BIFROST_ENCRYPTION_KEY='a' * 32, AI_BOX_REMOTE_CUDA_CODING_KEY=REMOTE)
    (home / 'config.json').write_text(json.dumps(bifrost.configuration(**route)))
    cmd = [bifrost.BINARY, '-app-dir', str(home), '-host', '127.0.0.1',
           '-port', str(gateway), '-log-level', 'error']
    with http.server.HTTPServer(('127.0.0.1', route['port']), Backend) as local, \
            http.server.HTTPServer((address, route['remotes']['cuda-coding']['port']), Backend) as remote:
        for server, key in ((local, BACKEND), (remote, REMOTE)):
            server.key, server.calls = key, []
            threading.Thread(target=server.serve_forever, daemon=True).start()
        with service(cmd, env, gateway):
            path = '/v1/chat/completions'
            for model, allowed in [('cuda-coding/qwen4-35b-a3b', False),
                                   ('local-agent/coding-model', False),
                                   ('cuda-coding/coding-model', True),
                                   ('local-agent/inkling-2-mini', True)]:
                status, data = request(gateway, path, CLIENT, {
                    'model': model, 'messages': [{'role': 'user', 'content': 'test'}]})
                assert status == 200 if allowed else status >= 400, (model, status, data)
            assert local.calls == [(path, 'inkling-2-mini')], local.calls
            assert remote.calls == [(path, 'coding-model')], remote.calls
        for server in (local, remote):
            server.shutdown()
    print('Bifrost routed to separate local and remote addresses with isolated credentials and model grants.')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as directory:
        check(Path(directory))
