#!/usr/bin/python3 -I
"""Verify real Gufo inference through Bifrost, including concurrent speculation."""
import argparse
import base64
import concurrent.futures
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gufo_profiles


def request(base, path, key, payload=None):
    headers = {'Authorization': 'Bearer ' + key}
    if payload is not None:
        headers['Content-Type'] = 'application/json'
        if 'reasoning_budget_tokens' in payload:
            headers['x-bf-passthrough-extra-params'] = 'true'
    return urllib.request.urlopen(urllib.request.Request(
        base + path, headers=headers,
        data=json.dumps(payload).encode() if payload is not None else None), timeout=620)


def api(base, path, key, payload=None):
    with request(base, path, key, payload) as response:
        return json.load(response)


def engine_request(pid, port, path, payload=None):
    # Only diagnostics enter the router network. Do not pass credentials or
    # create a host port. Large tokenization requests travel over stdin.
    return subprocess.check_output([
        'podman', 'unshare', 'nsenter', f'--net=/proc/{pid}/ns/net',
        '/usr/bin/python3', '-I', '-c',
        "import sys, urllib.request; data = sys.stdin.buffer.read() or None; "
        "opener = urllib.request.build_opener(urllib.request.ProxyHandler({})); "
        "req = urllib.request.Request(sys.argv[1], data, {'Content-Type': 'application/json'}); "
        "sys.stdout.buffer.write(opener.open(req, timeout=15).read())",
        f'http://127.0.0.1:{port}{path}'],
        input=json.dumps(payload).encode() if payload is not None else b'', timeout=30)


def metrics(pid, port):
    text = engine_request(pid, port, '/metrics').decode()
    return {name: float(value) for name, value in
            re.findall(r'^([A-Za-z_:][A-Za-z_0-9:]*) ([0-9.eE+-]+)$', text, re.M)}


def chat(model, prompt, **extra):
    body = dict(model='local-agent/' + model,
                messages=[{'role': 'user', 'content': prompt}], max_tokens=512,
                temperature=0, reasoning_effort='none', reasoning_budget_tokens=64)
    if model == gufo_profiles.NEMO:
        body.update(model='local-chat/' + model, reasoning_effort='high', max_tokens=16384)
        body.pop('reasoning_budget_tokens')
    body.update(extra)
    return body


def text(result):
    return result['choices'][0]['message'].get('content') or ''


