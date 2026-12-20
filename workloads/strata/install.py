#!/usr/bin/python3 -I
"""Verify NemoChonk assets and add a Strata chat route to the serving account."""
import argparse
import concurrent.futures
import copy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / 'gufo')]
sys.path.append('/usr/share/ai-box')
import build
import download
import gufo_profiles
import serve_strata as server

MODEL = server.MODEL
REQUESTS = ['chat_completion', 'chat_completion_stream']
LAUNCH = './.local/bin/serve-strata ${PORT}'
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
    route, catalog = copy.deepcopy(route), copy.deepcopy(catalog)
    route.setdefault('port', 8080)
    providers = route.setdefault('providers', {})
    chat = providers.setdefault('local-chat', {'models': [], 'requests': REQUESTS.copy()})
    if set(chat['requests']) != set(REQUESTS):
        raise ValueError('Existing local-chat policy differs from the Strata chat operations')
    if MODEL not in chat['models']:
        chat['models'].append(MODEL)
    models = catalog['models']
    previous = models.get(MODEL)
    if previous is not None and previous.get('cmd') != LAUNCH:
        raise ValueError(f'Model ID already belongs to another launcher: {MODEL}')
    models[MODEL] = dict(cmd=LAUNCH, cmdStop='./.local/bin/serve-strata --stop',
                         network='router', checkEndpoint='/health',
                         ttl=previous.get('ttl', 900) if previous else 900)
    return route, catalog


def local_image():
    raw = subprocess.check_output(['podman', 'image', 'inspect', build.TAG], text=True)
    image, = json.loads(raw)
    if image['Labels'].get('org.opencontainers.image.revision') != build.REVISION:
        raise ValueError('Build the pinned Strata revision first')
    server.command(image['Id'], 10001)
    return image['Id']


def systemctl(*args):
    subprocess.run(['systemctl', '--user', *args], check=True)


def install(fetch, activate):
    import bifrost
    import llama_swap

    image = local_image()
    llama_swap.initialize()
    llama_swap.private_dir(server.STORE.parent)
    verify_assets(fetch)
    config = bifrost.directory().parent
    route_path = config / 'bifrost-backend.json'
    catalog_path = config / 'llama-swap/config.json'
    route = bifrost.backend_route() if route_path.exists() else {}
    if 'port' in route and 'providers' not in route or (
            not route_path.exists() and (config / 'config.json').exists()):
        raise ValueError('Migrate the single backend to an explicit llama-swap catalog first')
    catalog = (json.loads(llama_swap.private_read(catalog_path), object_pairs_hook=bifrost.unique_fields)
               if catalog_path.exists() else {'models': {}})
    route, catalog = merge(route, catalog)
    llama_swap.render(route, catalog, llama_swap.backend_key(config / 'api-key'))
    launcher = Path.home() / '.local/bin/serve-strata'
    unit = Path.home() / '.config/systemd/user/ai-box-swap-engines.service.d/strata.conf'
    updates = {
        launcher: (HERE / 'serve_strata.py').read_text(),
        server.IMAGE_FILE: image + '\n',
        unit: '[Service]\nLimitMEMLOCK=infinity\n',
        route_path: json.dumps(route, indent=2) + '\n',
        catalog_path: json.dumps(catalog, indent=2) + '\n',
    }
    backup = config / 'backups' / datetime.now(timezone.utc).strftime('strata-%Y%m%dT%H%M%S.%fZ')
    backup.mkdir(mode=0o700, parents=True)
    for path in updates:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.exists():
            bifrost.private_write(backup / path.name, llama_swap.private_read(path))
    print(f'Prior configuration in {backup}', flush=True)
    router, gateway = 'ai-box-llama-swap.service', 'ai-box-bifrost.service'
    if activate:
        systemctl('stop', router)
    try:
        for path, value in updates.items():
            bifrost.private_write(path, value)
        launcher.chmod(0o700)
        if llama_swap.check():
            raise ValueError('llama-swap rejected the new configuration')
        if activate:
            systemctl('daemon-reload')
            systemctl('restart', router)
            systemctl('restart', gateway)
    except BaseException:
        for path in updates:
            saved = backup / path.name
            if saved.exists():
                bifrost.private_write(path, saved.read_text())
                if path == launcher:
                    path.chmod(0o700)
            else:
                path.unlink(missing_ok=True)
        if activate:
            systemctl('daemon-reload')
            systemctl('restart', router, gateway)
        raise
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
