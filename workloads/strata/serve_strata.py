#!/usr/bin/python3 -I
"""Foreground launcher for one private Strata NemoChonk server."""
import argparse
import os
from pathlib import Path
import re
import subprocess

MODEL = 'nemochonk-nano-95b-a7b-preview'
CONTAINER = 'ai-box-strata-' + MODEL
STORE = Path('/var/models/llm') / MODEL
IMAGE_FILE = Path.home() / '.local/share/ai-box/strata/image-id'
PODMAN = '/usr/bin/podman'
CONTEXT = 1_048_576
FIRST = 'UD-Q8_K_XL/NemoChonk-Nano-95B-A7B-Preview-UD-Q8_K_XL-00001-of-00002.gguf'
SECOND = FIRST.replace('00001-of', '00002-of')
DRAFT = 'mtp-NemoChonk-Nano-95B-A7B-Preview-Q8_0.gguf'


def command(image, port):
    if not re.fullmatch('[0-9a-f]{64}', image):
        raise ValueError('Expected an immutable local Strata image ID')
    if not 10001 <= port <= 65535:
        raise ValueError('Invalid router engine port')
    return [
        PODMAN, 'run', '--rm', '--pull=never', '--name', CONTAINER,
        '--label=ai-box.workload=strata', '--runtime=crun',
        '--userns=keep-id:uid=1000,gid=1000', '--group-add=keep-groups',
        '--device=/dev/kfd', '--device=/dev/dri/renderD128',
        '--security-opt=label=type:strix_rocm.process', '--security-opt=no-new-privileges',
        '--cap-drop=all', '--read-only', '--tmpfs=/tmp:rw,nosuid,nodev,size=4g',
        '--env=HOME=/tmp', '--ulimit=memlock=-1:-1', '--ulimit=core=0:0',
        '--memory=116g', '--memory-swap=116g', '--pids-limit=512',
        '--log-driver=none', '--http-proxy=false', '--no-healthcheck',
        '--network=container:ai-box-llama-swap', '--volume', f'{STORE}:/models:ro,Z',
        image, '--host', '127.0.0.1', '--port', str(port), '--served-model-name', MODEL,
        '--model', '/models/' + FIRST, '--mtp-gguf', '/models/' + DRAFT,
        '--mtp-depth', '3', '--mtp-adaptive', '1', '--ctx', str(CONTEXT),
        '--gpus', '1', '--expert-profile', 'off', '--vram-reserve-gb', '8', '--lookup', '0']


def stop():
    result = subprocess.run([PODMAN, 'container', 'inspect', '--format',
                             '{{index .Config.Labels "ai-box.workload"}}', CONTAINER],
                            capture_output=True, text=True)
    if result.returncode:
        return
    if result.stdout.strip() != 'strata':
        raise ValueError(f'Refusing to stop unrelated container {CONTAINER}')
    subprocess.run([PODMAN, 'rm', '--ignore', '--force', '--time=5', CONTAINER],
                   check=True, timeout=15)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stop', action='store_true')
    parser.add_argument('port', nargs='?', type=int)
    args = parser.parse_args()
    if os.geteuid() == 0 or args.stop == (args.port is not None):
        parser.error('Run as the serving account with PORT or --stop')
    if args.stop:
        stop()
        return
    os.umask(0o077)
    if STORE.is_symlink() or (STORE / FIRST).parent.is_symlink():
        raise ValueError('Expected private model directories')
    for name in (FIRST, SECOND, DRAFT):
        path = STORE / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f'Missing regular model file {name}')
    os.execv(PODMAN, command(IMAGE_FILE.read_text().strip(), args.port))


if __name__ == '__main__':
    main()
