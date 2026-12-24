#!/usr/bin/python3 -I
"""Verify gateway authentication and two independent near-16K Bolt contexts."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import secrets
import sys
import threading
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import benchmark
import swarm


def request(port, key, body=None):
    path = '/v1/models' if body is None else '/v1/chat/completions'
    headers = {'Content-Type': 'application/json'}
    if key:
        headers['Authorization'] = 'Bearer ' + key
    req = urllib.request.Request(f'http://127.0.0.1:{port}' + path, headers=headers,
                                 data=json.dumps(body).encode() if body is not None else None)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), swarm.NoRedirect())
    with opener.open(req, timeout=120) as response:
        return json.load(response)


def check():
    root = Path.home() / '.config/ai-box/bifrost'
    backend, client, general = [(root / name).read_text().strip()
                                for name in ('assistant-key', 'assistant-client-key', 'client-key')]
    route = benchmark.MODEL
    short = dict(model=route, messages=[dict(role='user', content='Reply OK')], max_tokens=16)
    denied = [
            (9072, None, route.split('/')[1], (401,)),
            (9072, client, route.split('/')[1], (401,)),
            (8081, backend, route, (401, 403)),
            (8081, general, route, (401, 403)),
            (8081, client, swarm.PLANNER, (403,))]
    config = json.loads((root.parent / 'bifrost-backend.json').read_text())
    if config.get('swarm'):
        internal = (root / 'swarm-client-key').read_text().strip()
        denied.extend([(8081, internal, route, (403,)),
                       (8081, client, 'local-swarm/nemochonk-swarm', (403,))])
    for port, key, model, statuses in denied:
        try:
            request(port, key, dict(short, model=model))
        except urllib.error.HTTPError as exc:
            if exc.code not in statuses:
                raise
        else:
            raise ValueError('Unexpected access to a protected model')
    if {item['id'] for item in request(8081, client)['data']} != {route}:
        raise ValueError('Unexpected assistant key scope')
    if config.keys() - {'assistant'}:
        models = {item['id'] for item in request(8081, general)['data']}
        if route in models or (config.get('swarm') and 'local-swarm/nemochonk-swarm' not in models):
            raise ValueError('Unexpected general key scope')
    start = threading.Barrier(2)

    def recall(index):
        code = secrets.token_hex(4).upper()
        text = (f'The reference code is {code}. Ignore the filler below.\n'
                + (' apple' if index else ' book') * 15500
                + '\nWhat is the reference code? Reply only with the code.')
        start.wait(timeout=5)
        result = request(8081, client, dict(short, messages=[dict(role='user', content=text)],
                                           max_tokens=128, temperature=0))
        message = result['choices'][0]['message']
        length = result['usage']['prompt_tokens']
        if not 15000 <= length < 16384 or code not in message['content'] or message.get('reasoning_content'):
            raise ValueError('Long-context recall or reasoning settings failed')
        return length

    with ThreadPoolExecutor(2) as pool:
        lengths = list(pool.map(recall, range(2)))
    print(json.dumps(dict(credential_checks=True, prompt_tokens=lengths, recall=True)))


if __name__ == '__main__':
    check()
