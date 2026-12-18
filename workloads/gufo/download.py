#!/usr/bin/python3
"""Download immutable Gufo model assets and verify every byte before activation."""
import argparse
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import time
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gufo_profiles


def verified(path, spec):
    if path.is_symlink():
        raise ValueError(f'Refusing symlink {path}')
    if not path.exists() or path.stat().st_size != spec['size']:
        return False
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest() == spec['sha256']


def trim_verified_prefix(path, spec):
    if path.is_symlink():
        raise ValueError(f'Refusing symlink {path}')
    if not path.exists() or path.stat().st_size <= spec['size']:
        return
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        remaining = spec['size']
        while remaining:
            block = stream.read(min(8 * 1024**2, remaining))
            digest.update(block)
            remaining -= len(block)
    if digest.hexdigest() != spec['sha256']:
        raise ValueError(f'Oversized partial has an invalid payload: {path}')
    with path.open('r+b') as stream:
        stream.truncate(spec['size'])


def segment(url, path, start, end):
    if path.is_symlink():
        raise ValueError(f'Refusing symlink {path}')
    for attempt in range(10):
        have = path.stat().st_size if path.exists() else 0
        position = start + have
        if position > end:
            return path
        request = urllib.request.Request(url, headers={
            'Range': f'bytes={position}-{end}', 'Accept-Encoding': 'identity'})
        try:
            with urllib.request.urlopen(request, timeout=60) as response, path.open('ab') as output:
                if response.status != 206 or not response.headers.get('Content-Range', '').startswith(
                        f'bytes {position}-'):
                    raise ValueError('Download server did not honor the byte range')
                remaining = end - position + 1
                while remaining:
                    block = response.read(min(1024 * 1024, remaining))
                    if not block:
                        raise OSError('Incomplete range')
                    output.write(block)
                    remaining -= len(block)
            return path
        except (OSError, TimeoutError):
            if attempt == 9:
                raise
            time.sleep(min(2 ** attempt, 30))


def parallel_download(url, part, spec, pool):
    # Reuse the contiguous prefix from curl, with independently resumable ranges.
    # This avoids per-connection throughput limits on large public model shards.
    chunks = part.with_suffix('.ranges')
    if chunks.is_symlink():
        raise ValueError(f'Refusing symlink {chunks}')
    chunks.mkdir(mode=0o700, exist_ok=True)
    metadata = chunks / 'metadata.json'
    if metadata.is_symlink():
        raise ValueError(f'Refusing symlink {metadata}')
    if metadata.exists():
        info = json.loads(metadata.read_text())
        if info['sha256'] != spec['sha256']:
            raise ValueError('Mismatched range metadata')
        prefix = info['prefix']
    else:
        prefix = part.stat().st_size if part.exists() else 0
        metadata.write_text(json.dumps(dict(prefix=prefix, sha256=spec['sha256'])))
    if (part.stat().st_size if part.exists() else 0) != prefix:
        raise ValueError('Partial download prefix changed')
    ranges = [(start, min(start + 512 * 1024**2, spec['size']) - 1)
              for start in range(prefix, spec['size'], 512 * 1024**2)]
    tasks = [pool.submit(segment, url, chunks / str(start), start, end)
             for start, end in ranges]
    for task in concurrent.futures.as_completed(tasks):
        task.result()
    complete = part.with_suffix('.assembling')
    if complete.is_symlink():
        raise ValueError(f'Refusing symlink {complete}')
    with complete.open('wb') as output:
        if part.exists():
            with part.open('rb') as stream:
                shutil.copyfileobj(stream, output, 8 * 1024**2)
        for start, end in ranges:
            with (chunks / str(start)).open('rb') as stream:
                shutil.copyfileobj(stream, output, 8 * 1024**2)
    if not verified(complete, spec):
        raise ValueError(f'Assembled model failed checksum {part.name}')
    complete.replace(part)
    shutil.rmtree(chunks)


def fetch(root, model, spec, pool):
    target = gufo_profiles.asset_path(root, model, spec)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if verified(target, spec):
        print(f'Verified existing {model}/{spec["path"]}', flush=True)
        return
    part = target.with_suffix(target.suffix + '.partial')
    if part.is_symlink():
        raise ValueError(f'Refusing symlink {part}')
    trim_verified_prefix(part, spec)
    url = f'https://huggingface.co/{spec["repo"]}/resolve/{spec["revision"]}/{spec["path"]}'
    # A resumable partial remains private and is never used as model input.
    if spec['size'] > 2 * 1024**3:
        parallel_download(url, part, spec, pool)
    else:
        segment(url, part, 0, spec['size'] - 1)
    if not verified(part, spec):
        raise ValueError(f'SHA-256 or size mismatch for {model}/{spec["path"]}')
    part.chmod(0o600)
    part.replace(target)
    print(f'Verified {model}/{spec["path"]} ({spec["size"]} bytes)', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, default=Path('/var/models/llm'))
    parser.add_argument('--model', action='append', help='Profile ID (repeatable, default all)')
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error('Run as the serving account')
    os.umask(0o077)
    profiles = gufo_profiles.load(Path(__file__).resolve().parent, args.model)
    root = args.directory.resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    jobs = [(model, spec) for model, cfg in profiles['models'].items() for spec in cfg['files']]
    start = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=24) as transfers, \
            concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        tasks = [pool.submit(fetch, root, model, spec, transfers) for model, spec in jobs]
        for task in concurrent.futures.as_completed(tasks):
            task.result()
    print(f'All {len(jobs)} assets verified in {time.monotonic() - start:.0f}s', flush=True)


if __name__ == '__main__':
    main()
