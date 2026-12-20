#!/usr/bin/python3 -I
"""Opt into co-resident Strata and Gufo engines on the 116 GiB GTT host."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.append('/usr/share/ai-box')
from swarm import DEFAULT_SLOTS, NEMO, QWEN, SLOTS

PAIR = [NEMO, QWEN]


def pair(catalog, profiles, slots=DEFAULT_SLOTS):
    if type(slots) is not int or not 1 <= slots <= SLOTS:
        raise ValueError('Invalid swarm slot count')
    if 'coResident' in catalog and catalog['coResident'] != PAIR:
        raise ValueError('Another pair is configured')
    models = catalog['models']
    if (models.get(NEMO, {}).get('cmd') != './.local/bin/serve-strata ${PORT}' or
            models.get(QWEN, {}).get('cmd') != './.local/bin/serve-gufo ${MODEL_ID} ${PORT}'):
        raise ValueError('Install the Strata and Gufo launchers first')
    profile = profiles['models'][QWEN]
    if (profile['context'] != 65536 or profile.get('speculative') != 'dflash2'
            or profile.get('cache_ram_bytes', 4 * 1024**3) != 4 * 1024**3):
        raise ValueError('Expected the standard 64K Qwen4 DFlash2 profile')
    catalog['coResident'] = PAIR
    models[NEMO]['ttl'] = 0
    models[QWEN]['concurrencyLimit'] = slots
    profile['sessions'] = slots


def configure(activate, slots=DEFAULT_SLOTS):
    import bifrost
    import llama_swap

    cfg = bifrost.directory().parent
    cat = cfg / 'llama-swap/config.json'
    gufo = Path.home() / '.local/share/ai-box/gufo/profiles.json'
    old = {p: llama_swap.private_read(p) for p in (cat, gufo)}
    new = {p: json.loads(v, object_pairs_hook=bifrost.unique_fields) for p, v in old.items()}
    pair(new[cat], new[gufo], slots)
    route = bifrost.backend_route()
    for provider, model in [('local-chat', NEMO), ('local-agent', QWEN)]:
        if model not in route['providers'][provider]['models']:
            raise ValueError(f'Missing {provider}/{model}')
    llama_swap.render(route, new[cat], llama_swap.backend_key(cfg / 'api-key'))
    backup = cfg / 'backups' / datetime.now(timezone.utc).strftime('swarm-%Y%m%dT%H%M%S.%fZ')
    backup.mkdir(parents=True, mode=0o700)
    for path, contents in old.items():
        bifrost.private_write(backup / path.name, contents)
    print(f'Previous settings in {backup}', flush=True)
    unit = 'ai-box-llama-swap.service'

    def control(action):
        subprocess.run(['systemctl', '--user', action, unit], check=True)

    if activate:
        control('stop')
    try:
        for path, settings in new.items():
            bifrost.private_write(path, json.dumps(settings, indent=2) + '\n')
        if llama_swap.check():
            raise ValueError('Invalid llama-swap configuration')
        if activate:
            control('start')
    except BaseException:
        for path, contents in old.items():
            bifrost.private_write(path, contents)
        if activate:
            control('restart')
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--activate', action='store_true', help='Restart the router')
    parser.add_argument('--slots', type=int, default=DEFAULT_SLOTS,
                        help=f'Qwen4 server slots (1–{SLOTS}, default {DEFAULT_SLOTS})')
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error('Run as the serving account')
    os.umask(0o077)
    configure(args.activate, args.slots)
