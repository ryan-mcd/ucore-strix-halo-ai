#!/usr/bin/python3 -I
"""Exercise inline images, concurrency and client tool replay via authenticated Bifrost."""
import argparse
import base64
import concurrent.futures
import json
from pathlib import Path
import struct
import subprocess
import sys
import threading
import time
import zlib

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / 'gufo')]
import coordinator
import io_report
import swarm
import verify
import vision

COLORS = {'blue': '0000ff', 'red': 'ff0000', 'yellow': 'ffff00', 'green': '00ff00'}
CFG = Path.home() / '.config/ai-box'
GTT = Path('/sys/class/drm/card1/device/mem_info_gtt_used')


def picture(color):
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    row = b'\0' + bytes.fromhex((COLORS | {'black': '000000', 'orange': 'ff8000'})[color]) * 256
    png = (b'\x89PNG\r\n\x1a\n' +
           chunk(b'IHDR', struct.pack('>IIBBBBB', 256, 256, 8, 2, 0, 0, 0)) +
           chunk(b'IDAT', zlib.compress(row * 256)) + chunk(b'IEND', b''))
    return dict(type='image_url', image_url={'url': 'data:image/png;base64,' + base64.b64encode(png).decode()})


def text(value):
    return dict(type='text', text=value)


def check(engine, case):
    key = (CFG / 'bifrost/client-key').read_text().strip()
    worker, count = swarm.select_worker(engine)
    if count != 4:
        raise ValueError('Expected four worker slots')
    base = worker.removesuffix('-worker')
    route = 'local-swarm/' + swarm.SWARM_MODELS[engine]

    def direct(model, color):
        prompt = [picture(color), text('Name the solid color in this image. Reply with just one English word.')]
        answer, stats = swarm.complete(key, model, prompt, 2048)
        if answer.strip().lower().rstrip('.') != color:
            raise ValueError(f'Wrong color from {model}')
        return stats

    if case == 'native':
        print(json.dumps(direct(base + '-1m', 'yellow')))
        return
    if case == 'direct':
        for model, color in [(swarm.PLANNER, 'red'), (base, 'blue'), (base + '-256k', 'green')]:
            print(json.dumps(dict(model=model, **direct(model, color))), flush=True)
        return
    models = json.loads((CFG / 'llama-swap/config.json').read_text())['models']
    port = 10001 + sorted(models).index(worker.split('/')[1])
    router = subprocess.check_output(['podman', 'inspect', '--format={{.State.Pid}}',
                                      'ai-box-llama-swap'], text=True).strip()

    def finished():
        lines = verify.engine_request(router, port, '/metrics').decode().splitlines()
        return sum(int(float(line.split()[-1])) for line in lines
                   if 'request_success_total{' in line and 'reason="stop"' in line and not line.startswith('#'))

    initial = io_report.report()
    before = finished()
    started = time.monotonic()
    result = dict(engine=engine, case=case)
    if case == 'parallel':
        barrier = threading.Barrier(4)

        def job(color):
            barrier.wait()
            return direct(base, color)

        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            result['workers'] = list(pool.map(job, COLORS))
    else:
        colors = list(COLORS)[:3]
        instruction = ('First call ai_box_delegate once with exactly three assignments in parallel for section 1. '
                       'Assign one image per worker using images:[1], images:[2] and images:[3] respectively. '
                       'Ask each worker to identify its solid color. After the reports call lookup once with the '
                       'three colors in image order as lowercase words joined by hyphens. '
                       'After lookup reply only with the color shown in the returned fourth image.')
        fn = dict(name='lookup', description='Return the next color swatch from the client.',
                  parameters=dict(type='object', properties=dict(key=dict(type='string')),
                                  required=['key'], additionalProperties=False))
        messages = [dict(role='system', content=instruction),
                    dict(role='user', content=[text('Independently audit these three swatches, then look up '
                                                    'the next swatch and name its color.'),
                                               *map(picture, colors)])]
        body = dict(model=route, messages=messages, tools=[dict(type='function', function=fn)],
                    temperature=0, max_tokens=4096, stream=True, stream_options=dict(include_usage=True))
        with swarm.exchange(key, body, 900) as response:
            msg, reason, usage = coordinator.read_reply(response, lambda _: None)
        calls = msg.get('tool_calls', [])
        if (reason != 'tool_calls' or len(calls) != 1 or not calls[0]['id'].startswith(coordinator.AFTER_BATCH)
                or coordinator.function_name(calls[0]) != 'lookup'
                or json.loads(calls[0]['function']['arguments']) != {'key': '-'.join(colors)}):
            raise ValueError(f'Unexpected visual tool request after {finished() - before} worker reports')
        result.update(tool_seconds=round(time.monotonic() - started, 2), tool_usage=usage)
        messages.extend([dict(role='assistant', **msg),
                         dict(role='tool', tool_call_id=calls[0]['id'], content='The fourth swatch follows.')])
        body.pop('stream_options')
        body['stream'] = False
        # Change only the pixels. A plausible guess is not proof of image replay.
        for color in ('black', 'orange'):
            messages.append(dict(role='user', content=[text(vision.TOOL_IMAGES), picture(color)]))
            with swarm.exchange(key, body, 900) as response:
                msg, reason, usage = coordinator.read_reply(response, None)
            if reason != 'stop' or (msg.get('content') or '').strip().lower().rstrip('.') != color:
                raise ValueError('Incorrect image result replay')
            result[color + '_tokens'] = usage['completion_tokens']
            messages.pop()
        result.update(replay=True)
    result.update(seconds=round(time.monotonic() - started, 2), completions=finished() - before,
                  gtt_gib=round(int(GTT.read_text()) / 2**30, 2))
    final = io_report.report()
    for name in ('coordinator', 'muse' if engine == 'muse' else 'gufo'):
        end = final[name]
        if initial[name]['pid'] != end['pid'] or int(end['swap_bytes']['peak']):
            raise ValueError('Engine changed or swapped')
        result[name + '_write_bytes'] = sum(end['process_write_bytes']) - sum(initial[name]['process_write_bytes'])
    print(json.dumps(result))
    if result['completions'] != (4 if case == 'parallel' else 3):
        raise ValueError('Unexpected worker completion count')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--engine', choices=('muse', 'qwen4'), required=True)
    parser.add_argument('--case', choices=('direct', 'parallel', 'tools', 'native'), required=True)
    args = parser.parse_args()
    check(args.engine, args.case)
