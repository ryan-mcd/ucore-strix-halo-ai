"""One isolated conversion. Read only stdin and return bounded page images."""
import base64
import io
import json
import math
import resource
import sys


def encode(image, budget):
    from PIL import Image
    if image.mode != 'RGB':
        alpha = image.convert('RGBA')
        image = Image.new('RGB', image.size, 'white')
        image.paste(alpha, mask=alpha.getchannel('A'))
    # Keep line art lossless when possible. Bound photographs per page.
    buf = io.BytesIO()
    image.save(buf, 'PNG')
    if buf.tell() <= budget:
        return 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode()
    for quality in (92, 80, 66):
        buf = io.BytesIO()
        image.save(buf, 'JPEG', quality=quality)
        if buf.tell() <= budget:
            return 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode()
    raise ValueError


def convert(data, kind, available):
    from PIL import Image
    if kind == 'webp':
        with Image.open(io.BytesIO(data), formats=['WEBP']) as image:
            if (image.n_frames != 1 or max(image.size) > 8192 or
                    image.width * image.height > 4096 * 2160):
                raise ValueError
            return [encode(image, 4 * 1024**2)]

    import pypdfium2 as pdfium
    with pdfium.PdfDocument(data) as doc:
        count = len(doc)
        if not 1 <= count <= available:
            raise OverflowError
        pages = []
        for index in range(count):
            page = doc[index]
            width, height = page.get_size()
            if not all(math.isfinite(v) and 1 <= v <= 14400 for v in (width, height)):
                raise ValueError
            # Fit a page within the coordinator's maximum vision dimensions.
            bitmap = page.render(scale=min(4, 1540 / max(width, height)))
            pages.append(encode(bitmap.to_pil(), 5 * 1024**2 // count))
            bitmap.close()
            page.close()
        return pages


if __name__ == '__main__':
    sys.path.insert(0, '/media')
    for kind, limit in [(resource.RLIMIT_CPU, 12), (resource.RLIMIT_AS, 384 * 1024**2),
                        (resource.RLIMIT_FSIZE, 8 * 1024**2), (resource.RLIMIT_CORE, 0)]:
        resource.setrlimit(kind, (limit, limit))
    try:
        print(json.dumps(convert(sys.stdin.buffer.read(), sys.argv[1], int(sys.argv[2]))))
    except OverflowError:
        sys.exit(3)
    except Exception:
        sys.exit(2)
