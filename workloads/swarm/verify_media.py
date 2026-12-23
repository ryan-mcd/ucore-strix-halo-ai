#!/usr/bin/python3 -I
"""Live PDF, static WebP, fan-out and image capacity checks on an idle appliance."""
import argparse
import base64
import io
import json
from pathlib import Path
import subprocess
import sys
import time
import urllib.error

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from verify_vision import CFG, picture, swarm, text, verify
import vision

sys.path.insert(0, str(vision.MEDIA))
from PIL import Image, ImageDraw, ImageFont


def sample(label):
    im = Image.new('RGB', (512, 160), 'white')
    ImageDraw.Draw(im).text((64, 22), label, font=ImageFont.load_default(size=100), fill='black')
    return im


def attachment(*labels, pdf=False):
    data = io.BytesIO()
    images = list(map(sample, labels))
    if pdf:
        images[0].save(data, 'PDF', save_all=True, append_images=images[1:])
        url = 'data:application/pdf;base64,' + base64.b64encode(data.getvalue()).decode()
        return dict(type='file', file=dict(filename='sheet.pdf', file_data=url))
    images[0].save(data, 'WebP', lossless=True)
    url = 'data:image/webp;base64,' + base64.b64encode(data.getvalue()).decode()
    return dict(type='image_url', image_url=dict(url=url))


def check(engine):
    client = (CFG / 'bifrost/client-key').read_text().strip()
    worker, slots = swarm.select_worker(engine)
    if slots != 4:
        raise ValueError('Expected four slots')
    route = 'local-swarm/' + swarm.SWARM_MODELS[engine]
    models = json.loads((CFG / 'llama-swap/config.json').read_text())['models']
    port = 10001 + sorted(models).index(worker.split('/')[1])
    router = subprocess.check_output(['podman', 'inspect', '--format={{.State.Pid}}',
                                      'ai-box-llama-swap'], text=True).strip()

    def completed():
        lines = verify.engine_request(router, port, '/metrics').decode().splitlines()
        return sum(int(float(line.split()[-1])) for line in lines
                   if 'request_success_total{' in line and 'reason="stop"' in line and not line.startswith('#'))

    pdf = attachment('3526', '7814', pdf=True)
    webp = attachment('9247')
    images = [picture('red')] * 14
    animated = io.BytesIO()
    sample('1234').save(animated, 'WEBP', save_all=True, append_images=[sample('5678')], duration=300)
    animation = 'data:image/webp;base64,' + base64.b64encode(animated.getvalue()).decode()
    for invalid in (images + [pdf, webp], [dict(type='file', file=dict(file_id='unavailable'))],
                    [dict(type='image_url', image_url=dict(url=animation))],
                    [attachment(*(['8746'] * 17), pdf=True)]):
        body = dict(model=route, messages=[dict(role='user', content=[text('Read it.'), *invalid])])
        try:
            with swarm.exchange(client, body, 60):
                raise ValueError('Unsupported input was accepted')
        except urllib.error.HTTPError as error:
            if error.code != 400:
                raise
    print(engine, 'over-capacity and file ID rejected', flush=True)
    # Warm both servers before taking a worker counter baseline.
    for model in (swarm.PLANNER, worker):
        swarm.complete(swarm.client_key(), model, 'Return the number 42.', 1024)
    parts, _ = vision.normalize([webp, *images[:6], attachment('3526', pdf=True)], 'user', 16)
    parts.append(text('Please transcribe the two numbers from the first and last images. Ignore solid red '
                      'images. Return the two four-digit numbers in order separated by a space.'))
    answer, _ = swarm.complete(swarm.client_key(), worker, parts, 2048)
    if answer.strip() != '9247 3526':
        raise ValueError('Incorrect eight-image worker result')
    print(engine, 'eight-image worker passed', flush=True)
    for name, parts, expected, jobs in [
        ('capacity', [webp, *images[:13], pdf], '9247 3526 7814', 0),
        ('delegation', [webp, pdf], '9247 3526 7814', 3)
    ]:
        instruction = ('First call ai_box_delegate once with exactly three independent assignments. '
                       'Use section 1. Assign one image per worker using images:[1], images:[2], images:[3]. '
                       'Ask each to transcribe the number it sees. After the reports, ' if jobs else '')
        instruction += 'Reply only with the three numbers in image order separated by spaces.'
        body = dict(model=route, temperature=0, max_tokens=4096, tool_choice='auto' if jobs else 'none',
                    messages=[dict(role='system', content=instruction),
                              dict(role='user', content=[text('Read the three four-digit numbers. '
                                                             'Ignore solid color images.'), *parts])])
        before = completed()
        start = time.monotonic()
        with swarm.exchange(client, body, 600) as response:
            result = json.load(response)
        message = result['choices'][0]['message']
        elapsed = round(time.monotonic() - start, 2)
        calls = completed() - before
        exact = ' '.join((message.get('content') or '').split()) == expected
        print(engine, name, dict(seconds=elapsed, workers=calls, exact=exact,
                                 prompt_tokens=result['usage']['prompt_tokens']), flush=True)
        if calls != jobs or not exact:
            raise ValueError('Unexpected number or worker count')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--engine', choices=('muse', 'qwen4'), required=True)
    check(parser.parse_args().engine)
