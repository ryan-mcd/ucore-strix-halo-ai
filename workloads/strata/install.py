#!/usr/bin/python3 -I
"""Verify NemoChonk assets and add a Strata chat route to the serving account."""
import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent), str(HERE.parent / 'gufo')]
sys.path.append('/usr/share/ai-box')
import build
import chat_install
import download
import gufo_profiles
import serve_strata as server

MODEL = server.MODEL
ENGINE = 'strata'
REPO = 'unsloth/NemoChonk-Nano-95B-A7B-Preview-GGUF'
REVISION = '25d0e9572ce7fec24a70273d1b1e745f5f052290'
ASSETS = [
    (server.FIRST, 49963182176, '6ec65a7884ab65aa334d30bdfd8f918a779ee9d35745221f1950abf883701392'),
    (server.SECOND, 8061577568, '9186494fce5b6b12c1dd8a3dfc8ce05d28cc10bd8b6d5e82c95be21d1b286c26'),
    (server.DRAFT, 3530492736, '634a6f417421b99bc16e02e1844e55b352406de3adbbd84e4df6fbb536ba69ce'),
]


def verify_assets(fetch):
    storage = server.STORE.parent
    if storage.is_symlink() or not storage.is_dir():
        raise ValueError('Prepare /var/models/llm before installing Strata')
    with concurrent.futures.ThreadPoolExecutor(max_workers=24) as pool:
        for name, size, digest in ASSETS:
            spec = dict(path=name, size=size, sha256=digest, repo=REPO, revision=REVISION)
            path = gufo_profiles.asset_path(storage, MODEL, spec)
            if fetch:
                download.fetch(storage, MODEL, spec, pool)
            elif not download.verified(path, spec):
                raise ValueError(f'Unverified asset {name}. Use --download to stage it.')


def merge(route, catalog):
    return chat_install.merge(route, catalog, MODEL, ENGINE)


def local_image():
    raw = subprocess.check_output(['podman', 'image', 'inspect', build.TAG], text=True)
    image, = json.loads(raw)
    if image['Labels'].get('org.opencontainers.image.revision') != build.REVISION:
        raise ValueError('Build the pinned Strata revision first')
    server.command(image['Id'], 10001)
    return image['Id']


def install(fetch, activate):
    import llama_swap

    image = local_image()
    llama_swap.initialize()
    llama_swap.private_dir(server.STORE.parent)
    verify_assets(fetch)
    unit = Path.home() / '.config/systemd/user/ai-box-swap-engines.service.d/strata.conf'
    chat_install.install(MODEL, ENGINE, HERE / 'serve_strata.py', activate, {
        server.IMAGE_FILE: image + '\n',
        unit: '[Service]\nLimitMEMLOCK=infinity\n',
    })
    print(f'Configured local-chat/{MODEL}, context {server.CONTEXT}, adaptive MTP depth 3')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--download', action='store_true', help='Fetch missing pinned weights')
    parser.add_argument('--activate', action='store_true', help='Restart llama-swap and Bifrost')
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error('Run as the serving account')
    os.umask(0o077)
    install(args.download, args.activate)
