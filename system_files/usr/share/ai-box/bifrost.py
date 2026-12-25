"""Image-owned Bifrost configuration and unprivileged launch. Python stdlib only."""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import time

BINARY = '/usr/libexec/ai-box-bifrost'
PORT = 8081
SPEECH_PORT = 9070
SPEECH_MODEL = 'cohere-transcribe-2-nano'
SWARM_PORT = 9071
ASSISTANT_PORT = 9072
ASSISTANT_MODEL = 'nemotron-bolt-e4b'
SWARM_MODEL = 'nemochonk-swarm'
QWEN_SWARM = 'nemochonk-qwen4-swarm'
SWARM_WORKER = 'qwen4-35b-a3b-worker'
MUSE_WORKER = 'muse-glimmer-1.5-30b-worker'
MUSE_POOL = 'muse-glimmer-1.5-30b-pool'
ALL_MUSE_SWARM = 'muse-glimmer-swarm'
MUSE_SWARM = 'nemochonk-muse-swarm'
SWARM_TARGETS = {'local-chat': 'nemochonk-nano-95b-a7b-preview',
                 'local-agent': 'qwen4-35b-a3b'}
ENV_FILES = {
    'AI_BOX_BACKEND_KEY': '../api-key',
    'AI_BOX_BIFROST_KEY': 'client-key',
    'AI_BOX_BIFROST_ADMIN_PASSWORD': 'admin-password',
    'AI_BOX_BIFROST_ENCRYPTION_KEY': 'encryption-key',
}
DEFAULT_REQUESTS = ('chat_completion', 'chat_completion_stream',
                    'text_completion', 'text_completion_stream')
REQUESTS = set(DEFAULT_REQUESTS) | {'responses', 'responses_stream', 'embedding',
                                    'speech', 'speech_stream', 'transcription',
                                    'transcription_stream', 'image_generation', 'image_edit'}
