"""Bound inline Chat Completions images without fetching URLs or decoding pixels."""
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import struct
import zlib

# Pi and Oh My Pi's Chat Completions encoding for tool output images.
TOOL_IMAGES = 'Attached image(s) from tool result:'
OMITTED = re.compile(r'\[image/[^,\]\s]+, \d+ bytes returned by the tool, not shown\]')
MAX_IMAGES = 16
MAX_PER_WORKER = 8
MAX_PIXELS = 4096 * 2160
# Reserve context for each assignable image before the planner chooses a subset.
IMAGE_BUDGET = 16384


def dimensions(raw, mime):
    if mime == 'image/png':
        if (len(raw) >= 45 and raw.startswith(b'\x89PNG\r\n\x1a\n\0\0\0\rIHDR')
                and zlib.crc32(raw[12:29]) == int.from_bytes(raw[29:33], 'big')
                and raw.endswith(b'\0\0\0\0IEND\xaeB\x60\x82')):
            return struct.unpack_from('>II', raw, 16)
    elif mime == 'image/jpeg' and raw.startswith(b'\xff\xd8') and raw.endswith(b'\xff\xd9'):
        pos = 2
        while pos + 4 <= len(raw) and raw[pos] == 255:
            if raw[pos + 1] == 255:
                pos += 1
                continue
            marker = raw[pos + 1]
            size = int.from_bytes(raw[pos + 2:pos + 4], 'big')
            if size < 2 or pos + 2 + size > len(raw) or marker in (0xda, 0xd9):
                break
            if marker in (0xc0, 0xc1, 0xc2) and size >= 11:
                height, width = struct.unpack_from('>HH', raw, pos + 5)
                return width, height
            pos += 2 + size
    raise ValueError('Expected an inline PNG or JPEG image')


def inline(part):
    image = part.get('image_url')
    if (not isinstance(image, dict) or not isinstance(image.get('url'), str)
            or image.get('detail', 'auto') not in ('auto', 'low', 'high')):
        raise ValueError('Invalid image_url')
    url = image['url']
    header, _, payload = url.partition(',')
    if header not in ('data:image/png;base64', 'data:image/jpeg;base64'):
        raise ValueError('Only inline PNG and JPEG data URLs are supported')
    try:
        raw = base64.b64decode(payload, validate=True)
    except ValueError:
        raise ValueError('Invalid image encoding') from None
    width, height = dimensions(raw, header[5:-7])
    if min(width, height) < 1 or max(width, height) > 8192 or width * height > MAX_PIXELS:
        raise ValueError('Image exceeds dimension or pixel limits')
    return dict(type='image_url', image_url=dict(url=url))


MEDIA = Path.home() / '.local/share/ai-box/media-5.16.0-13.0.0'


def render(raw, kind, available):
    """Run native parsers in a fresh namespace with no host home, devices or network."""
    if not MEDIA.is_dir() or MEDIA.is_symlink():
        raise ValueError('PDF/WebP support requires workloads/swarm/install_media.py')
    command = ['/usr/bin/bwrap', '--unshare-all', '--unshare-user', '--disable-userns', '--die-with-parent',
               '--new-session', '--clearenv', '--ro-bind', '/usr', '/usr',
               '--symlink', 'usr/lib64', '/lib64', '--symlink', 'usr/lib', '/lib',
               '--dev', '/dev', '--proc', '/proc', '--tmpfs', '/tmp',
               '--ro-bind', str(MEDIA), '/media',
               '--ro-bind', str(Path(__file__).with_name('render_media.py')), '/render.py',
               '--chdir', '/tmp', '/usr/bin/python3', '-IB', '/render.py', kind, str(available)]
    try:
        with os.fdopen(os.memfd_create('ai-box-pages'), 'w+b') as output:
            result = subprocess.run(command, input=raw, stdout=output, stderr=subprocess.DEVNULL,
                                    timeout=18)
            if result.returncode == 3:
                raise ValueError('PDF exceeds the remaining page limit')
            if result.returncode:
                raise ValueError('Unable to render PDF or static WebP within limits')
            output.seek(0)
            urls = json.loads(output.read(8 * 1024**2))
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, RecursionError):
        raise ValueError('Media renderer unavailable or timed out') from None
    if not isinstance(urls, list) or not 1 <= len(urls) <= available:
        raise ValueError('Invalid media output')
    return [inline(dict(image_url=dict(url=url))) for url in urls]


