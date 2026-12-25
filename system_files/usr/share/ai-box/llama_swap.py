"""Prepare the rootless llama-swap Quadlet and manage its operator launchers."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile

import bifrost
import swap_engines

SHARE = Path(__file__).resolve().parents[1]
QUADLET = SHARE / 'containers/systemd/users/ai-box-llama-swap.container'
if not QUADLET.exists():
    QUADLET = SHARE / 'containers/users/ai-box-llama-swap.container'
MOUNT = Path('/etc/ai-box-swap')
FIRST_PORT = 10001
MODEL_DIR = Path('/var/models')


def check_storage():
    try:
        info = MODEL_DIR.lstat()
    except FileNotFoundError:
        raise ValueError(f'Missing {MODEL_DIR}. Ask the administrator to run '
                         'ai-box-provision --model-storage') from None
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700 or not os.access(MODEL_DIR, os.R_OK | os.X_OK)):
        raise ValueError(f'Expected {MODEL_DIR} to be a private serving-account directory (0700)')


def private_dir(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o022):
        raise ValueError(f'Expected an owned directory without shared write access: {path}')


def private_read(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd) as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077):
            raise ValueError(f'Expected a private serving-account file (0600): {path}')
        return stream.read()


def initialize():
    check_storage()
    root = bifrost.directory().parent
    private_dir(root)
    private_dir(root / 'llama-swap')
    ensure_key(root / 'api-key')
    ensure_key(root / 'llama-swap/operator-key')


def ensure_key(key):
    try:
        fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return backend_key(key)
    else:
        with os.fdopen(fd, 'w') as stream:
            stream.write(secrets.token_urlsafe(48) + '\n')
        return backend_key(key)


def backend_key(path):
    key = private_read(path).strip()
    if not re.fullmatch(r'[!-~]{32,256}', key):
        raise ValueError('Use a private backend key of 32–256 printable ASCII characters without spaces')
    return key


def render(route, catalog, key):
    # Aliases are public names for existing launchers, never additional ports.
    bifrost.configuration(**route)
    if not route.get('providers'):
        raise ValueError('llama-swap requires explicit Bifrost providers')
    advertised = {m for provider in route['providers'].values() for m in provider['models']}
    if (not isinstance(catalog, dict) or catalog.keys() - {'models', 'coResident', 'alternateWorker'}
            or ('alternateWorker' in catalog and 'coResident' not in catalog)
            or not isinstance(catalog.get('models'), dict)):
        raise ValueError('Invalid llama-swap catalog')
    ids = set(catalog['models'])
    aliases = set()
    for spec in catalog['models'].values():
        names = spec.get('aliases', []) if isinstance(spec, dict) else []
        if (not isinstance(names, list) or any(not isinstance(n, str) for n in names)
                or len(names) != len(set(names)) or (ids | aliases).intersection(names)):
            raise ValueError('Expected globally unique llama-swap aliases')
        aliases.update(names)
    if ids | aliases != advertised:
        raise ValueError('llama-swap models must exactly match the Bifrost model lists')
    if FIRST_PORT + len(ids) > 65536 or route['port'] in range(FIRST_PORT, FIRST_PORT + len(ids)):
        raise ValueError('Invalid or conflicting llama-swap engine port range')
    models = {}
    launchers = {}
    # Match v283's sorted assignment of ${PORT} and leave commands on the host.
    for port, name in enumerate(sorted(ids), FIRST_PORT):
        spec = catalog['models'][name]
        if (not isinstance(spec, dict) or spec.keys() - {'cmd', 'cmdStop', 'checkEndpoint',
                                                        'useModelName', 'ttl', 'network', 'concurrencyLimit', 'aliases'}
                or spec.get('network', 'host') not in ('router', 'host')
                or not isinstance(spec.get('cmd'), str) or '${PORT}' not in spec['cmd']
                or any(not isinstance(v, str) or not v.strip()
                       for k, v in spec.items() if k not in ('ttl', 'concurrencyLimit', 'aliases'))
                or type(spec.get('concurrencyLimit', 10)) is not int
                or spec.get('concurrencyLimit', 10) < 1
                or not re.fullmatch(r'/[A-Za-z0-9_./-]*', spec.get('checkEndpoint', '/health'))
                or type(spec.get('ttl', 0)) is not int or spec.get('ttl', 0) < 0):
            raise ValueError(f'Invalid launch settings for {name}')
        launchers[str(port)] = swap_engines.commands(spec, name, port)
        if spec.get('network') == 'router':
            launchers[str(port)]['network'] = 'router'
        settings = {k: v for k, v in spec.items() if k not in ('cmd', 'cmdStop', 'network')}
        models[name] = dict(settings, cmd=f'/usr/bin/cat {MOUNT}/${{PORT}}',
                            proxy='http://127.0.0.1:${PORT}')
    auth = {'keys': [{'name': 'bifrost', 'key': 'sha256:' + hashlib.sha256(key.encode()).hexdigest(),
                      'grants': ['inference', *({'model': m} for m in sorted(ids))]}]}
    config = {
        'auth': [{'use': 'authFile', 'settings': {'path': str(MOUNT / 'auth.yaml')}}],
        'startPort': FIRST_PORT, 'healthCheckTimeout': 480, 'unloadTimeout': 45,
        'maxRequestBodyMB': 8, 'captureBuffer': 0, 'metricsMaxInMemory': 1000, 'logToStdout': 'none',
        'performance': {'disabled': False, 'every': '5s'},
        'logLevel': 'warn', 'helpagent': {'disable': True}, 'models': models,
    }
    if aliases:
        config['includeAliasesInList'] = True
    if 'coResident' in catalog:
        pair = catalog['coResident']
        if (not isinstance(pair, list) or len(pair) != 2 or pair[0] == pair[1]
                or any(not isinstance(m, str) or m not in ids or
                       catalog['models'][m].get('network') != 'router' for m in pair)):
            raise ValueError('coResident requires two distinct private router models')
        groups = {'pair': dict(members=pair, swap=False, exclusive=True)}
        others = sorted(ids.difference(pair))
        if others:
            groups['solo'] = dict(members=others, swap=True, exclusive=True)
        config['routing'] = {'router': {'use': 'group', 'settings': {'groups': groups}}}
        # Enforce the same boundary on the host, independent of the router.
        first, second = [str(FIRST_PORT + sorted(ids).index(m)) for m in pair]
        launchers[first]['partner'] = second
        launchers[second]['partner'] = first
        if 'alternateWorker' in catalog:
            worker = catalog['alternateWorker']
            if (not isinstance(worker, str) or worker not in others
                    or catalog['models'][worker].get('network') != 'router'):
                raise ValueError('Expected a distinct private alternate worker')
            # Matrix vars keep model IDs out of the expression syntax. Models
            # outside these two sets are exclusive, including direct profiles.
            matrix = {'vars': dict(lead=pair[0], primary=pair[1], alternate=worker),
                      'sets': {'workers': 'lead & (primary | alternate)'}}
            config['routing']['router'] = dict(use='matrix', settings=dict(matrix=matrix))
            third = str(FIRST_PORT + sorted(ids).index(worker))
            launchers[first]['alternate'] = third
            launchers[third]['partner'] = first
    return config, auth, launchers


def inputs():
    check_storage()
    root = bifrost.directory().parent
    private_dir(root)
    private_dir(root / 'llama-swap')
    route = bifrost.backend_route()
    catalog = json.loads(private_read(root / 'llama-swap/config.json'),
                         object_pairs_hook=bifrost.unique_fields)
    key = backend_key(root / 'api-key')
    config, auth, launchers = render(route, catalog, key)
    # Existing installations also acquire the separate UI credential on upgrade.
    operator = ensure_key(root / 'llama-swap/operator-key')
    if secrets.compare_digest(operator, key):
        raise ValueError('The router operator and inference keys must differ')
    auth['keys'].append({'name': 'operator', 'grants': ['operator'],
                         'key': 'sha256:' + hashlib.sha256(operator.encode()).hexdigest()})
    return route['port'], config, auth, launchers


def image():
    # Use the same pin for both the generated unit and container validation.
    pin, = [line.removeprefix('Image=') for line in QUADLET.read_text().splitlines()
            if line.startswith('Image=')]
    if not re.fullmatch(r'ghcr\.io/mostlygeek/llama-swap@sha256:[a-f0-9]{64}', pin):
        raise ValueError('Expected a digest-pinned llama-swap Quadlet')
    return pin


def write_router(directory, config, auth):
    bifrost.private_write(directory / 'auth.yaml', json.dumps(auth) + '\n')
    bifrost.private_write(directory / 'config.yaml', json.dumps(config) + '\n')


def check():
    _, config, auth, _ = inputs()
    # Separate mount ensures a check never relabels or changes live grants.
    with tempfile.TemporaryDirectory() as temporary:
        write_router(Path(temporary), config, auth)
        return subprocess.run([
            '/usr/bin/podman', 'run', '--rm', '--pull=missing', '--network=none',
            '--userns=keep-id', '--read-only', '--cap-drop=all', '--http-proxy=false',
            '--security-opt=no-new-privileges', '--no-healthcheck', '--entrypoint=/app/llama-swap',
            '-v', f'{temporary}:{MOUNT}:ro,Z', image(), '-config', str(MOUNT / 'config.yaml'),
            '-validate'], check=False).returncode


def runtime():
    return Path(os.environ['XDG_RUNTIME_DIR']) / 'ai-box-llama-swap'


def prepare():
    port, config, auth, launchers = inputs()
    root = runtime()
    private_dir(root)
    router = root / 'router'
    # systemd removes RuntimeDirectory on stop. Never overwrite a live mount.
    router.mkdir(mode=0o700)
    write_router(router, config, auth)
    for slot in launchers:
        os.mkfifo(router / slot, mode=0o600)
    # Only router/ is mounted in the container.
    bifrost.private_write(root / 'launchers.json', json.dumps(launchers) + '\n')
    # pasta -T binds inside the namespace. Leave shared engine ports free.
    ranges = []
    for slot, launcher in launchers.items():
        if launcher.get('network') == 'router':
            continue
        number = int(slot)
        if ranges and ranges[-1][1] + 1 == number:
            ranges[-1][1] = number
        else:
            ranges.append([number, number])
    ports = ',-T,'.join(str(a) if a == b else f'{a}-{b}' for a, b in ranges) or 'none'
    bifrost.private_write(root / 'listen.env',
                          f'AI_BOX_SWAP_PORT={port}\nAI_BOX_SWAP_ENGINES={ports}\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['init', 'check', 'prepare', 'engines'])
    args = parser.parse_args()
    if sys.platform != 'linux' or os.geteuid() == 0:
        parser.error('Run as the unprivileged serving account on Linux')
    os.umask(0o077)
    try:
        if args.command == 'init':
            initialize()
            print(f'Backend key ready. Model storage verified at {MODEL_DIR}')
            return 0
        if args.command == 'check':
            return check()
        if args.command == 'prepare':
            prepare()
        else:
            launchers = json.loads(private_read(runtime() / 'launchers.json'))
            swap_engines.supervise(runtime() / 'router', launchers, MODEL_DIR)
        return 0
    except (ValueError, OSError, KeyError) as error:
        print(f'ai-box-llama-swap: {error}', file=sys.stderr)
        return 1
