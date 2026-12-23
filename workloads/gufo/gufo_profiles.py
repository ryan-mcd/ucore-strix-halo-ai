"""Load trusted engine settings and declarative, pinned Gufo LLM profiles."""
import json
from pathlib import Path
import re

NEMO = 'nemochonk-nano-95b-a7b-preview'
DRAFT_FLAGS = {'dflash2': '--dflash-model', 'dspark': '--dspark-model', 'mtp': '--mtp-model'}


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'Duplicate field: {key}')
        result[key] = value
    return result


def read(path):
    return json.loads(path.read_text(), object_pairs_hook=unique_fields)


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value)


def model_id(name):
    if not matches(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', name):
        raise ValueError(f'Invalid Gufo model ID: {name}')
    return name


def validate(name, profile):
    model_id(name)
    if name in ('qwen4-35b-a3b-worker', 'qwen4-35b-a3b-256k', 'qwen4-35b-a3b-1m'):
        raise ValueError('This ID is reserved for the Qwen4 swarm launcher')
    required = {'model', 'files', 'context', 'sessions'}
    optional = {'speculative', 'drafter', 'projector', 'ttl', 'memory_gib', 'cache_ram_bytes'}
    if (not isinstance(profile, dict) or required - profile.keys()
            or profile.keys() - required - optional):
        raise ValueError(f'Invalid Gufo profile fields for {name}')
    for key, minimum in [('context', 1024), ('sessions', 1), ('ttl', 0),
                         ('memory_gib', 1), ('cache_ram_bytes', 0)]:
        if key in profile and (type(profile[key]) is not int or profile[key] < minimum):
            raise ValueError(f'Invalid {key} for {name}')
    mode = profile.get('speculative', 'off')
    if (not isinstance(mode, str) or mode not in ('off', *DRAFT_FLAGS)
            or (mode == 'off' and 'drafter' in profile)
            or (mode in ('dspark', 'dflash2') and 'drafter' not in profile)):
        raise ValueError(f'Invalid speculative mode or drafter for {name}')
    paths = set()
    if not isinstance(profile['files'], list):
        raise ValueError(f'Invalid files for {name}')
    component = r'[A-Za-z0-9_][A-Za-z0-9_.-]*'
    for asset in profile['files']:
        if (not isinstance(asset, dict)
                or asset.keys() != {'path', 'repo', 'revision', 'size', 'sha256'}
                or not matches(fr'{component}/{component}', asset['repo'])
                or not matches(fr'(?:{component}/)*{component}\.gguf', asset['path'])
                or asset['path'] in paths
                or not matches('[a-f0-9]{40}', asset['revision'])
                or not matches('[a-f0-9]{64}', asset['sha256'])
                or type(asset['size']) is not int or asset['size'] <= 0):
            raise ValueError(f'Invalid or duplicate pinned asset for {name}')
        paths.add(asset['path'])
    for role in ('model', 'drafter', 'projector'):
        if role in profile and (not isinstance(profile[role], str) or profile[role] not in paths):
            raise ValueError(f'Unpinned {role} for {name}')
    return profile


def select(models, selected=None):
    names = list(models) if selected is None else selected
    if not names:
        raise ValueError('No Gufo models selected')
    for name in names:
        if name not in models:
            raise ValueError(f'Unknown Gufo model: {name}')
    return {name: validate(name, models[name]) for name in names}


def load(source, selected=None):
    engine = read(source / 'engine.json')
    if (not isinstance(engine, dict) or engine.keys() != {'runtime', 'version'}
            or not matches(r'ghcr\.io/gufo-org/toolboxes/gufo-runtime@sha256:[0-9a-f]{64}',
                           engine['runtime'])):
        raise ValueError('Expected the pinned Gufo runtime')
    files = {path.stem: path for path in sorted((source / 'profiles').glob('*.json'))}
    models = {name: read(path) for name, path in files.items()
              if selected is None or name in selected}
    return dict(engine, models=select(models, selected))


def asset_path(root, model, spec):
    # Inputs are validated relative GGUF paths. Also reject existing symlink parents.
    path = root / model
    for part in Path(spec['path']).parts:
        if path.is_symlink():
            raise ValueError(f'Refusing symlink {path}')
        path = path / part
    return path
