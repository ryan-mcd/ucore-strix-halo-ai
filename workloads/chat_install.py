"""Install private chat launchers and keep the two route files in sync."""
import copy
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess

REQUESTS = ['chat_completion', 'chat_completion_stream']


def merge(route, catalog, model, engine):
    launch = './.local/bin/serve-' + engine
    route, catalog = copy.deepcopy(route), copy.deepcopy(catalog)
    route.setdefault('port', 8080)
    providers = route.setdefault('providers', {})
    chat = providers.setdefault('local-chat', {'models': [], 'requests': REQUESTS.copy()})
    if set(chat['requests']) != set(REQUESTS):
        raise ValueError('Existing local-chat policy differs from the chat operations')
    if model not in chat['models']:
        chat['models'].append(model)
    models = catalog['models']
    previous = models.get(model)
    if previous is not None and previous.get('cmd') != launch + ' ${PORT}':
        raise ValueError(f'Model ID already belongs to another launcher: {model}')
    models[model] = dict(cmd=launch + ' ${PORT}', cmdStop=launch + ' --stop',
                         network='router', checkEndpoint='/health',
                         ttl=previous.get('ttl', 900) if previous else 900)
    return route, catalog


def systemctl(*args):
    subprocess.run(['systemctl', '--user', *args], check=True)


def install(model, engine, source, activate, extra_files=None):
    """Caller verifies the image and weights before updating any routes."""
    import bifrost
    import llama_swap

    config = bifrost.directory().parent
    route_path = config / 'bifrost-backend.json'
    catalog_path = config / 'llama-swap/config.json'
    route = bifrost.backend_route() if route_path.exists() else {}
    if 'port' in route and 'providers' not in route or (
            not route_path.exists() and (config / 'config.json').exists()):
        raise ValueError('Migrate the single backend to an explicit llama-swap catalog first')
    catalog = (json.loads(llama_swap.private_read(catalog_path), object_pairs_hook=bifrost.unique_fields)
               if catalog_path.exists() else {'models': {}})
    route, catalog = merge(route, catalog, model, engine)
    llama_swap.render(route, catalog, llama_swap.backend_key(config / 'api-key'))
    launcher = Path.home() / ('.local/bin/serve-' + engine)
    updates = {
        launcher: source.read_text(),
        **(extra_files or {}),
        route_path: json.dumps(route, indent=2) + '\n',
        catalog_path: json.dumps(catalog, indent=2) + '\n',
    }
    backup = config / 'backups' / datetime.now(timezone.utc).strftime(engine + '-%Y%m%dT%H%M%S.%fZ')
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
