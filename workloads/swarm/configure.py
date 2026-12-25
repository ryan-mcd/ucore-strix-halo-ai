#!/usr/bin/python3 -I
"""Pair Gufo NemoChonk with Qwen4 and optionally Muse Glimmer on the 116 GiB GTT host."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / 'muse')]
sys.path.append('/usr/share/ai-box')
from swarm import (DEFAULT_SLOTS, MUSE, MUSE_ID, MUSE_POOL_ID, NEMO, QWEN, SLOTS,
                   WORKER_ID, muse_pool_spec)

PAIR = [NEMO, WORKER_ID]
RESIDENT_TTL = 0  # No idle expiry. llama-swap still evicts incompatible engines.
WORKER_CMD = './.local/bin/serve-gufo --worker-sessions {slots} ${{MODEL_ID}} ${{PORT}}'


def pair(catalog, profiles, route, slots=DEFAULT_SLOTS):
    if type(slots) is not int or not 1 <= slots <= SLOTS:
        raise ValueError('Invalid swarm slot count')
    legacy = catalog.get('coResident') == [NEMO, QWEN]
    if 'coResident' in catalog and not legacy and catalog['coResident'] != PAIR:
        raise ValueError('Another pair is configured')
    models = catalog['models']
    if any(models.get(name, {}).get('cmd') != './.local/bin/serve-gufo ${MODEL_ID} ${PORT}'
           for name in (NEMO, QWEN)):
        raise ValueError('Install the Gufo NemoChonk and Qwen4 profiles first')
    nemo = profiles['models'].get(NEMO, {})
    if (nemo.get('context') != 1048576 or nemo.get('speculative') != 'mtp'
            or not nemo.get('drafter') or not nemo.get('model', '').startswith('UD-Q4_K_XL/')):
        raise ValueError('Install the native 1M Gufo NemoChonk Q4 MTP profile first')
    profile = profiles['models'][QWEN]
    if (profile['context'] != 1048576 or profile.get('speculative') != 'dflash2'
            or profile.get('cache_ram_bytes', 4 * 1024**3) != 4 * 1024**3):
        raise ValueError('Install the native 1M Qwen4 DFlash2 profile first')
    for provider, model in [('local-chat', NEMO), ('local-agent', QWEN)]:
        if model not in route['providers'][provider]['models']:
            raise ValueError(f'Missing {provider}/{model}')
    old = models.get(WORKER_ID)
    if old is not None and old.get('cmd') != WORKER_CMD.format(slots=old.get('concurrencyLimit')):
        raise ValueError('Worker ID belongs to a different launcher')
    if legacy:
        models[QWEN].pop('concurrencyLimit', None)
    agents = route['providers']['local-agent']['models']
    if WORKER_ID not in agents:
        agents.append(WORKER_ID)
    catalog['coResident'] = PAIR
    models[NEMO]['ttl'] = RESIDENT_TTL
    models[WORKER_ID] = dict(cmd=WORKER_CMD.format(slots=slots),
                             cmdStop='./.local/bin/serve-gufo --stop ${MODEL_ID}',
                             network='router', checkEndpoint='/ready',
                             ttl=RESIDENT_TTL, concurrencyLimit=slots)
    # Refresh an installed alternate even when --muse-slots is omitted.
    if catalog.get('alternateWorker') == MUSE_ID and MUSE_ID in models:
        models[MUSE_ID]['ttl'] = RESIDENT_TTL


def add_muse(catalog, route, slots):
    if type(slots) is not int or slots not in (3, 4):
        raise ValueError('Expected three or four Muse workers')
    if catalog.get('coResident') != PAIR or catalog.get('alternateWorker', MUSE_ID) != MUSE_ID:
        raise ValueError('Expected the NemoChonk and Qwen4 pair without another alternate')
    models = catalog['models']
    chats = route['providers']['local-chat']['models']
    if MUSE not in chats or models.get(MUSE, {}).get('cmd') != './.local/bin/serve-muse ${PORT}':
        raise ValueError('Install the Muse Glimmer workload first')
    prefix = './.local/bin/serve-muse --worker-slots '
    old = models.get(MUSE_ID)
    if old is not None and old.get('cmd') != prefix + str(old.get('concurrencyLimit')) + ' ${PORT}':
        raise ValueError('Muse worker ID belongs to a different launcher')
    if MUSE_ID not in chats:
        chats.append(MUSE_ID)
    catalog['alternateWorker'] = MUSE_ID
    models[MUSE_ID] = dict(cmd=prefix + str(slots) + ' ${PORT}',
                           cmdStop=prefix + str(slots) + ' --stop',
                           network='router', checkEndpoint='/health', ttl=RESIDENT_TTL,
                           concurrencyLimit=slots)


def direct_routes(catalog, route, share):
    """Move standalone IDs to -1m and alias the original names to the workers."""
    models = catalog['models']
    for provider, base, worker in [('local-agent', QWEN, WORKER_ID), ('local-chat', MUSE, MUSE_ID)]:
        if worker not in models:
            continue
        short, long = base + '-256k', base + '-1m'
        spec = models[worker]
        names = route['providers'][provider]['models']
        if base not in names or worker not in names:
            raise ValueError(f'Missing {provider} routes for {base}')
        active = spec.get('aliases') == [base, short]
        if active:
            if (base in models or long not in models or short not in names or long not in names
                    or spec.get('useModelName') != worker):
                raise ValueError(f'Incomplete shared routes for {base}')
            if base == MUSE and (
                    spec.get('cmd') != './.local/bin/serve-muse --libosmos --worker-slots 4 ${PORT}'
                    or models[long].get('cmd') != './.local/bin/serve-muse --libosmos ${PORT}'
                    or models[long].get('concurrencyLimit') != 1
                    or models[long].get('useModelName') != worker):
                raise ValueError('Unexpected shared Muse launcher')
        elif ('aliases' in spec or 'useModelName' in spec or base not in models or
              short in models or long in models or short in names or long in names):
            raise ValueError(f'Conflicting direct routes for {base}')
        if active == share:
            continue
        if share:
            if base == MUSE:
                if spec.get('concurrencyLimit') != 4:
                    raise ValueError('Shared Muse requires four libosmos slots')
                if (spec.get('cmd') != './.local/bin/serve-muse --worker-slots 4 ${PORT}'
                        or models[base].get('cmd') != './.local/bin/serve-muse ${PORT}'
                        or {'useModelName', 'concurrencyLimit'}.intersection(models[base])):
                    raise ValueError('Expected the standard Muse launchers')
            standalone = models.pop(base)
            models[long] = standalone
            names.extend([short, long])
            spec.update(aliases=[base, short], useModelName=worker)
            if base == MUSE:
                spec['cmd'] = './.local/bin/serve-muse --libosmos --worker-slots 4 ${PORT}'
                # The signed pack has one served_name and one 1M KV pool.
                standalone.update(cmd='./.local/bin/serve-muse --libosmos ${PORT}',
                                  useModelName=worker, concurrencyLimit=1)
        else:
            standalone = models.pop(long)
            models[base] = standalone
            names.remove(short)
            names.remove(long)
            del spec['aliases'], spec['useModelName']
            if base == MUSE:
                spec['cmd'] = './.local/bin/serve-muse --worker-slots 4 ${PORT}'
                standalone['cmd'] = './.local/bin/serve-muse ${PORT}'
                del standalone['useModelName'], standalone['concurrencyLimit']

    if MUSE_ID in models:
        names = route['providers']['local-chat']['models']
        present = MUSE_POOL_ID in models
        if present != (MUSE_POOL_ID in names) or (present and models[MUSE_POOL_ID] != muse_pool_spec()):
            raise ValueError('Conflicting all-Muse pool route')
        if share and not present:
            models[MUSE_POOL_ID] = muse_pool_spec()
            names.append(MUSE_POOL_ID)
        elif not share and present:
            del models[MUSE_POOL_ID]
            names.remove(MUSE_POOL_ID)


def configure(activate, slots=None, muse_slots=None, share_workers=None):
    import bifrost
    import llama_swap

    cfg = bifrost.directory().parent
    cat = cfg / 'llama-swap/config.json'
    gufo = Path.home() / '.local/share/ai-box/gufo/profiles.json'
    backend = cfg / 'bifrost-backend.json'
    old = {p: llama_swap.private_read(p) for p in (cat, backend)}
    new = {p: json.loads(v, object_pairs_hook=bifrost.unique_fields) for p, v in old.items()}
    route = new[backend]
    if getattr(bifrost, 'SWARM_WORKER', None) != WORKER_ID:
        raise ValueError('Install the host helpers supporting the separate swarm worker first')
    profiles = json.loads(llama_swap.private_read(gufo), object_pairs_hook=bifrost.unique_fields)
    if slots is None:
        # Migrate the old ten-slot worker, retaining smaller operator limits.
        slots = min(SLOTS, new[cat]['models'].get(WORKER_ID, {}).get('concurrencyLimit', DEFAULT_SLOTS))
    shared = QWEN in new[cat]['models'].get(WORKER_ID, {}).get('aliases', [])
    if shared:
        direct_routes(new[cat], route, False)
    pair(new[cat], profiles, route, slots)
    if muse_slots is not None:
        if getattr(bifrost, 'MUSE_WORKER', None) != MUSE_ID:
            raise ValueError('Install the host helpers supporting Muse swarm routing first')
        add_muse(new[cat], route, muse_slots)
    if share_workers is None:
        share_workers = shared
    if share_workers:
        scripts = Path.home() / '.local/bin'
        if llama_swap.private_read(scripts / 'serve-gufo') != (HERE.parent / 'gufo/serve-gufo').read_text():
            raise ValueError('Update serve-gufo to support the standalone -1m profile')
        if MUSE_ID in new[cat]['models']:
            if getattr(bifrost, 'MUSE_POOL', None) != MUSE_POOL_ID:
                raise ValueError('Update the Bifrost helper to protect the all-Muse pool first')
            from serve_muse import selected_command
            if llama_swap.private_read(scripts / 'serve-muse') != (HERE.parent / 'muse/serve_muse.py').read_text():
                raise ValueError('Run workloads/libosmos/install.py before sharing Muse')
            selected_command(10001, 4, libosmos=True)
        direct_routes(new[cat], route, True)
    llama_swap.render(route, new[cat], llama_swap.backend_key(cfg / 'api-key'))
    backup = cfg / 'backups' / datetime.now(timezone.utc).strftime('swarm-%Y%m%dT%H%M%S.%fZ')
    backup.mkdir(parents=True, mode=0o700)
    for path, contents in old.items():
        bifrost.private_write(backup / path.name, contents)
    print(f'Previous settings in {backup}', flush=True)
    unit = 'ai-box-llama-swap.service'

    def control(action, *services):
        subprocess.run(['systemctl', '--user', action, *(services or (unit,))], check=True)

    if activate:
        control('stop')
    try:
        for path, settings in new.items():
            bifrost.private_write(path, json.dumps(settings, indent=2) + '\n')
        if llama_swap.check():
            raise ValueError('Invalid llama-swap configuration')
        if activate:
            control('start')
            control('restart', 'ai-box-bifrost.service')
    except BaseException:
        for path, contents in old.items():
            bifrost.private_write(path, contents)
        if activate:
            control('restart', unit, 'ai-box-bifrost.service')
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--activate', action='store_true', help='Restart the router and Bifrost')
    parser.add_argument('--share-workers', action=argparse.BooleanOptionalAction,
                        help='Share 256K workers with direct clients, retaining separate -1m routes')
    parser.add_argument('--slots', type=int,
                        help=f'Qwen4 slots (1–{SLOTS}, keep existing or default to {DEFAULT_SLOTS})')
    parser.add_argument('--muse-slots', type=int, choices=(3, 4),
                        help='Add the Muse Glimmer swarm with 64K llama.cpp or four 256K libosmos workers')
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error('Run as the serving account')
    os.umask(0o077)
    configure(args.activate, args.slots, args.muse_slots, args.share_workers)
