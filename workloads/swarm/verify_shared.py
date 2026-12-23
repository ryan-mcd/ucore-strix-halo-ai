#!/usr/bin/python3 -I
"""Verify direct requests reuse the selected worker and do not replace NemoChonk."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import urllib.error

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import swarm


def check(engine):
    worker, slots = swarm.select_worker(engine)
    base = worker.removesuffix('-worker')
    if not slots or swarm.worker_context(worker, slots) != 262144:
        raise ValueError('Expected a configured 256K worker')
    private = swarm.client_key()
    client = (Path.home() / '.config/ai-box/bifrost/client-key').read_text().strip()
    if private == client:
        raise ValueError('Enable the authenticated swarm adapter first')
    names = ['ai-box-gufo-' + swarm.NEMO,
             ('ai-box-llama-' if engine == 'muse' else 'ai-box-gufo-') + worker.split('/')[1]]

    def identities():
        return subprocess.check_output(
            ['podman', 'inspect', '--format={{.Id}} {{.State.Pid}}', *names], text=True).splitlines()

    def ask(key, name, stream=False):
        answer, _ = swarm.complete(key, name, 'Calculate 17 plus 25. Return only the number.', 2048,
                                   emit=(lambda _: None) if stream else None)
        if answer.strip() != '42':
            raise ValueError(f'Unexpected answer from {name}')

    for key, forbidden in ((client, worker), (private, base)):
        try:
            ask(key, forbidden)
        except urllib.error.HTTPError as exc:
            if exc.code != 403:
                raise
        else:
            raise ValueError(f'Unexpected grant for {forbidden}')
    ask(private, swarm.PLANNER)
    ask(private, worker)
    original = identities()
    for name in (base, base + '-256k', swarm.PLANNER, worker):
        ask(private if name == worker else client, name, stream=name.endswith('-256k'))
        if identities() != original:
            raise ValueError(f'Engine replaced during {name}')
    print(json.dumps(dict(model=base, slots=slots, same_containers=True, same_pids=True,
                          private_grants_checked=True, streamed_alias=True)))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--engine', choices=('muse', 'qwen4'), required=True)
    check(parser.parse_args().engine)
