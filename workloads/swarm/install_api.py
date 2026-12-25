#!/usr/bin/python3 -I
"""Install the optional swarm API after configuring the resident pair."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.append('/usr/share/ai-box')
import swarm


def install(activate):
    import bifrost
    import llama_swap

    if (getattr(bifrost, 'SWARM_WORKER', None) != swarm.WORKER_ID or
            getattr(bifrost, 'QWEN_SWARM', None) != swarm.SWARM_MODELS['qwen4']):
        raise ValueError('Update the Bifrost helper to support the explicit Qwen4 swarm route first')
    if not hasattr(bifrost, 'activity_database'):
        raise ValueError('Update the Bifrost helper to provision the private swarm viewer first')
    cfg = bifrost.directory().parent
    path = cfg / 'bifrost-backend.json'
    route = bifrost.backend_route()
    route['swarm'] = True
    catalog = json.loads(llama_swap.private_read(cfg / 'llama-swap/config.json'),
                         object_pairs_hook=bifrost.unique_fields)
    if catalog.get('coResident') != [swarm.NEMO, swarm.WORKER_ID]:
        raise ValueError('Run workloads/swarm/configure.py first')
    if swarm.MUSE_POOL_ID in catalog['models'] and (
            getattr(bifrost, 'ALL_MUSE_SWARM', None) != swarm.ALL_MUSE_MODEL or
            catalog['models'][swarm.MUSE_POOL_ID] != swarm.muse_pool_spec() or
            swarm.muse_limit(catalog) != 4):
        raise ValueError('Update the Bifrost helper and reconfigure the four-slot libosmos pool first')
    if bool(swarm.muse_limit(catalog)) != (swarm.MUSE_ID in route['providers']['local-chat']['models']):
        raise ValueError('Run workloads/swarm/configure.py --muse-slots 4 to align the Muse routes')
    llama_swap.render(route, catalog, llama_swap.backend_key(cfg / 'api-key'))
    dest = Path.home() / '.local/share/ai-box/swarm'
    if dest.parent.is_symlink():
        raise ValueError('Unsafe swarm state directory')
    llama_swap.private_dir(dest)
    dest.chmod(0o700)
    unit = Path.home() / '.config/systemd/user/ai-box-swarm.service'
    files = {dest / name: (HERE / name).read_text() for name in
             ('swarm.py', 'coordinator.py', 'vision.py', 'render_media.py', 'api.py', 'activity.py')}
    files[unit] = (HERE / unit.name).read_text()
    files[path] = json.dumps(route, indent=2) + '\n'
    backup = cfg / 'backups' / datetime.now(timezone.utc).strftime('swarm-api-%Y%m%dT%H%M%S.%fZ')
    backup.mkdir(parents=True, mode=0o700)
    for target in files:
        llama_swap.private_dir(target.parent)
        if target.is_symlink():
            raise ValueError(f'Refusing symlink: {target}')
        if target.exists():
            bifrost.private_write(backup / target.name, llama_swap.private_read(target))
    print(f'Previous settings in {backup}', flush=True)
    try:
        for target, value in files.items():
            bifrost.private_write(target, value)
        bifrost.install(**route)
    except BaseException:
        for target in files:
            saved = backup / target.name
            if saved.exists():
                bifrost.private_write(target, saved.read_text())
            else:
                target.unlink(missing_ok=True)
        raise
    if activate:
        for args in [('daemon-reload',), ('restart', 'ai-box-bifrost.service'),
                     ('enable', unit.name), ('restart', unit.name)]:
            subprocess.run(['systemctl', '--user', *args], check=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--activate', action='store_true', help='Restart Bifrost and enable the swarm')
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error('Run as the serving account')
    os.umask(0o077)
    install(args.activate)
