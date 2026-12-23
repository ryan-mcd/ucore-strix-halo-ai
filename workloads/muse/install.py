#!/usr/bin/python3 -I
"""Verify the Muse Glimmer target and DFlash-2 GGUFs and add the private chat route."""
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
import chat_install
import download
import gufo_profiles
import serve_muse as server

ASSET = dict(
    repo='unsloth/Muse-Glimmer-1.5-30B-GGUF',
    revision='ed6648bec6218743a833b54606b4ab8a6fce0d87',
    path=server.FILE, size=server.SIZE,
    sha256='638bff03d01a73b9a6efb869f8044e629f42664e947d1fc41956cdc192d584fa')
DRAFTER = dict(ASSET, path=server.DRAFT, size=server.DRAFT_SIZE,
               sha256='06617fd223cfaaa9ced6eb06d926a63e28b91f3ddfe9601de39933203f0e4be9')


def install(fetch, activate):
    import llama_swap

    llama_swap.initialize()
    catalog = Path.home() / '.config/ai-box/llama-swap/config.json'
    if catalog.exists() and server.MODEL in json.loads(llama_swap.private_read(catalog))[
            'models'].get(server.WORKER, {}).get('aliases', []):
        raise ValueError('Shared Muse uses workloads/libosmos/install.py. Disable sharing before installing llama.cpp.')
    storage = server.STORE.parent
    llama_swap.private_dir(storage)
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
        for spec in (ASSET, DRAFTER):
            path = gufo_profiles.asset_path(storage, server.MODEL, spec)
            if fetch:
                download.fetch(storage, server.MODEL, spec, pool)
            elif not download.verified(path, spec):
                raise ValueError(f'Unverified {spec["path"]}. Use --download to fetch it.')
    if fetch:
        subprocess.run([server.PODMAN, 'pull', '--policy=missing', server.IMAGE], check=True)
    subprocess.run([server.PODMAN, 'image', 'exists', server.IMAGE], check=True)
    chat_install.install(server.MODEL, 'muse', HERE / 'serve_muse.py', activate)
    print(f'Configured local-chat/{server.MODEL} with {server.SLOTS} native-context slots')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--download', action='store_true', help='Fetch missing weights and image')
    parser.add_argument('--activate', action='store_true', help='Restart llama-swap and Bifrost')
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error('Run as the serving account')
    os.umask(0o077)
    install(args.download, args.activate)
