#!/usr/bin/python3 -I
"""Exercise native context through Bifrost in cacheable, timed conversation turns."""
import argparse
import json
from pathlib import Path
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / 'gufo')]
import benchmark_sessions
import serve_strata
import verify

BASE = 'http://127.0.0.1:8081'
PATH = '/v1/chat/completions'
NAME = 'local-chat/' + serve_strata.MODEL
CODE = '749382'
FIRST = f'Remember this access code: {CODE}. Ignore the filler below.\n'
MORE = 'Ignore this filler.\n'
ACK = '\nReply with OK.'
RECALL = '\nReturn only the access code from the beginning of the conversation.'
GENERATE = ('\nBatch 0000. Write a numbered catalog of 250 different kitchen items. '
            'Give a one-sentence description for every item. Start immediately.')


def body(history, count, suffix, limit):
    if count < 1:
        raise ValueError('Insufficient room for the next turn')
    content = (MORE if history else FIRST) + ' apple' * count + suffix
    messages = history + [dict(role='user', content=content)]
    return dict(model=NAME, messages=messages, temperature=0, reasoning_effort='none',
                max_tokens=limit)


def run(context, key):
    def request(payload):
        return verify.api(BASE, PATH, key, payload)

    def tokens(payload):
        return request(payload)['usage']['prompt_tokens']

    # Count chat template tokens with the server tokenizer. The final two
    # branches share the same conversation, with distinct final requests.
    assistant = dict(role='assistant', content='OK')
    seed = body([], 40, ACK, 1)
    base = tokens(seed)
    history = seed['messages'] + [assistant]
    extra = {suffix: tokens(body(history, 40, suffix, 1)) - base - 40
             for suffix in (ACK, RECALL, GENERATE)}
    history = []
    total = 0
    step = 16384
    started = time.monotonic()
    while total < context - 4096:
        goal = min(context - 4096, total + step)
        if goal - total < 1024:
            break
        overhead = extra[ACK] if history else base - 40
        payload = body(history, goal - total - overhead, ACK, 1)
        t = time.monotonic()
        usage = request(payload)['usage']
        elapsed = time.monotonic() - t
        cached = usage.get('prompt_tokens_details', {}).get('cached_tokens', 0)
        actual = usage['prompt_tokens']
        print(json.dumps(dict(prompt=actual, cached=cached, seconds=round(elapsed, 3))),
              flush=True)
        if actual != goal or cached < total - 16:
            raise ValueError('Unexpected token count or lost prefix checkpoint')
        history = payload['messages'] + [assistant]
        # Adapt to rising attention cost and keep headroom for the gateway timeout.
        step = min(65536, max(2048, int((actual - total) * 80 / elapsed / 1024) * 1024))
        total = actual
    print(json.dumps(dict(history=total, history_seconds=round(time.monotonic()-started, 3))),
          flush=True)
    payload = body(history, context - 64 - total - extra[RECALL], RECALL, 64)
    t = time.monotonic()
    answer = request(payload)
    print(json.dumps(dict(recall=CODE in verify.text(answer), usage=answer['usage'],
                          seconds=round(time.monotonic() - t, 3))), flush=True)
    if answer['usage']['prompt_tokens'] != context - 64:
        raise ValueError('Unexpected recall prompt length')
    payload = body(history, context - 512 - total - extra[GENERATE], GENERATE, 512)
    payload.update(stream=True, stream_options={'include_usage': True})
    t = time.monotonic()
    with verify.request(BASE, PATH, key, payload) as response:
        result = benchmark_sessions.measure(response, t)
    print(json.dumps(benchmark_sessions.summarize([result])), flush=True)
    if result['prompt_tokens'] != context - 512 or result['tokens'] != 512:
        raise ValueError('Generation did not fill the window')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--context', type=int, default=serve_strata.CONTEXT)
    args = parser.parse_args()
    if not 8192 <= args.context <= serve_strata.CONTEXT:
        parser.error(f'Use a context between 8192 and {serve_strata.CONTEXT}')
    run(args.context, (Path.home() / '.config/ai-box/bifrost/client-key').read_text().strip())
