#!/usr/bin/python3 -I
"""Stage the Unsloth release or attempt one offline vLLM generation as the serving user."""
import argparse
import concurrent.futures
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'gufo'))
import download
import gufo_profiles

IMAGE = 'docker.io/kyuz0/vllm-therock-gfx1151@sha256:52632356c12c5386a1511fc4b02f17974c9b030c62abf0571583d3edb6adc8c7'
MODEL = 'nemochonk-nano-95b-a7b-preview'
STORE = Path('/var/models/llm')


def profile():
    path = HERE.parent / 'gufo/profiles' / (MODEL + '.json')
    shared = gufo_profiles.validate(MODEL, gufo_profiles.read(path))
    # The offline probe needs only the target shards, without MTP or vision.
    files = [f for f in shared['files'] if f['path'] not in (shared.get('drafter'), shared.get('projector'))]
    spec = dict(model=shared['model'], context=shared['context'], sessions=1, files=files)
    if (len(files) != 2 or spec['model'] != files[0]['path']
            or len({(f['repo'], f['revision']) for f in files}) != 1
            or any(not f['path'].endswith(f'-{i:05d}-of-00002.gguf')
                   for i, f in enumerate(files, 1))):
        raise ValueError('Expected both NemoChonk shards from the same revision')
    return spec


def stage(spec):
    with concurrent.futures.ThreadPoolExecutor(max_workers=24) as pool:
        for asset in spec['files']:
            download.fetch(STORE, MODEL, asset, pool)


def probe_command(spec):
    for asset in spec['files']:
        path = gufo_profiles.asset_path(STORE, MODEL, asset)
        if not download.verified(path, asset):
            raise ValueError(f'Missing or corrupt shard {path}')
    return [
        '/usr/bin/podman', 'run', '--rm', '--pull=never', '--network=none',
        '--runtime=crun', '--userns=keep-id:uid=1000,gid=1000', '--group-add=keep-groups',
        '--device=/dev/kfd', '--device=/dev/dri/renderD128',
        '--security-opt=label=type:strix_rocm.process', '--security-opt=no-new-privileges',
        '--cap-drop=all', '--read-only', '--tmpfs=/tmp:rw,nosuid,nodev,size=4g',
        '--shm-size=2g', '--ulimit=memlock=-1:-1', '--pids-limit=1024',
        '--memory=116g', '--memory-swap=116g', '--http-proxy=false', '--no-healthcheck',
        '--env=HOME=/tmp', '--env=HF_HUB_OFFLINE=1', '--env=VLLM_NO_USAGE_STATS=1',
        '--env=DO_NOT_TRACK=1', '--volume', f'{STORE / MODEL}:/models:ro,Z',
        '--entrypoint=/opt/venv/bin/python', IMAGE, '-I', '-u', '-c',
        (HERE / 'generate.py').read_text(), '/models/' + spec['model'],
        str(spec['context']), str(spec['sessions'])]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('stage', 'probe'))
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error('Run as the serving account')
    os.umask(0o077)
    spec = profile()
    if args.action == 'stage':
        stage(spec)
    else:
        # Preserve the engine's exit status without echoing the inline Python command.
        os.execv('/usr/bin/podman', probe_command(spec))


if __name__ == '__main__':
    main()
