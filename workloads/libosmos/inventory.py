#!/usr/bin/python3 -I
"""Generate a CycloneDX file inventory from the offline image build."""
import json
from pathlib import Path
import sys


def inventory(directory):
    components = []
    for name in ('LICENSE', 'libevt', 'stb', 'ROCm/NOTICES.txt', 'NOTICE'):
        if not (directory / name).read_bytes().strip():
            raise ValueError(f'Empty notice {name}')
    for name, version in [('libosmos', '0.34.3'), ('libevt', '32988ad4a8545b8f8b70874173ea80d137cb7252'),
                          ('stb_image', 'bundled with libosmos 0.34.3')]:
        components.append(dict(type='library', name=name, version=version,
                               licenses=[{'license': {'id': 'MIT'}}]))
    components.append(dict(type='framework', name='ROCm SDK', version='10.1.0'))
    for line in (directory / 'ubuntu-packages').read_text().splitlines():
        name, version, source, revision = line.split()
        if not (directory / name).read_bytes().strip():
            raise ValueError(f'Missing package notice {name}')
        components.append(dict(type='library', name=name, version=version,
                               description=f'Ubuntu 24.04 source package {source} {revision}'))
    for line in (directory / 'SHA256SUMS').read_text().splitlines():
        digest, path = line.split()
        components.append(dict(type='file', name='/' + path, hashes=[{'alg': 'SHA-256', 'content': digest}]))
    return dict(bomFormat='CycloneDX', specVersion='1.5', version=1, components=components)


if __name__ == '__main__':
    print(json.dumps(inventory(Path(sys.argv[1])), indent=2))
