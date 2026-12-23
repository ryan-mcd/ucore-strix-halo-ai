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

sys.path.append('/usr/share/ai-box')
import bifrost
import llama_swap

SOURCE = Path(__file__).resolve().parent
sys.path.insert(0, str(SOURCE))
import gufo_profiles
from download import verified

NEMO = gufo_profiles.NEMO
CHAT = ['chat_completion', 'chat_completion_stream']
OPERATIONS = ['chat_completion', 'chat_completion_stream', 'responses', 'responses_stream']
LAUNCH = './.local/bin/serve-gufo ${MODEL_ID} ${PORT}'
QWEN = 'qwen4-35b-a3b'


def merge(route, catalog, models):
    route = json.loads(json.dumps(route))
    catalog = json.loads(json.dumps(catalog))
    route.setdefault('port', 8080)
    agents = [name for name in models if name != NEMO]
    # Keep legacy agent routes. NemoChonk uses Chat Completions only.
    if 'providers' not in route and agents:
        route['providers'] = {'local': {'models': agents.copy(), 'requests': OPERATIONS.copy()}}
    providers = route.setdefault('providers', {})
    if agents:
        provider = providers.setdefault('local-agent', {'models': [], 'requests': OPERATIONS.copy()})
        provider['models'] = list(dict.fromkeys([*provider['models'], *agents]))
        provider['requests'] = list(dict.fromkeys([*provider['requests'], *OPERATIONS]))
    if NEMO in models:
        chat = providers.setdefault('local-chat', {'models': [], 'requests': CHAT.copy()})
        if set(chat['requests']) != set(CHAT):
            raise ValueError('Existing local-chat policy differs from the chat operations')
        if NEMO not in chat['models']:
            chat['models'].append(NEMO)
    catalog.setdefault('models', {})
    for name, profile in models.items():
        if name == QWEN and name in catalog['models'].get(QWEN + '-worker', {}).get('aliases', []):
            name += '-1m'
        existing = catalog['models'].get(name)
        # Migrate only the known predecessor for this public ID.
        migrating = (name == NEMO and existing is not None
                     and existing.get('cmd') == './.local/bin/serve-strata ${PORT}'
                     and existing.get('cmdStop') == './.local/bin/serve-strata --stop')
        if existing and existing.get('cmd') != LAUNCH and not migrating:
            raise ValueError(f'Model ID already belongs to another launcher: {name}')
        catalog['models'][name] = {
            'cmd': LAUNCH,
            'cmdStop': './.local/bin/serve-gufo --stop ${MODEL_ID}',
            'checkEndpoint': '/ready', 'network': 'router', 'ttl': profile.get('ttl', 900)
        }
        if name == NEMO and name in catalog.get('coResident', []):
            catalog['models'][name]['ttl'] = 0
    return route, catalog


def snapshot(profiles, catalog, installed):
    """Keep earlier selections, including operator profiles outside this checkout."""
    models = dict(profiles['models'])
    installed_ids = {QWEN if name == QWEN + '-1m' else name
                     for name, entry in catalog['models'].items() if entry.get('cmd') == LAUNCH}
    kept = sorted(installed_ids.difference(models))
    if kept:
        previous = gufo_profiles.read(installed)
        if previous['runtime'] != profiles['runtime']:
            raise ValueError('Select all installed Gufo models when changing runtimes')
        models.update(gufo_profiles.select(previous['models'], kept))
    return dict(profiles, models=models)


def install(assets, activate, selected=None):
    if os.geteuid() == 0:
        raise ValueError('Run as the serving account')
    os.umask(0o077)
    profiles = gufo_profiles.load(SOURCE, selected)
    models = profiles['models']
    llama_swap.initialize()
    assets = assets.resolve()
    storage = llama_swap.MODEL_DIR / 'llm'
    llama_swap.private_dir(storage)
    def source_asset(model, spec):
        source = gufo_profiles.asset_path(assets, model, spec)
        return source if source.exists() else gufo_profiles.asset_path(storage, model, spec)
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
    catalog = (json.loads(llama_swap.private_read(catalog_file), object_pairs_hook=gufo_profiles.unique_fields)
               if catalog_file.exists() else {'models': {}})
    # The launcher is shared even when updating a single model.
    for spec in catalog['models'].values():
        if spec.get('cmd') == LAUNCH:
            spec['network'] = 'router'
    route, catalog = merge(route, catalog, models)
    llama_swap.render(route, catalog, llama_swap.backend_key(config / 'api-key'))
    runtime = Path.home() / '.local/share/ai-box/gufo'
    scripts = Path.home() / '.local/bin'
    installed = runtime / 'profiles.json'
    combined = snapshot(profiles, catalog, installed)
    backup = config / 'backups' / ('gufo-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ'))
    backup.mkdir(mode=0o700, parents=True)
    for path in (route_file, catalog_file, installed, scripts / 'serve-gufo',
                 runtime / 'gufo_profiles.py'):
        if path.exists():
            shutil.copyfile(path, backup / path.name)
    for model, profile in models.items():
        for spec in profile['files']:
            old = source_asset(model, spec)
            target = gufo_profiles.asset_path(storage, model, spec)
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if old != target:
                if target.exists():
                    if not verified(target, spec):
                        raise ValueError(f'Existing different asset {target}')
                else:
                    old.replace(target)
    runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
    scripts.mkdir(mode=0o700, parents=True, exist_ok=True)
    # A previous launcher may still own a proxy. Let it finish cleanup before
    # replacing its stop command or changing the router's port forwards.
    if activate:
        subprocess.run(['systemctl', '--user', 'stop', 'ai-box-llama-swap.service'], check=True)
    bifrost.private_write(runtime / 'gufo_profiles.py', (SOURCE / 'gufo_profiles.py').read_text())
    bifrost.private_write(installed, json.dumps(combined, indent=2) + '\n')
    bifrost.private_write(scripts / 'serve-gufo', (SOURCE / 'serve-gufo').read_text())
    (scripts / 'serve-gufo').chmod(0o700)
    unit = Path.home() / '.config/systemd/user/ai-box-swap-engines.service.d/gufo.conf'
    unit.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    bifrost.private_write(unit, '[Service]\nLimitMEMLOCK=infinity\n')
    bifrost.private_write(route_file, json.dumps(route, indent=2) + '\n')
    bifrost.private_write(catalog_file, json.dumps(catalog, indent=2) + '\n')
    bifrost.install(**route)
    if activate:
        if llama_swap.check():
            raise ValueError('llama-swap rejected the installed configuration')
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
    for name, profile in models.items():
        print(f"Installed {name} with context={profile['context']}, sessions={profile['sessions']}, "
              f"speculative={profile.get('speculative', 'off')}")
    print(f'Previous route and catalog retained under {backup}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets', type=Path, default=Path('/var/models/llm'))
    parser.add_argument('--activate', action='store_true')
    parser.add_argument('--model', action='append', help='Profile ID (repeatable, default all)')
    args = parser.parse_args()
    install(args.assets, args.activate, args.model)