def convert(part, available):
    pdf = part['type'] == 'file'
    obj = part.get('file' if pdf else 'image_url')
    field = 'file_data' if pdf else 'url'
    if not isinstance(obj, dict) or not isinstance(obj.get(field), str):
        raise ValueError('Expected inline media')
    if not pdf and not obj[field].startswith('data:image/webp;'):
        return [inline(part)]
    header, _, payload = obj[field].partition(',')
    if header != ('data:application/pdf;base64' if pdf else 'data:image/webp;base64'):
        raise ValueError('Expected an inline PDF or static WebP data URL')
    try:
        raw = base64.b64decode(payload, validate=True)
    except ValueError:
        raise ValueError('Invalid media encoding') from None
    if pdf:
        if not raw.startswith(b'%PDF-') or 'file_id' in obj:
            raise ValueError('Invalid inline PDF')
    elif raw[:4] != b'RIFF' or raw[8:12] != b'WEBP':
        raise ValueError('Invalid inline WebP')
    images = render(raw, 'pdf' if pdf else 'webp', available)
    if not pdf:
        return images
    parts = []
    for page, image in enumerate(images, 1):
        parts.extend([dict(type='text', text=f'[PDF page {page} of {len(images)}]'), image])
    return parts


def normalize(parts, role, remaining):
    content = []
    count = size = 0
    for part in parts:
        if not isinstance(part, dict):
            raise ValueError('Invalid message part')
        if part.get('type') == 'text' and isinstance(part.get('text'), str):
            content.append(dict(type='text', text=part['text']))
        elif (part.get('type') == 'image_url' and role in ('user', 'tool') or
              part.get('type') == 'file' and role == 'user'):
            if count >= remaining:
                raise ValueError('Too many images in the conversation')
            for item in convert(part, remaining - count):
                if item['type'] == 'image_url':
                    count += 1
                    size += len(item['image_url']['url'])
                    if size > 8 * 1024**2:
                        raise ValueError('Rendered images exceed the 8 MiB gateway limit')
                content.append(item)
        else:
            raise ValueError('Unsupported content type or image role')
    return (content if count else '\n'.join(p['text'] for p in content)), remaining - count


def label(messages):
    """Label an internal copy only. Tool receipts stay bound to original content."""
    images = []
    for message in messages:
        if isinstance(message['content'], list):
            parts = []
            for part in message['content']:
                if part['type'] == 'image_url':
                    images.append(part)
                    parts.append(dict(type='text', text=f'[Image {len(images)}]'))
                parts.append(part)
            message['content'] = parts
    return images


def text(content):
    if isinstance(content, str):
        return content
    return '\n'.join(p['text'] for p in content if p['type'] == 'text')


def mark_sections(content, chunks, first):
    """Insert headings at chunk offsets without moving images or splitting UTF-8."""
    starts = {}
    offset = 0
    for number, chunk in enumerate(chunks, first):
        starts[offset] = f'\n[Section {number}]\n'
        offset += len(chunk)
    if isinstance(content, str):
        return ''.join(heading + chunk for heading, chunk in zip(starts.values(), chunks))
    parts = []
    offset = 0
    for part in content:
        if part['type'] == 'image_url':
            parts.append(part)
            continue
        value = part['text']
        end = offset + len(value)
        # text() inserts a newline between adjacent text parts.
        for pos, heading in reversed(starts.items()):
            if offset <= pos <= end:
                value = value[:pos - offset] + heading + value[pos - offset:]
        parts.append(dict(type='text', text=value))
        offset = end + 1
    return parts


def select(images, ids):
    if (not isinstance(ids, list) or len(ids) > MAX_PER_WORKER
            or any(type(i) is not int or not 1 <= i <= len(images) for i in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError('Invalid worker image references')
    parts = []
    for i in ids:
        parts.extend([dict(type='text', text=f'[Image {i}]'), images[i - 1]])
    return parts


def tool_attachment(messages, index):
    parts = messages[index]['content']
    return (index > 0 and messages[index - 1]['role'] == 'tool' and isinstance(parts, list)
            and parts[0] == dict(type='text', text=TOOL_IMAGES) and len(parts) > 1
            and all(p['type'] == 'image_url' for p in parts[1:]))


def tool_results(results):
    # Keep each tool result paired with its ID. The OpenAI gateway flattens
    # image parts on tool messages, so use the client convention on egress.
    images = []
    for result in results:
        content = result['content']
        if OMITTED.search(text(content)):
            raise ValueError('Tool image omitted by gateway. Send a text tool result followed by a user image.')
        if isinstance(content, list):
            images.extend(p for p in content if p['type'] == 'image_url')
            result = dict(result, content=text(content) or '(see attached image)')
        yield result
    if images:
        yield dict(role='user', content=[dict(type='text', text=TOOL_IMAGES), *images])
