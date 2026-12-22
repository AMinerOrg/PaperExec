import csv
import hashlib
import json
from pathlib import Path
import sys


def count_rows(filename, expected):
    path = Path(filename)
    if path.resolve() != path or not path.is_file() or path.stat().st_size > 512 * 1024**2:
        raise ValueError('Use a regular split file up to 512 MiB or a reviewed external count')
    suffix = path.suffix.lower()
    with path.open('r', encoding='utf-8-sig', newline='') as stream:
        if suffix in ('.csv', '.tsv'):
            rows = csv.reader(stream, delimiter=',' if suffix == '.csv' else '\t', strict=True)
            header = next(rows, [])
            count = 0
            for row in rows:
                if row:
                    if len(row) != len(header):
                        raise ValueError('Inconsistent tabular split')
                    count += 1
        elif suffix in ('.json', '.jsonl', '.ndjson'):
            first = next((line for line in stream if line.strip()), '')
            stream.seek(0)
            if first.lstrip().startswith('[') and suffix == '.json':
                if path.stat().st_size > 32 * 1024**2:
                    raise ValueError('Use JSONL for large arrays')
                count = len(json.load(stream))
            else:
                count = 0
                for line in stream:
                    if line.strip():
                        if not isinstance(json.loads(line), dict):
                            raise ValueError('Expected one JSON object per line')
                        count += 1
        else:
            raise ValueError('Use JSONL, JSON array, CSV or TSV with header')
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024**2), b''):
            digest.update(chunk)
    if count < 1 or digest.hexdigest() != expected:
        raise ValueError('Empty or changed split; check the registered material')
    return count


if __name__ == '__main__':
    print(count_rows(sys.argv[1], sys.argv[2]))
