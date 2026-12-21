#!/usr/bin/python3 -I
"""Generate a CycloneDX file inventory from the offline image build."""
import json
from pathlib import Path
import sys


# Require review of the notice/source bundle when the link closure changes.
LIBRARIES = {
    'glibc': 'libc.so.6 libdl.so.2 libm.so.6 libpthread.so.0 librt.so.1 ld-linux-x86-64.so.2',
    'gcc-14': 'libgcc_s.so.1 libstdc++.so.6',
    'ROCm': 'libamd_comgr.so.3 libamdhip64.so.7 libhsa-runtime64.so.1 librocm_kpack.so.0 librocprofiler-register.so.0',
    'llvm-project': 'libLLVM.so.24.0git libclang-cpp.so.24.0git',
    'bzip2': 'librocm_sysdeps_bz2.so',
    'libdrm': 'librocm_sysdeps_drm.so.2 librocm_sysdeps_drm_amdgpu.so.1',
    'elfutils': 'librocm_sysdeps_elf.so.1',
    'xz': 'librocm_sysdeps_liblzma.so.5',
    'numactl': 'librocm_sysdeps_numa.so.1',
    'zlib': 'librocm_sysdeps_z.so.1',
    'zstd': 'librocm_sysdeps_zstd.so.1',
}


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
    sources = json.loads((directory / 'sources.json').read_text())
    for name, item in sources.items():
        path = '/usr/share/licenses/ROCm/' if 'LICENSE' in name else '/usr/share/sources/'
        components.append(dict(type='file', name=path + name,
                               hashes=[{'alg': 'SHA-256', 'content': item['sha256']}]))
    expected = {name: group for group, names in LIBRARIES.items() for name in names.split()}
    for group in LIBRARIES.keys() - {'ROCm', 'llvm-project', 'glibc', 'gcc-14'}:
        if not any(name.startswith(group + '-') for name in sources):
            raise ValueError(f'Missing source for {group}')
    for line in (directory / 'SHA256SUMS').read_text().splitlines():
        digest, path = line.split()
        origin = expected.pop(Path(path).name) if path.startswith(('lib/', 'lib64/')) else 'libosmos'
        components.append(dict(type='file', name='/' + path, description=origin, hashes=[{'alg': 'SHA-256', 'content': digest}]))
    if expected:
        raise ValueError(f'Missing runtime libraries {sorted(expected)}')
    return dict(bomFormat='CycloneDX', specVersion='1.5', version=1, components=components)


if __name__ == '__main__':
    print(json.dumps(inventory(Path(sys.argv[1])), indent=2))
