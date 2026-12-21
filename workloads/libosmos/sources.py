"""Fetch locked redistribution inputs, then check and install them offline."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

CACHE = Path('sources')
LOCK = Path('sources.json')
UBUNTU = 'https://archive.ubuntu.com/ubuntu/'
SNAPSHOT = 'https://snapshot.ubuntu.com/ubuntu/20261218T000000Z/'


def verify(path, expected):
    with path.open('rb') as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    if digest.hexdigest() != expected:
        raise ValueError(f'Wrong SHA-256 for {path}')


def fetch(entries):
    CACHE.mkdir(exist_ok=True)
    for name, item in entries.items():
        path = CACHE / name
        if not path.exists():
            url = item['url']
            with tempfile.NamedTemporaryFile(dir=CACHE, delete=False) as temp:
                dest = Path(temp.name)
            try:
                curl = ['curl', '--proto', '=https', '--proto-redir', '=https', '-fsSL',
                        '--retry', '3', '--output', str(dest)]
                try:
                    subprocess.run([*curl, url], check=True)
                except subprocess.CalledProcessError:
                    if not url.startswith(UBUNTU):
                        raise
                    subprocess.run([*curl, url.replace(UBUNTU, SNAPSHOT)], check=True)
                verify(dest, item['sha256'])
                dest.replace(path)
            finally:
                dest.unlink(missing_ok=True)
        else:
            verify(path, item['sha256'])


def notices(archive, directory):
    # Read regular files only. Never unpack third-party paths or follow links.
    directory.mkdir()
    headers = set()
    with tarfile.open(archive) as tar:
        for member in tar:
            if not member.isfile():
                continue
            path = Path(member.name)
            if len(path.parts) == 2 and path.name.startswith(('COPYING', 'LICENSE')):
                (directory / path.name).write_bytes(tar.extractfile(member).read())
            if archive.name.startswith('libdrm-') and path.suffix in ('.c', '.h'):
                data = tar.extractfile(member).read()
                for block in re.findall(rb'/\*.*?\*/', data, re.S):
                    if b'copyright' in block.lower():
                        headers.add(block)
    if headers:
        (directory / 'COPYRIGHTS').write_bytes(b'\n\n'.join(sorted(headers)))
    if not any(directory.iterdir()):
        raise ValueError(f'No license found in {archive}')


def install(entries, share):
    licenses = share / 'licenses'
    sdk = licenses / 'ROCm'
    manifest = json.loads((sdk / 'therock_manifest.json').read_text())
    if (manifest['rocm_package_version'] != '10.1.0'
            or f"TheRock-{manifest['the_rock_commit']}.tar.gz" not in entries):
        raise ValueError('Unexpected SDK build')
    pins = {module['pin_sha'] for module in manifest['submodules']}
    for line in (licenses / 'ubuntu-packages').read_text().splitlines():
        _, _, package, version = line.split()
        if f'{package}_{version}.dsc' not in entries:
            raise ValueError(f'Missing source for {package} {version}')
    sources = share / 'sources'
    sources.mkdir()
    shutil.copyfile(LOCK, licenses / LOCK.name)
    for name, item in entries.items():
        path = CACHE / name
        verify(path, item['sha256'])
        if 'LICENSE' in name:
            if not pins.intersection(item['url'].split('/')):
                raise ValueError(f'Unexpected SDK revision for {name}')
            shutil.copyfile(path, sdk / name)
        else:
            shutil.copyfile(path, sources / name)
            if not name.startswith(('gcc-14_', 'glibc_', 'TheRock-')):
                notices(path, sdk / name.split('.tar.')[0])


if __name__ == '__main__':
    entries = json.loads(LOCK.read_text())
    if sys.argv[1:] == ['fetch']:
        fetch(entries)
    elif sys.argv[1:] == ['install']:
        install(entries, Path('/rootfs/usr/share'))
    else:
        sys.exit('Usage: sources.py fetch|install')
