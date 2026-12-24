#!/usr/bin/python3 -I
"""Install the resident Bolt GPU server and its independent Bifrost provider."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

SOURCE = Path(__file__).resolve().parent
sys.path.insert(0, str(SOURCE.parent / 'gufo'))
import download

MODEL = 'nemotron-bolt-e4b'
WEIGHTS = {
    'repo': 'nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB',
    'revision': 'f42033d1f1cbbb6c01610ee05d33644e7a611f49',
    'path': 'Nemotron-3.5-Bolt-E4B-Q4_K_M.gguf',
    'size': 6_180_446_624,
    'sha256': '813360d24b7a366bd376f6ad479d4064d33c00568a9ca69eee514832f31f6514',
}
STORE = Path('/var/models')
UNIT = 'ai-box-bolt.container'
SERVICE = 'ai-box-bolt.service'
GATEWAY = 'ai-box-bifrost.service'


def private(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError(f'Unsafe serving account directory: {path}')


def control(*args):
    subprocess.run(['systemctl', '--user', *args], check=True)


def prepare(unit):
    image, = [line[6:] for line in unit.splitlines() if line.startswith('Image=')]
    if not re.fullmatch(r'ghcr\.io/ggml-org/llama\.cpp@sha256:[0-9a-f]{64}', image):
        raise ValueError('Expected the digest-pinned llama.cpp server')
    if subprocess.run(['podman', 'image', 'exists', image]).returncode:
        subprocess.run(['podman', 'pull', image], check=True)
    root = STORE / 'llm'
    private(root)
    private(root / MODEL)
    with ThreadPoolExecutor(max_workers=8) as pool:
        download.fetch(root, MODEL, WEIGHTS, pool)


def install(bifrost):
    if os.geteuid() == 0 or not os.access('/dev/dri/renderD128', os.R_OK | os.W_OK):
        raise ValueError('Run as the non-root serving account with render node access')
    if getattr(bifrost, 'ASSISTANT_MODEL', None) != MODEL:
        raise ValueError('Boot an image with the local-assistant Bifrost provider first')
    info = STORE.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError('Prepare /var/models with ai-box-provision --model-storage')
    os.umask(0o077)
    config = bifrost.directory().parent
    private(config)
    route_file = config / 'bifrost-backend.json'
    legacy = config / 'config.json'
    previous = route_file.read_text() if not route_file.is_symlink() and route_file.exists() else None
    route = bifrost.backend_route() if previous is not None or route_file.is_symlink() or legacy.exists() else {}
    updated = dict(route, assistant=True)
    bifrost.configuration(**updated)
    units = Path.home() / '.config/containers/systemd'
    private(units)
    destination = units / UNIT
    unit = (SOURCE / UNIT).read_text()
    if destination.is_symlink() or (destination.exists() and destination.read_text() != unit):
        raise ValueError('Refusing to overwrite a different Bolt unit')
    fresh = not destination.exists()
    if fresh and subprocess.run(['podman', 'container', 'exists', 'ai-box-bolt']).returncode != 1:
        raise ValueError('Cannot confirm the Bolt container name is free')
    prepare(unit)
    if previous is not None and not route.get('assistant'):
        backup = config / 'backups' / datetime.now(timezone.utc).strftime('bolt-%Y%m%dT%H%M%S.%fZ')
        private(backup)
        bifrost.private_write(backup / route_file.name, previous)
        print(f'Prior routing in {backup}')
    gateway_changed = False
    try:
        # Creates the private backend key before the bind mount. The running
        # gateway is untouched until the authenticated server is ready.
        bifrost.install(**updated)
        if fresh:
            bifrost.private_write(destination, unit)
        control('daemon-reload')
        control('start', SERVICE)
        if not route.get('assistant'):
            bifrost.private_write(route_file, json.dumps(updated, indent=2) + '\n')
            gateway_changed = True
            control('restart', GATEWAY)
        else:
            control('start', GATEWAY)
    except BaseException:
        if gateway_changed:
            if previous is None:
                route_file.unlink()
            else:
                bifrost.private_write(route_file, previous)
        if fresh:
            subprocess.run(['systemctl', '--user', 'stop', SERVICE])
            destination.unlink(missing_ok=True)
            control('daemon-reload')
        if route:
            bifrost.install(**route)
            if gateway_changed:
                control('restart', GATEWAY)
        raise


if __name__ == '__main__':
    sys.path.insert(0, '/usr/share/ai-box')
    import bifrost
    try:
        install(bifrost)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f'Bolt installation failed: {exc}')
