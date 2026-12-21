#!/usr/bin/python3 -I
"""Select the four-lane Muse worker engine without restarting the router."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / 'gufo'), str(HERE.parent / 'muse')]
sys.path.append('/usr/share/ai-box')
import bifrost
import download
import llama_swap
import serve_muse as server


def idle():
    result = subprocess.run([server.PODMAN, 'container', 'exists', server.CONTAINER + '-worker'])
    if result.returncode != 1:
        raise ValueError('Wait for the Muse worker to unload and verify Podman is available')


def check_image(image):
    args = server.command(10001, 4, image)
    args[args.index('--network=container:ai-box-llama-swap')] = '--network=none'
    # --check reads the tokenizer without starting the GPU engine.
    args = [a for a in args if not a.startswith(('--device=', '--ulimit=memlock=', '--group-add='))]
    subprocess.run(args[:-2] + ['--check'], check=True, timeout=120)


def install(restore):
    idle()
    selector = server.OSMOS_ID
    llama_swap.private_dir(selector.parent)
    if restore:
        selector.unlink(missing_ok=True)
        print('Restored llama.cpp for the next four-worker load')
        return
    catalog = Path.home() / '.config/ai-box/llama-swap/config.json'
    model = json.loads(llama_swap.private_read(catalog))['models'].get(server.WORKER, {})
    if (model.get('cmd') != './.local/bin/serve-muse --worker-slots 4 ${PORT}'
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
    image = subprocess.check_output([server.PODMAN, 'image', 'inspect', '--format={{.Id}}',
                                     'localhost/ai-box-libosmos:0.34.3'], text=True).strip()
    idle()
    check_image(image)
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
    install(args.restore)
