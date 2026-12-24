#!/usr/bin/python3 -I
"""Exercise the two four-worker routes in turn and check Bolt residency through Bifrost."""
import argparse
import concurrent.futures
import json
from pathlib import Path
import subprocess
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import benchmark
import io_report
import swarm
import verify_delegation


def identity(name):
    return subprocess.check_output(
        ['podman', 'inspect', '--format={{.Id}} {{.State.Pid}} {{.State.StartedAt}}', name],
        text=True).strip()


def check(engine):
    worker, slots = swarm.select_worker(engine)
    if slots != 4 or swarm.worker_context(worker, slots) != 262144:
        raise ValueError('Expected four configured 256K workers')
    bolt = identity('ai-box-bolt')
    path = next(Path('/sys/class/drm').glob('card[0-9]*/device/mem_info_gtt_used'))
    samples = []
    stop = threading.Event()

    def sample():
        while not stop.is_set():
            available = Path('/proc/meminfo').read_text().split('MemAvailable:')[1].split()[0]
            samples.append((int(path.read_text()), int(available)))
            stop.wait(0.25)

    sampler = threading.Thread(target=sample)
    sampler.start()
    try:
        # Warm the selected worker through its private Bifrost grant. This can
        # swap out the other worker. Bolt must survive the transition.
        swarm.complete(swarm.client_key(), worker, 'Calculate 17 plus 25. Return only the number.', swarm.WORKER_OUTPUT)
        engines = ['ai-box-gufo-' + swarm.NEMO,
                   ('ai-box-llama-' if engine == 'muse' else 'ai-box-gufo-') + worker.split('/')[1]]
        before = [identity(name) for name in engines]
        key = (Path.home() / '.config/ai-box/bifrost/assistant-client-key').read_text().strip()
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            review = pool.submit(verify_delegation.check, engine)
            checks = []
            while not review.done():
                time.sleep(2)
                if review.done():
                    break
                row = benchmark.trial(key, 'conditional')
                if not review.done():
                    checks.append(row)
                if len(checks) >= 6:
                    break
            review.result()
        after = benchmark.trial(key, 'state')
        stable = bolt == identity('ai-box-bolt') and before == [identity(name) for name in engines]
        info = io_report.engine('ai-box-bolt')
        print(json.dumps(dict(engine=engine, stable=stable, bolt_pid=info['pid'],
                              peak_gtt_gib=round(max(g for g, _ in samples) / 2**30, 2),
                              min_available_gib=round(min(m for _, m in samples) / 2**20, 2),
                              swap=info['swap_bytes'], writes=info['process_write_bytes'],
                              overlapping=benchmark.summary(checks), after_ok=after['ok'])), flush=True)
        if not (stable and checks and all(c['ok'] for c in checks) and after['ok']
                and not any(info['process_write_bytes']) and info['swap_bytes']['max'] == '0'
                and info['swap_bytes']['peak'] == '0'):
            raise ValueError('Residency, resource or overlapping tool checks failed')
    finally:
        stop.set()
        sampler.join()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--engine', choices=['muse', 'qwen4'], required=True)
    check(parser.parse_args().engine)