# Literal public IDs only. In particular, exclude wildcard and regex: grants.
MODEL_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}')
REMOTE_NETWORKS = tuple(map(ipaddress.IPv4Network, (
    '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '100.64.0.0/10')))


def directory():
    return Path.home() / '.config/ai-box/bifrost'


def unique_fields(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError('Duplicate JSON field in routing configuration')
    return values


def backend_route():
    root = directory().parent
    path = root / 'bifrost-backend.json'
    if path.is_symlink():
        raise ValueError('Bifrost route must not be a symlink')
    try:
        config = path.read_text()
    except FileNotFoundError:
        # An existing serving account can keep its previously configured route.
        return {'port': json.loads((root / 'config.json').read_text())['port']}
    route = json.loads(config, object_pairs_hook=unique_fields)
    if (not isinstance(route, dict) or route.keys() - {'port', 'providers', 'speech', 'remotes', 'swarm', 'assistant'} or
            type(route.get('assistant', False)) is not bool or
            type(route.get('swarm', False)) is not bool or
            type(route.get('speech', False)) is not bool or
            ('port' not in route and ('providers' in route or not any(
                route.get(k) for k in ('speech', 'assistant', 'remotes')))) or
            ('remotes' in route and (not isinstance(route['remotes'], dict) or not route['remotes'])) or
            ('port' in route and type(route['port']) is not int) or
            ('providers' in route and not isinstance(route['providers'], dict))):
        raise ValueError('Expected a local port, remote providers, speech or assistant')
    return route


def backend_port():
    return backend_route()['port']


def remote_env(name):
    return 'AI_BOX_REMOTE_' + name.upper().replace('-', '_') + '_KEY'


def remote_key(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as error:
        raise ValueError(f'Expected a private remote credential: {path.name}') from error
    with os.fdopen(fd) as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077):
            raise ValueError(f'Expected a private remote credential: {path.name}')
        value = stream.read(258).removesuffix('\n')
    if not re.fullmatch(r'[!-~]{32,256}', value):
        raise ValueError(f'Invalid remote credential: {path.name}')
    return value


def provider_config(port, providers, credential='env.AI_BOX_BACKEND_KEY', *, remote=False):
    legacy = providers is None
    if legacy:
        providers = {'local': {'models': ['*'], 'requests': DEFAULT_REQUESTS}}
    elif not isinstance(providers, dict) or not providers:
        raise ValueError('Define at least one local provider')
    routes, grants = {}, []
    for name, policy in providers.items():
        fields = {'models', 'requests'}
        pattern = r'local(?:-[a-z0-9]+)*'
        host = '127.0.0.1'
        if remote:
            fields.update(('address', 'port'))
            pattern = r'(?!local(?:-|$))[a-z][a-z0-9]*(?:-[a-z0-9]+)+'
        if (not isinstance(name, str) or not re.fullmatch(pattern, name) or len(name) > 64
                or not isinstance(policy, dict) or policy.keys() != fields):
            raise ValueError('Invalid provider name or policy fields')
        if remote:
            port = policy['port']
            if type(port) is not int or not 1024 <= port <= 65535 or not isinstance(policy['address'], str):
                raise ValueError('Expected a private IPv4 address and port 1024–65535')
            host = ipaddress.IPv4Address(policy['address'])
            if not any(host in network for network in REMOTE_NETWORKS):
                raise ValueError('Remote inference requires a LAN or Tailscale IPv4 address')
            credential = 'env.' + remote_env(name)
        models, requests = policy['models'], policy['requests']
        if not legacy:
            if (not isinstance(models, list) or not models or
                    not all(isinstance(m, str) and MODEL_ID.fullmatch(m) for m in models)
                    or len(set(models)) != len(models)):
                raise ValueError(f'{name} requires distinct, explicit model IDs')
            if (not isinstance(requests, list) or not requests or
                    not all(isinstance(r, str) and r in REQUESTS for r in requests)
                    or len(set(requests)) != len(requests)):
                raise ValueError(f'{name} requires valid, distinct inference operations')
        key_id = 'ai-box-backend' if name == 'local' else f'ai-box-backend-{name}'
        routes[name] = {
            'keys': [{'id': key_id, 'name': 'local-llama' if name == 'local' else name,
                      'value': credential, 'models': models, 'weight': 1}],
            'network_config': {'base_url': f'http://{host}:{port}',
                               'default_request_timeout_in_seconds': 600},
            'custom_provider_config': {
                'base_provider_type': 'openai',
                'allowed_requests': dict.fromkeys(['list_models', *requests], True),
            },
        }
        grants.append({'provider': name, 'allowed_models': models,
                       'key_ids': [key_id], 'weight': 1})
    return routes, grants


def configuration(port=None, providers=None, speech=False, remotes=None, swarm=False, assistant=False,
                  *, activity_path=None):
    if type(assistant) is not bool:
        raise ValueError('assistant must be a boolean')
    if type(swarm) is not bool:
        raise ValueError('swarm must be a boolean')
    if type(speech) is not bool:
        raise ValueError('speech must be a boolean')
    if (speech or remotes or assistant) and port is None and providers is None:
        routes, grants = {}, []
    elif type(port) is not int or not 1024 <= port <= 65535 or port == PORT:
        raise ValueError('Bifrost requires a valid loopback backend port other than 8081')
    else:
        routes, grants = provider_config(port, providers)
    # Never expose the shared native-context pool as a direct client model,
    # even while the adapter is disabled during installation.
    for grant in grants:
        models = grant['allowed_models']
        if MUSE_POOL in models:
            if grant['provider'] != 'local-chat' or MUSE_WORKER not in models:
                raise ValueError('The all-Muse pool requires the local Muse worker')
            grant['allowed_models'] = [m for m in models if m != MUSE_POOL]
    # The fixed-batch CLI also uses local-chat without the optional adapter.
    # Network deadlines apply to every model sharing a provider.
    paired = 'local-agent' in routes and SWARM_WORKER in routes['local-agent']['keys'][0]['models']
    muse = 'local-chat' in routes and MUSE_WORKER in routes['local-chat']['keys'][0]['models']
    for name in ('local-agent', 'local-chat'):
        if name in routes and (paired or (name == 'local-chat' and muse)):
            routes[name]['network_config'].update(
                default_request_timeout_in_seconds=7200, stream_idle_timeout_in_seconds=3600)
    if remotes is not None:
        if not isinstance(remotes, dict) or not remotes:
            raise ValueError('Expected at least one remote provider')
        remote_routes, remote_grants = provider_config(None, remotes, remote=True)
        routes.update(remote_routes)
        grants.extend(remote_grants)
    clients = []
    if swarm:
        if port == SWARM_PORT or 'local-swarm' in routes:
            raise ValueError('Swarm reserves provider local-swarm and loopback port 9071')
        # The orchestrator can call only its coordinator and configured workers.
        internal = []
        swarm_models = [SWARM_MODEL, QWEN_SWARM]
        for name, model in SWARM_TARGETS.items():
            policy = (providers or {}).get(name, {})
            # Existing appliances may still have the original paired Qwen4 ID.
            # With separate profiles, reserve the smaller model for delegation.
            if name == 'local-agent' and SWARM_WORKER in policy.get('models', []):
                model = SWARM_WORKER
            if (model not in policy.get('models', []) or
                    'chat_completion' not in policy.get('requests', []) or
                    (name == 'local-chat' and 'chat_completion_stream' not in policy['requests'])):
                raise ValueError(f'Missing swarm chat route for {name}/{model}')
            grant = next(g for g in grants if g['provider'] == name)
            targets = [model]
            if name == 'local-chat' and MUSE_WORKER in policy['models']:
                targets.append(MUSE_WORKER)
                swarm_models.append(MUSE_SWARM)
                if MUSE_POOL in policy['models']:
                    targets.append(MUSE_POOL)
                    swarm_models.append(ALL_MUSE_SWARM)
            internal.append(dict(grant, allowed_models=targets))
            if model == SWARM_WORKER or MUSE_WORKER in targets:
                grant['allowed_models'] = [m for m in grant['allowed_models']
                                           if m not in (SWARM_WORKER, MUSE_WORKER)]
                if not grant['allowed_models']:
                    raise ValueError('Expected a separate direct model alongside the swarm worker')
        clients.append({
            'id': 'ai-box-swarm-client', 'name': 'swarm-internal',
            'value': 'env.AI_BOX_SWARM_CLIENT_KEY', 'is_active': True,
            'disable_content_logging': True, 'provider_configs': internal,
        })
        api, access = provider_config(SWARM_PORT, {
            'local-swarm': {'models': swarm_models,
                            'requests': ['chat_completion', 'chat_completion_stream']}},
            credential='env.AI_BOX_SWARM_KEY')
        if paired or MUSE_SWARM in swarm_models:
            # Allow a minute beyond the adapter's three-hour deadline.
            api['local-swarm']['network_config'].update(
                default_request_timeout_in_seconds=10860, stream_idle_timeout_in_seconds=3600)
        routes.update(api)
        grants.extend(access)
    if speech:
        if port == SPEECH_PORT or 'local-stt' in routes:
            raise ValueError('Speech reserves provider local-stt and loopback port 9070')
        # Independent of the swap catalog and its credential. Do not grant TTS or chat.
        stt, access = provider_config(SPEECH_PORT, {
            'local-stt': {'models': [SPEECH_MODEL],
                          'requests': ['transcription', 'transcription_stream']}},
            credential='env.AI_BOX_SPEECH_KEY')
        routes.update(stt)
        grants.extend(access)
        # Voice clients may discover and use just the resident transcription model.
        clients.append({
            'id': 'ai-box-speech-client', 'name': 'speech-clients',
            'value': 'env.AI_BOX_SPEECH_CLIENT_KEY', 'is_active': True,
            'disable_content_logging': True, 'provider_configs': access,
        })
    # An empty provider list can mean unrestricted access. On a Bolt-only
    # appliance omit the general key entirely.
    if grants:
        clients.insert(0, {
            'id': 'ai-box-client', 'name': 'private-clients',
            'value': 'env.AI_BOX_BIFROST_KEY', 'is_active': True,
            'disable_content_logging': True, 'provider_configs': grants,
        })
    if assistant:
        if port == ASSISTANT_PORT or 'local-assistant' in routes:
            raise ValueError('Assistant reserves provider local-assistant and loopback port 9072')
        api, access = provider_config(ASSISTANT_PORT, {
            'local-assistant': {'models': [ASSISTANT_MODEL],
                                'requests': ['chat_completion', 'chat_completion_stream']}},
            credential='env.AI_BOX_ASSISTANT_KEY')
        routes.update(api)
        clients.append({
            'id': 'ai-box-assistant-client', 'name': 'assistant-clients',
            'value': 'env.AI_BOX_ASSISTANT_CLIENT_KEY', 'is_active': True,
            'disable_content_logging': True, 'provider_configs': access,
        })
    return {
        '$schema': 'https://www.getbifrost.ai/schema',
        'source_of_truth': 'config.json',
        'encryption_key': 'env.AI_BOX_BIFROST_ENCRYPTION_KEY',
        'client': {
            'enforce_auth_on_inference': True,
            'allow_direct_keys': False,
            'enable_logging': activity_path is not None,
            'log_retention_days': 30,
            'disable_content_logging': True,
            'retain_content_in_object_storage': False,
            'dump_errors_in_console_logs': False,
            'allow_per_request_raw_override': False,
            'allow_per_request_content_storage_override': False,
            'allowed_origins': [],
            'max_request_body_size_mb': 8,
        },
        'providers': routes,
        'config_store': {'enabled': True, 'type': 'sqlite', 'config': {'path': './config.db'}},
        'logs_store': ({'enabled': True, 'type': 'sqlite', 'config': {'path': str(activity_path)}}
                       if activity_path is not None else {'enabled': False}),
        'framework': {'pricing': {
            'pricing_url': 'file:///usr/share/ai-box/bifrost/empty-catalog.json',
            'model_parameters_url': 'file:///usr/share/ai-box/bifrost/empty-catalog.json',
            'mcp_library_sync_interval': 0,
            'live_models_sync_interval': 0,
        }},
        'governance': {
            'auth_config': {'is_enabled': True, 'admin_username': 'operator',
                            'admin_password': 'env.AI_BOX_BIFROST_ADMIN_PASSWORD',
                            'disable_auth_on_inference': False},
            'virtual_keys': clients,
        },
    }


def private_write(path, value):
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError('Bifrost private paths must not be symlinks')
    descriptor, name = tempfile.mkstemp(prefix='.bifrost-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w') as stream:
            stream.write(value)
        Path(name).replace(path)
    finally:
        Path(name).unlink(missing_ok=True)


def activity_database():
    """Keep usage history separate from configuration and model caches."""
    root = Path.home() / '.local/share/ai-box'
    directory = root / 'bifrost'
    if root.is_symlink() or directory.is_symlink():
        raise ValueError('Unsafe Bifrost activity directory')
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('Unsafe Bifrost activity directory')
    for suffix in ('', '-shm', '-wal', '-journal'):
        try:
            info = (directory / ('activity.db' + suffix)).lstat()
        except FileNotFoundError:
            continue
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
                info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise ValueError('Unsafe Bifrost activity file')
    return directory / 'activity.db'


def install(port=None, providers=None, speech=False, remotes=None, swarm=False, assistant=False):
    config = configuration(port, providers, speech, remotes, swarm, assistant,
                           activity_path=activity_database())
    root = directory()
    if root.is_symlink() or root.parent.is_symlink():
        raise ValueError('Bifrost private directories must not be symlinks')
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    root.chmod(0o700)
    credentials = [('client-key', 'sk-bf-', 48), ('admin-password', '', 48),
                   ('encryption-key', '', 32)]
    if speech:
        credentials.append(('speech-key', '', 48))
        credentials.append(('speech-client-key', 'sk-bf-', 48))
    if swarm:
        credentials.append(('swarm-key', '', 48))
        credentials.append(('swarm-client-key', 'sk-bf-', 48))
        credentials.append(('swarm-view-key', '', 48))
    if assistant:
        credentials.append(('assistant-key', '', 48))
        credentials.append(('assistant-client-key', 'sk-bf-', 48))
    for filename, prefix, length in credentials:
        path = root / filename
        if path.is_symlink():
            raise ValueError('Bifrost credentials must not be symlinks')
        if not path.exists():
            # The Bifrost encryption key is exactly 32 ASCII bytes.
            value = prefix + (secrets.token_hex(16) if length == 32 else secrets.token_urlsafe(length))
            private_write(path, value + '\n')
        path.chmod(0o600)
        value = path.read_text().strip()
        if not re.fullmatch(r'[A-Za-z0-9_-]{32,256}', value) or (length == 32 and len(value) != 32):
            raise ValueError(f'Invalid Bifrost credential file: {filename}')
    private_write(root / 'config.json', json.dumps(config, indent=2) + '\n')


def serve():
    if sys.platform != 'linux' or os.geteuid() == 0:
        raise ValueError('Run Bifrost as the unprivileged serving account on Linux')
    # The host service owns the independently enforced ingress guard. Never
    # open a wildcard listener if that service failed or is absent. Wait for
    # boot-time host firewall startup before failing this user service.
    deadline = time.monotonic() + 120
    while subprocess.run(['systemctl', '--system', 'is-active', '--quiet',
                         'ai-box-api-firewall.service'], check=False).returncode:
        if time.monotonic() >= deadline:
            raise ValueError('Host API firewall is not active; Bifrost listener refused')
        time.sleep(1)
    root = directory()
    route = backend_route()
    install(**route)
    # Do not inherit unrelated cloud API keys or proxy settings into Bifrost.
    env = {'PATH': '/usr/bin:/usr/sbin', 'HOME': str(Path.home()),
           'GOMEMLIMIT': '450MiB', 'GOTOOLCHAIN': 'local'}
    files = dict(ENV_FILES)
    if 'port' not in route:
        del files['AI_BOX_BACKEND_KEY']
    if route.get('speech'):
        files['AI_BOX_SPEECH_KEY'] = 'speech-key'
        files['AI_BOX_SPEECH_CLIENT_KEY'] = 'speech-client-key'
    if route.get('swarm'):
        files['AI_BOX_SWARM_KEY'] = 'swarm-key'
        files['AI_BOX_SWARM_CLIENT_KEY'] = 'swarm-client-key'
    if route.get('assistant'):
        files['AI_BOX_ASSISTANT_KEY'] = 'assistant-key'
        files['AI_BOX_ASSISTANT_CLIENT_KEY'] = 'assistant-client-key'
    for name, relative in files.items():
        path = root / relative
        if path.is_symlink() or not path.is_file():
            raise ValueError('Bifrost credential is absent or a symlink')
        env[name] = path.read_text().strip()
    for name in route.get('remotes', {}):
        env[remote_env(name)] = remote_key(root / f'remote-{name}-key')
    credentials = [env[name] for name in files]
    credentials.extend(env[remote_env(name)] for name in route.get('remotes', {}))
    if not all(credentials) or len(set(credentials)) != len(credentials):
        raise ValueError('Bifrost credentials must be nonempty and distinct')
    os.umask(0o077)
    os.chdir(root)
    os.execve(BINARY, [BINARY, '-app-dir', str(root), '-host', '0.0.0.0',
                       '-port', str(PORT), '-log-level', 'warn'], env)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['serve'])
    parser.parse_args()
    serve()


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyError) as error:
        print(f'ai-box-bifrost: {error}', file=sys.stderr)
        sys.exit(1)
