#!/usr/bin/python3 -I
"""Time concurrent synthetic generations through the local authenticated gateway."""
import argparse
import concurrent.futures
import json
from pathlib import Path
import sys
import threading
import time


def measure(stream, start):
    """Count tokens from server usage. A single SSE event may carry multiple tokens."""
    first = last = None
    usage = {}
    timings = {}
    for line in stream:
        if not line.startswith(b'data:'):
            continue
        data = line[5:].strip()
        if data == b'[DONE]':
            break
        chunk = json.loads(data)
        if chunk.get('error'):
            raise ValueError('Inference failed during streaming')
        usage = chunk.get('usage') or usage
        timings = chunk.get('timings') or timings
        for choice in chunk.get('choices', []):
            delta = choice.get('delta') or {}
            if any(delta.get(k) for k in ('content', 'reasoning', 'reasoning_content')):
                last = time.monotonic()
                if first is None:
                    first = last
    tokens = usage.get('completion_tokens') or timings.get('predicted_n')
    if first is None or last <= first or not tokens or tokens < 2:
        raise ValueError('Stream lacked timed output or completion token counts')
    return dict(start=start, first=first, last=last, end=time.monotonic(),
                tokens=tokens, prompt_tokens=usage.get('prompt_tokens'),
                ttft_s=round(first - start, 4),
                decode_tps=round((tokens - 1) / (last - first), 2))


def summarize(rows):
    start = min(r['start'] for r in rows)
    elapsed = max(r['end'] for r in rows) - start
    span = max(r['last'] for r in rows) - min(r['first'] for r in rows)
    total = sum(r['tokens'] for r in rows)
    peak = max(sum(r['first'] <= s['first'] < r['last'] for r in rows) for s in rows)
    sessions = [dict(tokens=r['tokens'], prompt_tokens=r['prompt_tokens'],
                     ttft_s=r['ttft_s'], decode_tps=r['decode_tps'],
                     first_s=round(r['first'] - start, 4), last_s=round(r['last'] - start, 4))
                for r in rows]
    return dict(requests=len(rows), peak_overlapping_streams=peak, output_tokens=total,
                decode_tps=round((total - len(rows)) / span, 2),
                end_to_end_tps=round(total / elapsed, 2), seconds=round(elapsed, 4),
                sessions=sessions)


def burst(request, model, count, tokens, reasoning_effort='none'):
    barrier = threading.Barrier(count, timeout=30)

    def generate(index):
        body = dict(model=model, messages=[dict(role='user', content=(
            f'Batch {index:04d}. Write a numbered catalog of 250 different kitchen items. '
            'Give a one-sentence description for every item. Start immediately.'))],
            stream=True, stream_options={'include_usage': True}, max_tokens=tokens,
            temperature=0, reasoning_effort=reasoning_effort)
        barrier.wait()
        start = time.monotonic()
        with request(body) as stream:
            return measure(stream, start)

    with concurrent.futures.ThreadPoolExecutor(max_workers=count) as pool:
        return summarize(list(pool.map(generate, range(count))))


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import gufo_profiles
    import verify

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', required=True, type=gufo_profiles.model_id)
    parser.add_argument('--provider', choices=['local-agent', 'local-chat'])
    parser.add_argument('--requests', type=int, required=True)
    parser.add_argument('--tokens', type=int, default=512)
    parser.add_argument('--reasoning-effort',
                        choices=['none', 'low', 'medium', 'high', 'xhigh'])
    args = parser.parse_args()
    nemo = args.model == gufo_profiles.NEMO
    args.provider = args.provider or ('local-chat' if nemo else 'local-agent')
    args.reasoning_effort = args.reasoning_effort or ('high' if nemo else 'none')
    if not 1 <= args.requests <= 10 or not 2 <= args.tokens <= 16384:
        parser.error('Use 1 to 10 requests and 2 to 16384 tokens')
    key = (Path.home() / '.config/ai-box/bifrost/client-key').read_text().strip()
    base = 'http://127.0.0.1:8081'
    path = '/v1/chat/completions'
    model = args.provider + '/' + args.model
    warmup = verify.chat(args.model, 'Reply with OK.', max_tokens=32,
                         reasoning_effort=args.reasoning_effort)
    if args.provider == 'local-chat':
        warmup['model'] = model
        warmup.pop('reasoning_budget_tokens', None)
    verify.api(base, path, key, warmup)
    result = burst(lambda body: verify.request(base, path, key, body),
                   model, args.requests, args.tokens, args.reasoning_effort)
    print(json.dumps(dict(model=args.model, provider=args.provider,
                          reasoning_effort=args.reasoning_effort, **result), indent=2))


if __name__ == '__main__':
    main()
