#!/usr/bin/python3 -I
"""Serve Muse Glimmer 1.5 on private loopback with llama.cpp or optional libosmos workers."""
import argparse
import os
from pathlib import Path
import re
import stat
import subprocess

MODEL = 'muse-glimmer-1.5-30b'
FILE = 'Muse-Glimmer-1.5-30B-UD-Q4_K_XL.gguf'
SIZE = 15_686_273_120
DRAFT = 'dflash-Muse-Glimmer-1.5-30B-Q4_K_M.gguf'
DRAFT_SIZE = 1_883_987_232
STORE = Path('/var/models/llm') / MODEL
IMAGE = 'ghcr.io/ggml-org/llama.cpp@sha256:6b7b18816677eaf87d5ae6e9aec08f47d564557b0b463cadb7bf22ad3d2e889f'
CONTAINER = 'ai-box-llama-' + MODEL
PODMAN = '/usr/bin/podman'
CONTEXT = 1_048_576
SLOTS = 7
WORKER = MODEL + '-worker'
WORKER_CONTEXT = 65_536
OSMOS_CONTEXT = 262_144
OSMOS_ID = Path.home() / '.local/share/ai-box/libosmos/image-id'
OSMOS_STORE = STORE.with_name(MODEL + '-osmos')
OSMOS_FILES = [('Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf', 15_686_273_440),
               ('dflash-Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf', 1_883_980_192),
               ('mmproj-Muse-Glimmer-1.5-30B-INT4.gguf', 1_664_293_760)]


def command(port, worker_slots=None, osmos_image=None, *, native_osmos=False, config=None):
    if not 10001 <= port <= 65535:
        raise ValueError('Invalid router engine port')
    if worker_slots is not None and worker_slots not in (3, 4):
        raise ValueError('Expected three or four Muse workers')
    if native_osmos and (worker_slots is not None or not osmos_image):
        raise ValueError('Native libosmos requires a dedicated image and no worker slots')
    slots = worker_slots or SLOTS
    context = WORKER_CONTEXT if worker_slots else CONTEXT
    alias = WORKER if worker_slots else MODEL
    args = [
        PODMAN, 'run', '--rm', '--pull=never', '--name', 'ai-box-llama-' + alias,
        '--label=ai-box.workload=muse', '--runtime=crun',
        '--userns=keep-id:uid=1000,gid=1000', '--group-add=keep-groups',
        '--device=/dev/dri/renderD128', '--security-opt=no-new-privileges',
        '--cap-drop=all', '--read-only', '--tmpfs=/tmp:rw,nosuid,nodev,size=4g',
        '--env=HOME=/tmp', '--ulimit=core=0:0', '--memory=116g', '--memory-swap=116g',
        '--pids-limit=512', '--log-driver=none', '--http-proxy=false', '--no-healthcheck',
        '--network=container:ai-box-llama-swap']
    if osmos_image is not None:
        if not (native_osmos or worker_slots == 4) or not re.fullmatch('[0-9a-f]{64}', osmos_image):
            raise ValueError('Expected four workers and an immutable libosmos image ID')
        config = config or OSMOS_ID.with_name('osmos.json')
        return args + [
            '--volume', f'{config}:/etc/osmos.json:ro,Z',
            '--device=/dev/kfd', '--security-opt=label=type:strix_rocm.process',
            '--ulimit=memlock=-1:-1', '--volume', f'{OSMOS_STORE}:/models:ro,Z',
            # Override older images whose baked-in default was 64K.
            osmos_image, '--ctx', str(CONTEXT if native_osmos else OSMOS_CONTEXT),
            '--kv-tokens', str(CONTEXT),
            '--port', str(port)]
    # With split KV, llama-server divides the total context among the slots.
    return args + [
        '--volume', f'{STORE}:/models:ro,Z', IMAGE, '--host', '127.0.0.1', '--port', str(port), '--alias', alias,
        '--model', '/models/' + FILE, '--load-mode', 'none', '--fit', 'off',
        '--spec-type', 'draft-dflash2', '--spec-draft-model', '/models/' + DRAFT,
        '--spec-draft-ngl', 'all', '--spec-draft-n-max', '3',
        '--gpu-layers', 'all', '--flash-attn', 'on', '--no-kv-unified',
        '--parallel', str(slots), '--ctx-size', str(context * slots),
        '--cache-ram', '0', '--no-context-shift', '--no-webui', '--no-slots']


def stop(worker_slots=None):
    name = CONTAINER + '-worker' if worker_slots else CONTAINER
    result = subprocess.run([PODMAN, 'container', 'inspect', '--format',
                             '{{index .Config.Labels "ai-box.workload"}}', name],
                            capture_output=True, text=True)
    if result.returncode:
        return
    if result.stdout.strip() != 'muse':
        raise ValueError(f'Refusing to stop unrelated container {name}')
    subprocess.run([PODMAN, 'rm', '--ignore', '--force', '--time=5', name],
                   check=True, timeout=15)


def selected_command(port, worker_slots, *, libosmos=False):
    image = None
    store, files = STORE, [(FILE, SIZE), (DRAFT, DRAFT_SIZE)]
    if libosmos and worker_slots not in (None, 4):
        raise ValueError('Shared Muse requires four libosmos slots')
    if libosmos or (worker_slots == 4 and (OSMOS_ID.is_symlink() or OSMOS_ID.exists())):
        info = OSMOS_ID.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or info.st_size > 65):
            raise ValueError('Invalid libosmos image selector')
        image = OSMOS_ID.read_text().strip()
        store, files = OSMOS_STORE, OSMOS_FILES
    if store.parent.is_symlink() or store.is_symlink():
        raise ValueError('Expected a private Muse Glimmer directory')
    for name, size in files:
        path = store / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size != size:
            raise ValueError(f'Expected verified Muse Glimmer asset {name}')
    return command(port, worker_slots, image, native_osmos=libosmos and worker_slots is None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stop', action='store_true')
    parser.add_argument('--libosmos', action='store_true', help='Require the installed libosmos image')
    parser.add_argument('--worker-slots', type=int, choices=(3, 4))
    parser.add_argument('port', nargs='?', type=int)
    args = parser.parse_args()
    if os.geteuid() == 0 or args.stop == (args.port is not None):
        parser.error('Run as the serving account with PORT or --stop')
    if args.stop:
        stop(args.worker_slots)
        return
    os.umask(0o077)
    os.execv(PODMAN, selected_command(args.port, args.worker_slots, libosmos=args.libosmos))


if __name__ == '__main__':
    main()
