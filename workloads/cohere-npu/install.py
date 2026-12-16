#!/usr/bin/python3 -I
"""Install this operator-managed workload in the serving user's rootless Podman store."""
import argparse
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

sys.path.insert(0, '/usr/share/ai-box')
import bifrost

SOURCE = Path(__file__).resolve().parent
STORAGE = Path('/var/models')
MODEL = 'cohere-transcribe-2-nano'
UNIT = 'ai-box-speech.service'
ENGINE = 'ai-box-speech.container'
DIGEST = re.compile(r'sha256:[a-f0-9]{64}')


def pull_image(unit, digest):
    # Resolve the published alias once. Use that exact manifest for both
    # model acquisition and the installed Quadlet, including after reboots.
    source, = [line[6:] for line in unit.splitlines() if line.startswith('Image=')]
    if not re.fullmatch(r'ghcr\.io/[a-z0-9._-]+/[a-z0-9._-]+-cohere-npu:latest', source):
        raise ValueError('Expected the Cohere CI image in the Quadlet template')
    repository = source.removesuffix(':latest')
    if digest is not None and not DIGEST.fullmatch(digest):
        raise ValueError('Expected --digest sha256:<64 lowercase hex digits>')
    reference = source if digest is None else f'{repository}@{digest}'
    subprocess.run(['podman', 'pull', '--quiet', reference], check=True)
    resolved = subprocess.check_output(
        ['podman', 'image', 'inspect', '--format', '{{.Digest}}', reference], text=True).strip()
    if not DIGEST.fullmatch(resolved) or (digest is not None and resolved != digest):
        raise ValueError('Invalid or unexpected speech image digest')
    pinned = f'{repository}@{resolved}'
    return pinned, unit.replace(f'Image={source}', f'Image={pinned}')


def private(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError(f'Unsafe serving account path: {path}')


def install(digest=None):
    if os.getuid() == 0 or not os.access('/dev/accel/accel0', os.R_OK | os.W_OK):
        raise ValueError('Run as the unprivileged serving account with AMD NPU access')
    if getattr(bifrost, 'SPEECH_MODEL', None) != MODEL:
        raise ValueError('Boot the uCore image with speech routing before installing')
    os.umask(0o077)
    info = STORAGE.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError('Prepare /var/models with ai-box-provision --model-storage')
    config = bifrost.directory().parent
    private(config)
    route_file = config / 'bifrost-backend.json'
    if route_file.is_symlink() or route_file.exists() or (config / 'config.json').exists():
        route = bifrost.backend_route()
    else:
        route = {}
    route['speech'] = True
    bifrost.configuration(**route)
    units = Path.home() / '.config/containers/systemd'
    private(units)
    destination = units / ENGINE
    # Do not run an old API sidecar alongside the integrated server.
    for name in (ENGINE, 'ai-box-speech-api.container'):
        unit = units / name
        if unit.is_symlink() or unit.exists():
            raise ValueError(f'Existing unit left in place. Retire it before reinstalling: {unit}')
        service = unit.with_suffix('.service').name
        if subprocess.run(['systemctl', '--user', 'is-active', '--quiet', service]).returncode == 0:
            raise ValueError(f'Stop {service} before updating its files')
    image, rendered = pull_image((SOURCE / ENGINE).read_text(), digest)
    private(STORAGE / 'stt')
    weights = STORAGE / 'stt' / MODEL
    private(weights)
    # Only this step writes weights. No credentials or devices are mounted.
    subprocess.run(['podman', 'run', '--rm', '--pull=never', '--userns=keep-id', '--read-only',
                    '--network=pasta:--no-map-gw,--map-guest-addr,none', '--http-proxy=false',
                    '--security-opt=no-new-privileges', '--cap-drop=all', '--env=HOME=/tmp/flm-home',
                    '--volume', f'{weights}:/models:rw,Z', '--entrypoint=/bin/sh', image, '-ec',
                    'mkdir -p "$HOME" && exec flm pull cohere-transcribe2:nano'], check=True)
    # The image helper owns all Bifrost credentials, including the key mounted by the unit.
    bifrost.install(**route)
    bifrost.private_write(route_file, json.dumps(route, indent=2) + '\n')
    bifrost.private_write(destination, rendered)
    subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True)
    subprocess.run(['systemctl', '--user', 'start', UNIT], check=True)
    subprocess.run(['systemctl', '--user', 'restart', 'ai-box-bifrost.service'], check=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--digest', help='Install a specific published sha256 digest instead of resolving latest')
    args = parser.parse_args()
    try:
        install(args.digest)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f'Speech installation failed: {error}')
