#!/usr/bin/python3 -I
"""Select the four-lane Muse worker engine without restarting the router."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / 'gufo'), str(HERE.parent / 'muse')]
sys.path.append('/usr/share/ai-box')
import bifrost
import download
import llama_swap
import serve_muse as server

IMAGE = 'ghcr.io/ryan-mcd/ucore-strix-halo-ai-libosmos@sha256:13024dfe09c376f46df25168e2103f386b696f8622425c8264aa5ba1fba73c89'


def pull_image():
    if not re.fullmatch(r'ghcr\.io/ryan-mcd/ucore-strix-halo-ai-libosmos@sha256:[0-9a-f]{64}', IMAGE):
        raise ValueError('Expected a pinned libosmos release')
    subprocess.run([server.PODMAN, 'pull', '--policy=missing', IMAGE], check=True)
    result = subprocess.check_output([server.PODMAN, 'image', 'inspect',
                                      '--format={{.Digest}} {{.Id}}', IMAGE], text=True)
    digest, image = result.split()
    if digest != IMAGE.split('@')[1] or not re.fullmatch('[0-9a-f]{64}', image):
        raise ValueError('Unexpected libosmos manifest digest or image ID')
    return image


def idle():
    for name in (server.CONTAINER + '-worker', server.CONTAINER):
        result = subprocess.run([server.PODMAN, 'container', 'exists', name])
        if result.returncode != 1:
            raise ValueError('Swap out Muse and verify Podman is available')


def check_image(image, config=None):
    args = server.command(10001, 4, image, config=config)
    args[args.index('--network=container:ai-box-llama-swap')] = '--network=none'
    # --check reads the tokenizer without starting the GPU engine.
    args = [a for a in args if not a.startswith(('--device=', '--ulimit=memlock=', '--group-add='))]
    subprocess.run(args[:-2] + ['--check'], check=True, timeout=120)


def install(restore):
    idle()
    selector = server.OSMOS_ID
    llama_swap.private_dir(selector.parent)
    catalog = Path.home() / '.config/ai-box/llama-swap/config.json'
    model = (json.loads(llama_swap.private_read(catalog))['models'].get(server.WORKER, {})
             if catalog.exists() else {})
    if restore:
        if model.get('aliases'):
            raise ValueError('Run swarm/configure.py --no-share-workers before restoring llama.cpp')
        selector.unlink(missing_ok=True)
        print('Restored llama.cpp for the next four-worker load')
        return
    if (model.get('cmd') not in ('./.local/bin/serve-muse --worker-slots 4 ${PORT}',
                                 './.local/bin/serve-muse --libosmos --worker-slots 4 ${PORT}')
            or model.get('network') != 'router' or model.get('concurrencyLimit') != 4):
        raise ValueError('Configure the four-worker Muse swarm first')
    launcher = Path.home() / '.local/bin/serve-muse'
    llama_swap.private_dir(launcher.parent)
    previous = llama_swap.private_read(launcher)
    for directory in (server.OSMOS_STORE.parent, server.OSMOS_STORE):
        llama_swap.private_dir(directory)
    for spec in json.loads((HERE / 'assets.json').read_text()):
        if not download.verified(server.OSMOS_STORE / spec['path'], spec):
            raise ValueError('Run workloads/libosmos/download_models.py to verify the Muse files')
    image = pull_image()
    idle()
    # Existing signed images have a text-only default. Validate the exact
    # read-only override before replacing any live configuration.
    with tempfile.TemporaryDirectory(dir=selector.parent) as temp:
        config = Path(temp) / 'osmos.json'
        bifrost.private_write(config, (HERE / 'osmos.json').read_text())
        check_image(image, config)
        idle()
        config.replace(selector.with_name('osmos.json'))
    source = (HERE.parent / 'muse/serve_muse.py').read_text()
    if source != previous:
        backup = selector.parent / 'previous-launcher'
        bifrost.private_write(backup, previous)
        try:
            bifrost.private_write(launcher, source)
            launcher.chmod(0o700)
        except BaseException:
            bifrost.private_write(launcher, previous)
            launcher.chmod(0o700)
            raise
    bifrost.private_write(selector, image + '\n')
    print(f'Selected libosmos {image} for the next four-worker load')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--restore', action='store_true', help='Return workers to llama.cpp')
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error('Run as the serving account')
    os.umask(0o077)
    try:
        install(args.restore)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f'libosmos installation failed: {error}')