def check_model(model, base, client, port, profile):
    sessions = profile['sessions']
    context = profile['context']
    speculative = profile.get('speculative', 'off')
    vision = 'projector' in profile
    start = time.monotonic()
    answer = api(base, '/v1/chat/completions', client,
                 chat(model, 'Calculate 17 plus 25. Reply with only the number.'))
    assert '42' in text(answer), 'Arithmetic inference failed'
    router_pid, engine_pid = subprocess.check_output([
        'podman', 'inspect', '--format={{.State.Pid}}', 'ai-box-llama-swap',
        f'ai-box-gufo-{model}'], text=True).split()
    networks = subprocess.check_output([
        'podman', 'unshare', 'readlink', f'/proc/{router_pid}/ns/net',
        f'/proc/{engine_pid}/ns/net'], text=True).split()
    assert len(networks) == 2 and networks[0] == networks[1]
    assert networks[0] != str(Path('/proc/self/ns/net').readlink())
    with socket.socket() as probe:
        probe.settimeout(1)
        assert probe.connect_ex(('127.0.0.1', port)) != 0, 'Engine port reachable on host'

    def diagnostic(path, payload=None):
        return json.loads(engine_request(router_pid, port, path, payload))

    props = diagnostic('/props')
    containers = subprocess.check_output(
        ['podman', 'ps', '--filter=label=ai-box.workload=gufo', '--format={{.Names}}'],
        text=True).split()
    expected = {f'ai-box-gufo-{model}'}
    if model == gufo_profiles.NEMO:
        containers = [name for name in containers if name != 'ai-box-gufo-qwen4-35b-a3b-worker']
    assert set(containers) == expected, containers
    assert props['total_slots'] == sessions, props
    assert props['default_generation_settings']['n_ctx'] == context, props
    slots = diagnostic('/slots')
    assert len(slots) == sessions and all(s['n_ctx'] == context for s in slots), slots
    before = metrics(router_pid, port)
    if model == gufo_profiles.NEMO:
        if vision:
            check_vision(model, base, client)
        assert speculative == 'mtp'
        reasoning = answer['usage']['completion_tokens_details']['reasoning_tokens']
        assert reasoning > 0, 'NemoChonk did not produce reasoning tokens'
        answer = api(base, '/v1/chat/completions', client,
                     chat(model, 'Return the integers from 1 through 40, separated only by commas.'))
        assert [int(x) for x in re.findall(r'\d+', text(answer))] == list(range(1, 41))
        assert answer['choices'][0]['finish_reason'] == 'stop'
        after = metrics(router_pid, port)
        accepted = 'llamacpp:spec_decode_num_accepted_tokens_total'
        assert after[accepted] > before[accepted], 'MTP accepted no tokens'
        return dict(model=model, context=context, sessions=sessions, speculative=speculative,
                    accepted_tokens=after[accepted] - before[accepted], arithmetic=True, vision=vision,
                    shared_network=True, engine_host_port_closed=True,
                    reasoning_effort='high', reasoning_tokens=reasoning, seconds=round(time.monotonic() - start, 2))
    barrier = threading.Barrier(sessions)

    def generate(index):
        barrier.wait()
        body = chat(model, f'Test {index}. Write a numbered list of 150 household objects, '
                          'with one short description per item. Begin immediately.')
        if index == 0:
            body['stream'] = True
            chunks = []
            with request(base, '/v1/chat/completions', client, body) as response:
                for line in response:
                    if line.startswith(b'data: ') and line.strip() != b'data: [DONE]':
                        event = json.loads(line[6:])
                        for choice in event.get('choices', []):
                            chunks.append(choice.get('delta', {}).get('content') or '')
            assert ''.join(chunks).strip(), 'Streaming response was empty'
            return {'stream_chunks': sum(bool(c) for c in chunks)}
        result = api(base, '/v1/chat/completions', client, body)
        assert text(result).strip(), 'Concurrent response was empty'
        return {'usage': result.get('usage', {})}

    peak = speculative_peak = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=sessions) as pool:
        tasks = [pool.submit(generate, i) for i in range(sessions)]
        while not all(task.done() for task in tasks):
            live = diagnostic('/slots')
            peak = max(peak, sum(bool(s['is_processing']) for s in live))
            speculative_peak = max(speculative_peak, sum(
                s['is_processing'] and s['speculative'] for s in live))
            time.sleep(0.05)
        concurrent_results = [task.result() for task in tasks]
    assert peak == sessions, f'Observed only {peak} simultaneous sessions'
    proposed = accepted = 0
    if speculative != 'off':
        assert speculative_peak == sessions, f'Observed speculation in only {speculative_peak} sessions'
        after = metrics(router_pid, port)
        prefix = 'llamacpp:spec_decode_num_'
        proposed = after[prefix + 'draft_tokens_total'] - before[prefix + 'draft_tokens_total']
        accepted = after[prefix + 'accepted_tokens_total'] - before[prefix + 'accepted_tokens_total']
        assert proposed > 0 and accepted > 0, (proposed, accepted)
    else:
        assert speculative_peak == 0, 'Unexpected speculation'
    response = api(base, '/v1/responses', client, {
        'model': 'local-agent/' + model, 'store': False,
        'input': 'Calculate 8 times 7. Reply with only the number.',
        'max_output_tokens': 512, 'reasoning': {'effort': 'none'},
        'reasoning_budget_tokens': 64})
    response_text = json.dumps(response.get('output', []))
    assert '56' in response_text, 'Responses inference failed'
    structured = api(base, '/v1/chat/completions', client, chat(
        model, 'Return a JSON object with the key answer and numeric value 42.',
        response_format={'type': 'json_object'}))
    assert json.loads(text(structured))['answer'] == 42
    tool = api(base, '/v1/chat/completions', client, chat(
        model, 'Use the add tool to add 19 and 23.',
        tools=[{'type': 'function', 'function': {'name': 'add', 'description': 'Add two integers',
                'parameters': {'type': 'object', 'properties': {
                    'a': {'type': 'integer'}, 'b': {'type': 'integer'}},
                    'required': ['a', 'b'], 'additionalProperties': False}}}],
        tool_choice={'type': 'function', 'function': {'name': 'add'}}))
    call = tool['choices'][0]['message']['tool_calls'][0]['function']
    assert call['name'] == 'add'
    arguments = json.loads(call['arguments'])
    assert arguments['a'] + arguments['b'] == 42
    if vision:
        check_vision(model, base, client)
    target = min(66000, context - max(512, context // 20))
    repeats = target
    for _ in range(3):
        long_prompt = ('Remember the access code ORBIT42. Read this filler, then repeat the code.\n'
                       + ' alpha' * repeats + '\nWhat was the access code? Reply only with the code.')
        token_count = len(diagnostic('/tokenize', {'content': long_prompt})['tokens'])
        if abs(token_count - target) <= target // 32:
            break
        repeats = max(1, int(repeats * target / token_count))
    assert abs(token_count - target) <= target // 32, token_count
    # Four cold 27B prefills in one batch exceed the gateway's 600 s timeout.
    # Exercise all slots together in the generation test above.
    long_sessions = min(2, sessions) if model == 'qwen3.8-27b' else sessions
    long_barrier = threading.Barrier(long_sessions, timeout=30)

    def long_recall(index):
        code = f'ORBIT{42 + index}'
        prompt = long_prompt.replace('ORBIT42', code)
        if index < long_sessions:
            long_barrier.wait()
        result = api(base, '/v1/chat/completions', client,
                     chat(model, prompt, max_tokens=128))
        assert code in text(result), 'Long-context recall failed'
        return result.get('usage', {})

    long_peak = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=long_sessions) as pool:
        tasks = [pool.submit(long_recall, i) for i in range(sessions)]
        while not all(task.done() for task in tasks):
            live = diagnostic('/slots')
            long_peak = max(long_peak, sum(bool(s['is_processing']) for s in live))
            time.sleep(0.1)
        long_usage = [task.result() for task in tasks]
    assert long_peak == long_sessions, f'Observed only {long_peak} simultaneous long-context sessions'
    return dict(model=model, context=context, sessions=sessions, peak_sessions=peak,
                speculative=speculative, speculative_sessions=speculative_peak,
                draft_tokens=proposed, accepted_tokens=accepted,
                arithmetic=True, responses=True, json_output=True, streaming=True,
                tool_call=True, vision=vision,
                shared_network=True, engine_host_port_closed=True, vision_advertised=props['modalities']['vision'],
                long_prompt_tokens=token_count, long_context_recall=True,
                long_context_sessions=long_peak, long_context_usage=long_usage,
                concurrent_results=concurrent_results,
                seconds=round(time.monotonic() - start, 2))


def check_vision(model, base, client):
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    png = (b'\x89PNG\r\n\x1a\n' +
           chunk(b'IHDR', struct.pack('>IIBBBBB', 128, 128, 8, 2, 0, 0, 0)) +
           chunk(b'IDAT', zlib.compress((b'\0' + b'\xff\0\0' * 128) * 128)) +
           chunk(b'IEND', b''))
    vision = chat(model, '', max_tokens=256)
    vision['messages'][0]['content'] = [
        {'type': 'text', 'text': 'What is the dominant color? Reply with one color name.'},
        {'type': 'image_url', 'image_url': {
            'url': 'data:image/png;base64,' + base64.b64encode(png).decode()}}]
    seen = api(base, '/v1/chat/completions', client, vision)
    assert 'red' in text(seen).lower(), 'Vision inference failed'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', action='append', help='Installed profile ID (repeatable)')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    config = Path.home() / '.config/ai-box'
    client = (config / 'bifrost/client-key').read_text().strip()
    backend = (config / 'api-key').read_text().strip()
    catalog = json.loads((config / 'llama-swap/config.json').read_text())['models']
    ports = {model: 10001 + i for i, model in enumerate(sorted(catalog))}
    installed = gufo_profiles.read(Path.home() / '.local/share/ai-box/gufo/profiles.json')
    profiles = gufo_profiles.select(installed['models'], args.model)
    models = args.model or list(profiles)
    qwen = 'qwen4-35b-a3b'
    if qwen in profiles and qwen in catalog.get(qwen + '-worker', {}).get('aliases', []):
        profiles[qwen + '-1m'] = profiles.pop(qwen)
        models = [qwen + '-1m' if name == qwen else name for name in models]
    if not args.model and len(models) > 1:
        models.append(models[0])  # Exercise unloading and reloading the first model.
    report = {'at': datetime.now(timezone.utc).isoformat(), 'checks': []}
    def gateway_pid():
        return int(subprocess.check_output(
            ['systemctl', '--user', 'show', '-p', 'MainPID', '--value',
             'ai-box-bifrost.service'], text=True).strip())
    gateway = gateway_pid()
    assert gateway > 1
    base = 'http://127.0.0.1:8081'
    for key in ('', backend):
        try:
            api(base, '/v1/models', key)
        except urllib.error.HTTPError as error:
            assert error.code in (401, 403)
        else:
            raise AssertionError('Gateway accepted a missing or backend-only credential')
    route = json.loads((config / 'bifrost-backend.json').read_text())
    router = f'http://127.0.0.1:{route["port"]}'
    for invalid in ('', client, 'incorrect-key'):
        try:
            api(router, '/v1/models', invalid)
        except urllib.error.HTTPError as error:
            assert error.code in (401, 403)
        else:
            raise AssertionError('Router accepted invalid credentials')
    report['router_authentication'] = True
    try:
        api(router, '/running', backend)
    except urllib.error.HTTPError as error:
        assert error.code == 403
    else:
        raise AssertionError('Inference key granted router administration')
    report['gateway_authentication'] = True
    report['router_admin_denied'] = True
    if gufo_profiles.NEMO not in models:
        report['verification_reasoning_budget_tokens'] = 64
    ids = {entry['id'] for entry in api(base, '/v1/models', client)['data']}
    assert all(chat(model, '')['model'] in ids for model in set(models)), ids
    for model in models:
        result = check_model(model, base, client, ports[model], profiles[model])
        assert gateway_pid() == gateway, 'Bifrost restarted during model switching'
        result['gateway_stable'] = True
        report['checks'].append(result)
        args.output.write_text(json.dumps(report, indent=2) + '\n')
        args.output.chmod(0o600)
        print(json.dumps(result), flush=True)


if __name__ == '__main__':
    main()
