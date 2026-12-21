#!/usr/bin/python3 -I
"""Exercise four near-full Muse requests through Bifrost or in isolation."""
import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / 'muse'), str(HERE.parent / 'swarm')]
import serve_muse as server
import io_report
import swarm

PORT = 11208
NEMO = 'ai-box-strata-' + io_report.NEMO


def request(pid, path, body=None):
    args = ['podman', 'unshare', 'nsenter', f'--net=/proc/{pid}/ns/net',
            'curl', '--noproxy', '*', '--silent', '--fail', '--max-time', str(swarm.OSMOS_CALL_TIMEOUT),
            '-H', 'Content-Type: application/json', f'http://127.0.0.1:{PORT}/{path}']
    if body:
        args.extend(['--data-binary', '@-'])
    return json.loads(subprocess.check_output(args, input=json.dumps(body).encode() if body else None))


def wait_ready(container):
    pid = subprocess.check_output(['podman', 'inspect', '--format={{.State.Pid}}', container],
                                  text=True).strip()
    for _ in range(150):
        time.sleep(1)
        try:
            if request(pid, 'health').get('status') == 'ok':
                break
        except subprocess.CalledProcessError:
            if not Path('/proc', pid).exists():
                raise RuntimeError('Worker exited during startup') from None
    else:
        raise TimeoutError('Worker failed to become ready')

    return pid


def verify(container, nemo_pid, context, *, key=None):
    pid = None if key else wait_ready(container)
    repeats = context - 640
    barrier = threading.Barrier(4, timeout=30)

    def recall(index):
        code = f'ORBIT{42 + index}'
        prompt = ('Remember the code ' + code + '. Ignore filler.\n' + ' alpha' * repeats +
                  '\nWhat was the code? Reply with the code alone.')
        body = dict(model=swarm.MUSE_WORKER if key else server.WORKER, messages=[dict(role='user', content=prompt)],
                    max_tokens=384, temperature=0, reasoning_effort='low')
        barrier.wait()
        if key:
            with swarm.exchange(key, body, swarm.OSMOS_CALL_TIMEOUT) as stream:
                response = json.load(stream)
        else:
            response = request(pid, 'v1/chat/completions', body)
        usage = response['usage']
        ok = code in (response['choices'][0]['message'].get('content') or '')
        result = dict(correct=ok, prompt=usage['prompt_tokens'], output=usage['completion_tokens'],
                      seconds=round(time.monotonic() - start, 2))
        print(json.dumps(dict(worker=index, **result)), flush=True)
        return result

    start = time.monotonic()
    peak = 0
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        tasks = [pool.submit(recall, i) for i in range(4)]
        while not all(t.done() for t in tasks):
            used = sum(int(p.read_text()) for p in Path('/sys/class/drm').glob('card*/device/mem_info_gtt_used'))
            peak = max(peak, used)
            time.sleep(1)
        results = [t.result() for t in tasks]
    engine = io_report.engine(container)
    same = io_report.engine(NEMO)['pid'] == nemo_pid
    print(json.dumps(dict(results=results, nemo_unchanged=same, peak_gtt_gib=round(peak / 2**30, 2),
                          swap_peak=engine['swap_bytes']['peak'], writes=engine['process_write_bytes'])))
    if not same or not all(r['correct'] and repeats <= r['prompt'] <= context - r['output'] for r in results):
        raise ValueError('Incomplete recall or residency check')


def main():
    if os.geteuid() == 0:
        sys.exit('Run as the serving account')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--gateway', action='store_true', help='Exercise the live Bifrost worker route')
    options = parser.parse_args()
    nemo_pid = io_report.engine(NEMO)['pid']
    if options.gateway:
        if swarm.worker_limit(swarm.MUSE_WORKER) != 4:
            sys.exit('Configure four Muse workers first')
        context = swarm.worker_context(swarm.MUSE_WORKER, 4)
        verify(server.CONTAINER + '-worker', nemo_pid, context, key=swarm.client_key())
        return
    running = subprocess.check_output(['podman', 'ps', '--format={{.Names}}'], text=True).split()
    if set(running) != {NEMO, 'ai-box-llama-swap'}:
        sys.exit('Run during maintenance with only NemoChonk and llama-swap resident')
    args = server.selected_command(PORT, 4)
    args[args.index('--network=container:ai-box-llama-swap')] = '--network=none'
    args.insert(2, '--detach')
    container = subprocess.check_output(args, text=True).strip()
    try:
        verify(container, nemo_pid, swarm.worker_context(swarm.MUSE_WORKER, 4))
    finally:
        subprocess.run(['podman', 'stop', '--ignore', '--time=5', container], check=True, timeout=30)


if __name__ == '__main__':
    main()
