#!/usr/bin/python3 -I
"""Package the pinned Strata HIP server locally using rootless Podman."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import urllib.request

REVISION = '1503ce9f3b2b175c7b1feb74c1f2dd5cf58656e2'
TAG = f'localhost/ai-box-strata:{REVISION[:12]}-gfx1151'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, help='Existing pinned GitHub source tarball')
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error('Run as the serving account')
    os.umask(0o077)
    recipe = Path(__file__).with_name('Containerfile')
    base = recipe.read_text().splitlines()[0].removeprefix('ARG BASE=')
    subprocess.run(['podman', 'pull', '--policy=missing', base], check=True)
    with tempfile.TemporaryDirectory() as context:
        archive = Path(context) / 'source.tar.gz'
        if args.archive:
            shutil.copyfile(args.archive, archive)
        else:
            url = f'https://codeload.github.com/Niko1221/Strata/tar.gz/{REVISION}'
            with urllib.request.urlopen(url, timeout=120) as response, archive.open('wb') as file:
                shutil.copyfileobj(response, file)
        subprocess.run(['podman', 'build', '--network=none', '--pull=never',
                        '--file', str(recipe), '--tag', TAG, context], check=True)


if __name__ == '__main__':
    main()
