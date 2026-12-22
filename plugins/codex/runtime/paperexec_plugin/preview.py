import hashlib
import io
import json
import math
import re

from .materials import MB, safe_path


MAX_BYTES = 320 * 1024
PIXELS = 32_000_000
EDGE = 1920


def sample(path, offset):
    size = path.stat().st_size
    if not 0 <= offset <= size:
        raise ValueError('Choose a byte offset within the input')
    with path.open('rb') as stream:
        stream.seek(offset)
        data = stream.read(4096)
    if b'\x00' in data:
        raise ValueError('Expected UTF-8 text, not binary data')
    end = offset + len(data)
    text = data.decode('utf-8', errors='replace')
    return dict(format='text', size=size, offset=offset, next_offset=end if end < size else None,
                sample_bytes=len(data), sample_newlines=data.count(b'\n'), sample_commas=data.count(b','),
                sample_tabs=data.count(b'\t'), partial_line=end < size and not data.endswith(b'\n'), text=text)


def check_dimensions(width, height):
    if min(width, height) <= 0 or width * height > PIXELS or max(width, height) > 65536:
        raise ValueError('Image dimensions exceed the safe preview limit')


def region(image, box):
    check_dimensions(*image.size)
    left, top, right, bottom = box
    return image.crop((int(left * image.width), int(top * image.height),
                       math.ceil(right * image.width), math.ceil(bottom * image.height)))


def pdf_preview(data, page, index, box, info):
    import pypdfium2 as pdf
    with pdf.PdfDocument(data) as document:
        if page > len(document):
            raise ValueError('Unavailable PDF page')
        sheet = document[page-1]
        info.update(page=page, pages=len(document))
        try:
            text = sheet.get_textpage().get_text_bounded()
            info['caption_candidates'] = [line[:240] for line in text.splitlines()
                if re.match(r'^\s*(?:fig(?:ure)?\.?|table|图|表)\s*\d+',line,re.I)][:10]
        except (ValueError,RuntimeError):
            info['caption_candidates'] = []
        if index is not None:
            images = sheet.get_objects(filter=[pdf.raw.FPDF_PAGEOBJ_IMAGE])
            for number, obj in enumerate(images, 1):
                if number == index:
                    check_dimensions(*obj.get_px_size())
                    info.update(image=index)
                    bitmap = obj.get_bitmap()
                    return region(bitmap.to_pil(), box)
            raise ValueError('Embedded image unavailable; render the page for vector figures')
        width, height = sheet.get_size()
        check_dimensions(width, height)
        left, top, right, bottom = box
        scale = min(8, EDGE / max((right-left)*width, (bottom-top)*height))
        margins = (left*width, (1-bottom)*height, (1-right)*width, top*height)
        bitmap = sheet.render(scale=scale, crop=margins)
        return bitmap.to_pil().copy()


def encode(image):
    from PIL import Image
    image.thumbnail((EDGE, EDGE), Image.Resampling.LANCZOS)
    if image.has_transparency_data:
        foreground = image.convert('RGBA')
        image = Image.new('RGB', foreground.size, 'white')
        image.paste(foreground, mask=foreground.getchannel('A'))
    image = image.convert('RGB')
    image.info.clear()
    for filetype, quality in [('PNG', 0), ('JPEG', 90), ('JPEG', 75), ('JPEG', 60), ('JPEG', 50)]:
        buffer = io.BytesIO()
        image.save(buffer, format=filetype, quality=quality)
        if buffer.tell() <= MAX_BYTES:
            return buffer.getvalue(), filetype.lower(), image.size
        if filetype == 'JPEG':
            image.thumbnail((max(1, image.width*2//3), max(1, image.height*2//3)))
    raise ValueError('Preview still too large; use a smaller crop')


def publish(path, data):
    try:
        with path.open('xb') as stream:
            stream.write(data)
    except FileExistsError:
        if not path.is_file() or path.stat().st_size != len(data) or path.read_bytes() != data:
            raise ValueError('Existing preview differs; refusing to overwrite it') from None


def preview(root, path, args):
    if not path.is_file() or args.page < 1 or (args.image is not None and args.image < 1):
        raise ValueError('Select a file and positive page/image numbers')
    info = dict(source=path.relative_to(root).as_posix())
    suffix = path.suffix.lower()
    if suffix != '.pdf' and (args.page != 1 or args.image is not None):
        raise ValueError('Page and embedded image selection require PDF')
    if suffix in ('.txt', '.csv', '.tsv', '.json', '.jsonl', '.ndjson', '.dat', '.s1p', '.s2p', '.md', '.log'):
        if args.crop:
            raise ValueError('Use --offset for text samples')
        return dict(info, **sample(path, args.offset))
    if args.offset or suffix not in ('.pdf', '.png', '.jpg', '.jpeg', '.webp', '.tif', '.tiff', '.bmp', '.gif'):
        raise ValueError('Select PDF or a supported image without --offset')
    box = args.crop or [0, 0, 1, 1]
    if not (0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1):
        raise ValueError('Crop must be LEFT TOP RIGHT BOTTOM in [0,1] with positive area')
    with path.open('rb') as stream:
        data = stream.read(64*MB + 1)
    if len(data) > 64*MB:
        raise ValueError('Provide a PDF or image of at most 64 MiB')
    info.update(source_sha256=hashlib.sha256(data).hexdigest(), crop=box)
    try:
        from PIL import Image
        if suffix == '.pdf':
            image = pdf_preview(data, args.page, args.image, box, info)
        else:
            with Image.open(io.BytesIO(data), formats=('PNG','JPEG','WEBP','TIFF','BMP','GIF')) as original:
                image = region(original, box)
        encoded, kind, dimensions = encode(image)
    except ImportError as exc:
        raise ValueError('Install Pillow and pypdfium2 in the plugin Python environment') from exc
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f'Cannot render material: {type(exc).__name__}') from exc
    info.update(format=kind, size=len(encoded), dimensions=dimensions, sha256=hashlib.sha256(encoded).hexdigest())
    key = hashlib.sha256(json.dumps(info, sort_keys=True).encode()).hexdigest()
    name = f'materials/previews/{key}.{kind}'
    info.update(path=name)
    target = safe_path(root, name)
    target.parent.mkdir(parents=True, exist_ok=True)
    publish(target, encoded)
    publish(safe_path(root, name+'.json'), json.dumps(info, sort_keys=True, indent=2).encode())
    return info
