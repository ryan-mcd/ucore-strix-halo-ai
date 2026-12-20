#!/usr/bin/python3 -I
"""Measure simultaneous Qwen4 streams, optionally with one active NemoChonk stream."""
import argparse
import concurrent.futures
import json
from pathlib import Path
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / 'gufo')]
import benchmark_sessions as bench
import swarm
import verify

GATEWAY = 'http://127.0.0.1:8081'
PATH = '/v1/chat/completions'


def burst(key, workers, tokens, active):
    models = [swarm.WORKER] * workers
    if active:
        models.append(swarm.PLANNER)
    barrier = threading.Barrier(len(models), timeout=30)

    def generate(index):
        payload = dict(model=models[index], messages=[dict(role='user', content=(
            f'Batch {index:04d}. Write a numbered catalog of 250 different kitchen items. '
            'Give a one-sentence description for every item. Start immediately.'))],
            stream=True, stream_options={'include_usage': True}, max_tokens=tokens,
            temperature=0, reasoning_effort='none')
        barrier.wait()
        start = time.monotonic()
        with verify.request(GATEWAY, PATH, key, payload) as stream:
            return bench.measure(stream, start)

    with concurrent.futures.ThreadPoolExecutor(len(models)) as pool:
        rows = list(pool.map(generate, range(len(models))))
    result = dict(workers=bench.summarize(rows[:workers]))
    if active:
        result.update(coordinator=bench.summarize(rows[workers:]), combined=bench.summarize(rows))
    return result


if __name__ == '__main__':
    slots = swarm.worker_limit()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workers', type=int, default=slots)
    parser.add_argument('--tokens', type=int, default=512)
    parser.add_argument('--active-coordinator', action='store_true')
    args = parser.parse_args()
    if not 1 <= args.workers <= slots or not 2 <= args.tokens <= 2048:
        parser.error(f'Use 1–{slots} workers and 2–2048 output tokens')
    key = (Path.home() / '.config/ai-box/bifrost/client-key').read_text().strip()
    for model in (swarm.PLANNER, swarm.WORKER):
        swarm.complete(key, model, 'Reply only with OK.', 64)
    print(json.dumps(burst(key, args.workers, args.tokens, args.active_coordinator), indent=2))
