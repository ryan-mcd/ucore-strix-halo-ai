#!/usr/bin/python3 -I
"""Send local documents to a configured Bifrost swarm without uploading to a file store."""
import argparse
import base64
import json
import os
from pathlib import Path
import sys
import urllib.error
import urllib.request

LIMIT = 8 * 1024**2
MIMES = {'.webp': 'image/webp', '.png': 'image/png', '.jpg': 'image/jpeg',
         '.jpeg': 'image/jpeg', '.pdf': 'application/pdf'}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def attachment(path):
    mime = MIMES.get(path.suffix.lower())
    if not mime or not path.is_file() or path.stat().st_size > LIMIT * 3 // 4:
        raise ValueError('Expected a local PDF, WebP, PNG or JPEG within the gateway limit')
    with path.open('rb') as stream:
        url = f'data:{mime};base64,' + base64.b64encode(stream.read(LIMIT)).decode()
    if mime == 'application/pdf':
        return dict(type='file', file=dict(filename='document.pdf', file_data=url))
    return dict(type='image_url', image_url=dict(url=url))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workers', choices=('muse', 'qwen4'))
    parser.add_argument('question')
    parser.add_argument('files', nargs='+', type=Path)
    args = parser.parse_args()
    endpoint = os.environ.get('BIFROST_URL', 'http://127.0.0.1:8081/v1').rstrip('/')
    key = os.environ.get('AI_BOX_BIFROST_KEY')
    if not key:
        parser.error('Set AI_BOX_BIFROST_KEY to the general client key')
    suffix = '-' + args.workers if args.workers else ''
    content = [dict(type='text', text=args.question)]
    size = 0
    for path in args.files:
        part = attachment(path)
        size += len(json.dumps(part))
        if size > LIMIT:
            parser.error('Attachments exceed 8 MiB after encoding')
        content.append(part)
    data = json.dumps(dict(model=f'local-swarm/nemochonk{suffix}-swarm',
                           messages=[dict(role='user', content=content)])).encode()
    if len(data) > LIMIT:
        parser.error('Request exceeds 8 MiB after encoding')
    req = urllib.request.Request(endpoint + '/chat/completions', data=data,
                                 headers={'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'})
    with urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect()).open(req, timeout=10860) as r:
        print(json.load(r)['choices'][0]['message']['content'])


if __name__ == '__main__':
    try:
        main()
    except urllib.error.HTTPError as error:
        sys.exit(f'Bifrost returned HTTP {error.code}')
    except (OSError, ValueError) as error:
        sys.exit(str(error))
