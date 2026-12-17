#!/usr/bin/python3 -I
"""Install verified Gufo assets and merge the serving account's model routes."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

sys.path.insert(0, '/usr/share/ai-box')
import bifrost
import llama_swap

SOURCE = Path(__file__).resolve().parent
sys.path.insert(0, str(SOURCE))
from download import verified

OPERATIONS = ['chat_completion', 'chat_completion_stream', 'responses', 'responses_stream']


def merge(route, catalog, models):
    route = json.loads(json.dumps(route))
    catalog = json.loads(json.dumps(catalog))
    route.setdefault('port', 8080)
    # Preserve the legacy local/ prefix when moving a port-only installation.
    providers = route.setdefault('providers', {
        'local': {'models': list(models), 'requests': OPERATIONS.copy()}
    })
    provider = providers.setdefault('local-agent', {'models': [], 'requests': OPERATIONS.copy()})
    provider['models'] = list(dict.fromkeys([*provider['models'], *models]))
    provider['requests'] = list(dict.fromkeys([*provider['requests'], *OPERATIONS]))
    catalog.setdefault('models', {})
    for name in models:
        catalog['models'][name] = {
            'cmd': './.local/bin/serve-gufo ${MODEL_ID} ${PORT}',
            'cmdStop': './.local/bin/serve-gufo --stop ${MODEL_ID}',
            'checkEndpoint': '/ready', 'network': 'router', 'ttl': 900
        }
    return route, catalog


def install(assets, activate, selected=None):
    if os.geteuid() == 0:
        raise ValueError('Run as the serving account')
    os.umask(0o077)
    llama_swap.initialize()
    profiles = json.loads((SOURCE / 'profiles.json').read_text())
    models = {name: spec for name, spec in profiles['models'].items()
              if selected is None or name in selected}
    assets = assets.resolve()
    storage = Path('/var/models/llm')
    def source_asset(model, spec):
        source = assets / model / spec['path']
        return source if source.exists() else storage / model / spec['path']
    # Complete verification before moving assets or changing service configuration.
    for model, profile in models.items():
        for spec in profile['files']:
            if not verified(source_asset(model, spec), spec):
                raise ValueError(f'Unverified asset {model}/{spec["path"]}')
    config = bifrost.directory().parent
    route_file = config / 'bifrost-backend.json'
    catalog_file = config / 'llama-swap/config.json'
    if route_file.exists() or (config / 'config.json').exists():
        route = bifrost.backend_route()
    else:
        route = {'port': 8080}
    catalog = json.loads(llama_swap.private_read(catalog_file)) if catalog_file.exists() else {'models': {}}
    # The launcher is shared even when updating a single model.
    for spec in catalog['models'].values():
        if spec.get('cmd') == './.local/bin/serve-gufo ${MODEL_ID} ${PORT}':
            spec['network'] = 'router'
    route, catalog = merge(route, catalog, models)
    llama_swap.render(route, catalog, llama_swap.backend_key(config / 'api-key'))
    backup = config / 'backups' / ('gufo-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ'))
    backup.mkdir(mode=0o700, parents=True)
    for path in (route_file, catalog_file):
        if path.exists():
            shutil.copyfile(path, backup / path.name)
    for model, profile in models.items():
        for spec in profile['files']:
            old = source_asset(model, spec)
            target = storage / model / spec['path']
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if old != target:
                if target.exists():
                    if not verified(target, spec):
                        raise ValueError(f'Existing different asset {target}')
                else:
                    old.replace(target)
    runtime = Path.home() / '.local/share/ai-box/gufo'
    runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
    scripts = Path.home() / '.local/bin'
    scripts.mkdir(mode=0o700, parents=True, exist_ok=True)
    if SOURCE.resolve() != runtime.resolve():
        shutil.copyfile(SOURCE / 'profiles.json', runtime / 'profiles.json')
    # A previous launcher may still own a proxy. Let it finish cleanup before
    # replacing its stop command or changing the router's port forwards.
    if activate:
        subprocess.run(['systemctl', '--user', 'stop', 'ai-box-llama-swap.service'], check=True)
    shutil.copyfile(SOURCE / 'serve-gufo', scripts / 'serve-gufo')
    (scripts / 'serve-gufo').chmod(0o700)
    unit = Path.home() / '.config/systemd/user/ai-box-swap-engines.service.d/gufo.conf'
    unit.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    bifrost.private_write(unit, '[Service]\nLimitMEMLOCK=infinity\n')
    bifrost.private_write(route_file, json.dumps(route, indent=2) + '\n')
    bifrost.private_write(catalog_file, json.dumps(catalog, indent=2) + '\n')
    bifrost.install(**route)
    if activate:
        subprocess.run(['/usr/bin/ai-box-llama-swap', 'check'], check=True)
        standard = Path('/usr/share/containers/systemd/users/ai-box-llama-swap.container')
        if not standard.exists():
            # Compatibility for images that shipped the vendor file outside
            # Podman's default search path. Future images retain a legacy alias.
            units = Path.home() / '.config/containers/systemd'
            units.mkdir(mode=0o700, parents=True, exist_ok=True)
            link = units / 'ai-box-llama-swap.container'
            if not link.exists() and not link.is_symlink():
                link.symlink_to(llama_swap.QUADLET)
        legacy = Path.home() / '.config/containers/systemd/ai-box-llama.container'
        if legacy.is_symlink():
            raise ValueError('Refusing a legacy Quadlet symlink')
        if legacy.exists():
            subprocess.run(['systemctl', '--user', 'stop', 'ai-box-llama.service'], check=True)
            legacy.replace(backup / legacy.name)
        subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True)
        subprocess.run(['systemctl', '--user', 'restart', 'ai-box-llama-swap.service'], check=True)
        subprocess.run(['systemctl', '--user', 'restart', 'ai-box-bifrost.service'], check=True)
    print(f'Installed {", ".join(models)} with context=65536, sessions=3 and DFlash2.')
    print(f'Previous route and catalog retained under {backup}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets', type=Path, default=Path('/var/models/llm'))
    parser.add_argument('--activate', action='store_true')
    parser.add_argument('--model', choices=['qwen4-35b-a3b', 'inkling-2-mini'], action='append')
    args = parser.parse_args()
    install(args.assets, args.activate, args.model)
