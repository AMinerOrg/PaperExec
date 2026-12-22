"""Recompute the Psychology cell in Table 2 of MMLU-Pro from released predictions."""

import argparse
import hashlib
import io
import json
from pathlib import Path
from zipfile import ZipFile


MEMBER = 'model_outputs_Meta-Llama-3-70B-Instruct_5shots.json'
ARCHIVE_SHA256 = '9356d537b38b993e11c505683905a7f32adb3666b101560b54a0aa9aeff91ac8'


def score(archive):
    data = archive.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if digest != ARCHIVE_SHA256:
        raise ValueError('Archive differs from the release linked in the README; check the model and download.')
    with ZipFile(io.BytesIO(data)) as bundle:
        rows = [row for row in json.loads(bundle.read(MEMBER)) if row['category'] == 'psychology']
    if not rows or len({row['question_id'] for row in rows}) != len(rows):
        raise ValueError('Empty Psychology split or duplicate question IDs')
    labels = set('ABCDEFGHIJ')
    if any(row['pred'] not in labels or row['answer'] not in labels for row in rows):
        raise ValueError('Missing or invalid answer label; do not silently drop it from the denominator')
    correct = sum(row['pred'] == row['answer'] for row in rows)
    return {'model': 'Llama-3-70B-Instruct', 'category': 'psychology', 'shots': 5,
            'correct': correct, 'total': len(rows), 'accuracy_percent': 100 * correct / len(rows),
            'source_file': archive.name, 'source_sha256': digest}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path, help='Official prediction ZIP (no extraction needed)')
    args = parser.parse_args()
    try:
        result = score(args.archive)
    except (OSError, ValueError) as error:
        parser.exit(1, f'{parser.prog}: {error}\n')
    output = Path('outputs/metrics.json')
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print(f"Psychology: {result['correct']}/{result['total']} = {result['accuracy_percent']:.1f}% ({output})")


if __name__ == '__main__':
    main()
