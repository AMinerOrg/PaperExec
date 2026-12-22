"""Read bounded local inputs without importing or running project code."""
import csv
import io
import json
from pathlib import Path
import re
import zipfile


LIMIT = 32 * 1024 * 1024
PAGE = 12000


def records(data, suffix):
    text = data.decode('utf-8-sig')
    if suffix in ('.csv', '.tsv'):
        reader = csv.DictReader(io.StringIO(text, newline=''), delimiter='\t' if suffix == '.tsv' else ',')
        if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise ValueError('Missing or duplicate column names')
        return suffix[1:], reader
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        if exc.msg != 'Extra data' and suffix not in ('.jsonl', '.ndjson'):
            raise
        return 'jsonl', (json.loads(line) for line in text.splitlines() if line.strip())
    return 'json', value if isinstance(value, list) else [value]


def profile(data, suffix, field):
    kind, rows = records(data, suffix)
    fields = {}
    count = missing = elements = non_lists = 0
    for row in rows:
        count += 1
        if isinstance(row, dict):
            if None in row:
                raise ValueError(f'Unexpected extra columns at record {count}')
            for key, value in row.items():
                if len(fields) >= 128 and key not in fields:
                    raise ValueError('More than 128 distinct fields; inspect a narrower input')
                fields.setdefault(key, set()).add(type(value).__name__)
        if field:
            if not isinstance(row, dict) or field not in row or row[field] is None:
                missing += 1
            elif isinstance(row[field], list):
                elements += len(row[field])
            else:
                non_lists += 1
    if field and (not count or missing == count):
        raise ValueError(f'Field {field!r} not found; inspect the schema first')
    result = dict(format=kind, rows=count, fields={key:sorted(types) for key, types in fields.items()})
    if field:
        result.update(field=field, missing=missing, list_elements=elements if not non_lists else None)
    return result


def excerpt(text, offset):
    part = text[offset:offset+PAGE]
    links = re.findall(r'https://[\w.-]+/[\w./%+-]+(?=[\s\])>"\']|$)', part)
    return dict(text=part, next_offset=offset+PAGE if offset+PAGE < len(text) else None,
                candidate_links=list(dict.fromkeys(links))[:30])


def analyze(path, member=None, field=None, offset=0, page=1):
    if offset < 0 or page < 1 or not path.is_file():
        raise ValueError('Choose an existing file, nonnegative offset and positive page')
    name = path.name
    if path.suffix.lower() == '.zip':
        with zipfile.ZipFile(path) as archive:
            items = [item for item in archive.infolist() if not item.is_dir()]
            if not member:
                return dict(format='zip', count=len(items), entries=[dict(path=item.filename,size=item.file_size)
                            for item in items[offset:offset+100]], next_offset=offset+100 if len(items)>offset+100 else None)
            matches = [item for item in items if item.filename == member]
            if len(matches) != 1 or matches[0].file_size > LIMIT:
                raise ValueError('Choose one unique archive member of at most 32 MiB')
            with archive.open(matches[0]) as stream:
                data = stream.read(LIMIT+1)
            name = member
    else:
        if member or path.stat().st_size > LIMIT:
            raise ValueError('Use --member only for ZIP files; provide a shard of at most 32 MiB')
        data = path.read_bytes()
    if len(data) > LIMIT:
        raise ValueError('Material exceeds inspection limit')
    suffix = Path(name).suffix.lower()
    if data.startswith(b'%PDF-'):
        try:
            from pypdf import PdfReader
        except ImportError as exc:
            raise ValueError('Install pypdf in the plugin Python environment, not the experiment environment') from exc
        try:
            reader = PdfReader(io.BytesIO(data))
            if reader.is_encrypted or page > len(reader.pages):
                raise ValueError('Unavailable PDF page')
            text = reader.pages[page-1].extract_text() or ''
            return dict(format='pdf', page=page, pages=len(reader.pages), needs_ocr=not text.strip(), **excerpt(text, offset))
        except Exception as exc:
            raise ValueError(f'Cannot extract PDF page: {type(exc).__name__}') from exc
    if suffix in ('.csv', '.tsv', '.json', '.jsonl', '.ndjson'):
        return profile(data, suffix, field)
    if field or suffix not in ('.txt', '.rst', '.md', '.py', '.r', '.jl', '.toml', '.yaml', '.yml', '.sh', '.cfg'):
        raise ValueError('Unsupported document format or field option')
    return dict(format='text', **excerpt(data.decode('utf-8-sig'), offset))
