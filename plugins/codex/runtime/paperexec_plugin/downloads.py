import hashlib
import json
import os
import shutil
import uuid


MIB = 1024 ** 2


def automatic():
    return os.getenv('PAPEREXEC_DOWNLOAD_REVIEW') == '1'


def dynamic():
    return automatic() and os.getenv('PAPEREXEC_DYNAMIC_DOWNLOAD') == '1' and not os.getenv('PAPEREXEC_MAX_MB')


def allowance(root):
    if not dynamic():
        return 500
    return max(1, min(4096, shutil.disk_usage(root).free // (10 * MIB)))


def used_bytes(items, exclude=None):
    return sum(item.get('size', 0) for item in items if item is not exclude and item.get('sha256')
               and item.get('source') != 'local' and not (automatic() and item.get('reviewed_download')))


def request(item, task, amount):
    if not 0 < amount <= 102400 * MIB:
        raise ValueError('Provide local material or a separate shard of at most 100 GiB')
    item.update(status='pending', review={'bytes': amount, 'task': task, 'nonce': uuid.uuid4().hex})
    item.pop('error', None)


def preview(item, task):
    review = item.get('review')
    if (item.get('status') != 'pending' or not isinstance(review, dict) or review.get('task') != task
            or type(review.get('bytes')) is not int or not 0 < review['bytes'] <= 102400 * MIB
            or not isinstance(review.get('nonce'), str)):
        return None
    fields = {key: item.get(key) for key in ('kind', 'source', 'path', 'version', 'expected_sha256', 'review', 'location')}
    if item.get('selection'):
        fields['selection'] = item['selection']
    digest = hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()
    return {'digest': digest, 'bytes': review['bytes']}
