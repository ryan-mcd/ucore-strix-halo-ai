#!/usr/bin/python3 -I
"""Stage verified x86-64 binary wheels privately for the isolated media renderer."""
import hashlib
import io
import os
from pathlib import Path
import sys
import tempfile
import urllib.request
import zipfile

# Exact wheels for the appliance. No package resolver, build hooks or host changes.
WHEELS = (
    ('https://files.pythonhosted.org/packages/20/28/d021e6719da9ebceb75703cf14f7a497aca52e6540061cee6c3194108fd5/'
     'pypdfium2-5.16.0-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl',
     '0e3db86fab2a61f32fee081bad893fd7935bf2ff48f1dadd4d38d53d27058e75'),
    ('https://files.pythonhosted.org/packages/85/11/e46fa0bcc0fc117f1eacc206b3d51f04d583fab328b4b740672d0438d83f/'
     'pillow-13.0.0-cp315-cp315-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl',
     '8f36aa77f74b14a2103622b196402c71330e4e7cf4122ee45c854e9a01e0eecf'),
)


def install():
    if os.geteuid() == 0 or sys.version_info[:2] != (3, 15) or os.uname().machine != 'x86_64':
        sys.exit('Run as the serving account on the x86-64 Python 3.15 appliance')
    os.umask(0o077)
    dest = Path.home() / '.local/share/ai-box/media-5.16.0-13.0.0'
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_symlink():
        raise ValueError('Refusing media directory symlink')
    if dest.is_dir():
        return
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        for url, digest in WHEELS:
            with urllib.request.urlopen(url, timeout=90) as response:
                data = response.read(32 * 1024**2)
            if hashlib.sha256(data).hexdigest() != digest:
                raise ValueError('Unexpected media wheel digest')
            with zipfile.ZipFile(io.BytesIO(data)) as wheel:
                wheel.extractall(tmp)
        Path(tmp).rename(dest)
    print('Verified PDFium and Pillow wheels installed')


if __name__ == '__main__':
    install()
