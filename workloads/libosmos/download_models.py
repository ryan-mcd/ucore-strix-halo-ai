#!/usr/bin/python3 -I
"""Fetch the separate, pinned Muse target, DFlash draft and vision projector for libosmos."""
import concurrent.futures
import json
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'gufo'))
import download


if __name__ == '__main__':
    if os.geteuid() == 0:
        sys.exit('Run as the serving account')
    os.umask(0o077)
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        for spec in json.loads((HERE / 'assets.json').read_text()):
            download.fetch(Path('/var/models/llm'), 'muse-glimmer-1.5-30b-osmos', spec, pool)
