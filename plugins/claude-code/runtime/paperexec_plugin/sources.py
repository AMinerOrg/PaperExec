"""Explicit, credential-free lookups and bounded transfers from public HTTPS sources."""
from contextlib import contextmanager
import base64
import hashlib
import html
import http.client
import ipaddress
import json
import os
import re
import shutil
import socket
import ssl
import time
from urllib.parse import quote, urlencode, urljoin, urlsplit
import xml.etree.ElementTree as ET


ARXIV = r'(?:\d{4}\.\d{4,5}|[a-zA-Z][a-zA-Z.\-]+/\d{7})(?:v[1-9]\d*)?'
GITHUB = r'https://github\.com/([\w-]+/[\w.\-]+)'
SHA = r'[0-9a-fA-F]{40}'


def public_url(url, query=False):
    parsed = urlsplit(url)
    if (not url.startswith('https://') or not parsed.hostname or parsed.netloc != parsed.hostname
            or not re.fullmatch(r'[a-z0-9.-]+', parsed.hostname) or '.' not in parsed.hostname
            or parsed.hostname.endswith(('.local', '.localhost', '.internal', '.'))
            or parsed.fragment or (parsed.query and not query) or '\\' in url
            or not url.isascii() or re.search(r'[\x00-\x20\x7f]', url)):
        raise ValueError('Use a public HTTPS URL without credentials, ports, fragments or signed parameters')
    return parsed


def file_url(url):
    drive = re.fullmatch(r'https://drive\.google\.com/file/d/([\w-]+)/view(?:\?usp=(?:sharing|drive_link))?', url, re.ASCII)
    if drive:
        return f'https://drive.google.com/file/d/{drive[1]}/view'
    public_url(url)
    github = re.fullmatch(GITHUB + r'/blob/([^/]+/.+)', url, re.ASCII)
    if github:
        return f'https://raw.githubusercontent.com/{github[1]}/{github[2]}'
    return re.sub(r'^(https://(?:huggingface\.co|hf-mirror\.com)/(?:datasets/|spaces/)?[^/]+/[^/]+)/blob/', r'\1/resolve/', url)


def diagnosis(error):
    message = str(error).lower()
    if isinstance(error, TimeoutError) or isinstance(error.__cause__, TimeoutError):
        return 'timeout'
    for code, terms in (
        ('timeout', ('timeout', 'time limit', 'timed out')),
        ('requires_auth', ('http 401', 'http 403', 'login required')),
        ('not_found', ('http 404', 'http 410')),
        ('rate_limited', ('http 429',)),
        ('requires_confirmation', ('confirmation required', 'unknown size')),
        ('html_instead_of_file', ('html instead', 'landing page')),
        ('unsupported_redirect', ('redirect',)),
        ('policy_rejected', ('public https', 'public network', 'public address')),
        ('connection_failed', ('network and tls', 'connection_failed')),
        ('checksum_mismatch', ('checksum mismatch', 'sha-256 mismatch')),
    ):
        if code in message or any(term in message for term in terms):
            return code
    return 'sample_failed'


def redirect_url(origin, current, location):
    target = urljoin(current, location)
    host = urlsplit(target).hostname
    permitted = (origin in ('huggingface.co', 'hf-mirror.com') and host in
                 (origin, 'huggingface.co', 'cdn-lfs.huggingface.co', 'cdn-lfs.hf.co', 'cas-bridge.xethub.hf.co'))
    if origin == 'drive.google.com':
        if host == 'accounts.google.com':
            raise ValueError('Login required')
        permitted = host == 'drive.usercontent.google.com'
    if urlsplit(target).query and not permitted:
        raise ValueError('Unsupported redirect with query parameters')
    public_url(target, query=permitted)
    return target


class PublicConnection(http.client.HTTPSConnection):
    def connect(self):
        addresses = socket.getaddrinfo(self.host, 443, type=socket.SOCK_STREAM)
        if not addresses:
            raise ValueError('No public address found')
        for record in addresses:
            address = ipaddress.ip_address(record[4][0])
            if not address.is_global or address.is_multicast or address.is_reserved:
                raise ValueError('Only public network destinations are allowed')
        for index, record in enumerate(addresses[:3]):
            try:
                stream = socket.create_connection((record[4][0], 443), timeout=self.timeout)
                break
            except OSError:
                if index == min(len(addresses), 3) - 1:
                    raise
        with stream:
            self.sock = self._context.wrap_socket(stream, server_hostname=self.host)


def time_left(maximum):
    seconds = min(maximum, float(os.getenv('PAPEREXEC_DEADLINE', 'inf')) - time.time())
    if seconds <= 0:
        raise ValueError('Acquisition stopped: task deadline reached')
    return seconds


@contextmanager
def response(url, query=False, sample=0):
    origin = public_url(url, query=query).hostname
    drive = re.fullmatch(r'https://drive\.google\.com/file/d/([\w-]+)/view', url, re.ASCII)
    if drive:
        url = 'https://drive.usercontent.google.com/download?id=' + drive[1] + '&export=download'
    try:
        for hop in range(5):
            parsed = public_url(url, query=bool(hop or query or drive))
            connection = PublicConnection(parsed.hostname, timeout=time_left(5 if sample else 10), context=ssl.create_default_context())
            try:
                target = (parsed.path or '/') + ('?' + parsed.query if parsed.query else '')
                headers = {'User-Agent': 'PaperExec/1.0 (research material acquisition)'}
                if sample:
                    headers['Range'] = f'bytes=0-{sample-1}'
                connection.request('GET', target, headers=headers)
                reply = connection.getresponse()
                if reply.status in (301, 302, 303, 307, 308) and reply.getheader('Location'):
                    url = redirect_url(origin, url, reply.getheader('Location'))
                    continue
                if reply.status != 200 and not (sample and reply.status == 206):
                    raise ValueError(f'{parsed.hostname}: HTTP {reply.status}; check public access and version')
                if drive and 'text/html' in (reply.getheader('Content-Type') or '').lower():
                    raise ValueError('Drive confirmation required; supply the file locally')
                yield reply, url.split('?', 1)[0]
                return
            finally:
                connection.close()
        raise ValueError('Too many redirects')
    except (http.client.HTTPException, OSError) as error:
        raise ValueError(f'{parsed.hostname}: {type(error).__name__}; check network and TLS, then retry') from error


class DownloadLimit(ValueError):
    def __init__(self, size, limit):
        self.size = size
        super().__init__(f'Download exceeds remaining limit ({limit} bytes)')


def sample_source(url, maximum=262144, limit=None):
    started = time.monotonic()
    with response(url, sample=maximum) as (reply, _):
        latency = time.monotonic() - started
        length = reply.getheader('Content-Length') or ''
        if reply.status == 206:
            interval = re.fullmatch(r'bytes 0-([0-9]+)/([0-9]+)', reply.getheader('Content-Range') or '')
            if not interval or int(interval[1]) >= maximum or int(interval[1]) >= int(interval[2]):
                raise ValueError('Invalid partial response')
            length = interval[2]
        if limit is not None and length.isdecimal() and int(length)>limit:
            return dict(size=int(length),bytes=0,latency=latency,rate=None,prefix=None)
        sample = reply.read(maximum)
        if not sample or 'text/html' in (reply.getheader('Content-Type') or '').lower() or sample.lstrip().lower().startswith((b'<!doctype html',b'<html')):
            raise ValueError('Received HTML instead of a public file' if sample else 'Empty response')
        return dict(size=int(length) if length.isdecimal() else None, bytes=len(sample), latency=latency,
                    rate=len(sample)/max(.01, time.monotonic()-started-latency), prefix=hashlib.sha256(sample).hexdigest())


def read_chunks(reply, limit, allow_unknown):
    length = reply.getheader('Content-Length')
    if length is None and not allow_unknown:
        raise ValueError('Unknown size: request permission before using --allow-unknown-size')
    if length is not None:
        if not length.isdecimal():
            raise ValueError('Invalid download size')
        if int(length) > limit:
            raise DownloadLimit(int(length), limit)
    total = 0
    deadline = time.monotonic() + time_left(180)
    while True:
        time_left(180)
        chunk = getattr(reply, 'read1', reply.read)(min(65536, limit - total + 1))
        if not chunk:
            break
        total += len(chunk)
        if total > limit or time.monotonic() > deadline:
            raise ValueError('Download exceeded size or time limit')
        yield chunk
    if not total or (length is not None and total != int(length)):
        raise ValueError('Empty or incomplete response')


def metadata(url):
    with response(url, query=True) as (reply, _):
        return b''.join(read_chunks(reply, 4 * 1024 * 1024, True)).decode('utf-8')


def download(url, target, limit, allow_unknown, pdf):
    digest = hashlib.sha256()
    with response(url) as (reply, resolved), target.open('xb') as output:
        free = int(shutil.disk_usage(target.parent).free * .8)
        length = reply.getheader('Content-Length') or ''
        if length.isdecimal() and int(length) > free:
            raise ValueError('Insufficient disk space; select a smaller shard')
        for chunk in read_chunks(reply, limit, allow_unknown):
            if output.tell() + len(chunk) > free:
                raise ValueError('Insufficient disk space; select a smaller shard')
            if not output.tell():
                if pdf and not chunk.startswith(b'%PDF-'):
                    raise ValueError('Expected a PDF, not a landing page')
                if 'text/html' in (reply.getheader('Content-Type') or '').lower() or chunk.lstrip().lower().startswith((b'<!doctype html', b'<html')):
                    raise ValueError('Received HTML instead of a public file')
            digest.update(chunk)
            output.write(chunk)
    return resolved, digest.hexdigest()


def search(title, provider):
    title = ' '.join(title.split())
    if not title or len(title) > 500:
        raise ValueError('Provide a paper title of at most 500 characters')
    if provider == 'github':
        query = urlencode({'q': title + ' in:name,description', 'per_page': 5})
        items = json.loads(metadata('https://api.github.com/search/repositories?' + query))['items']
        return [{'repository': item['full_name'], 'url': item['html_url'], 'description': item.get('description'),
                 'archived': item.get('archived')} for item in items]
    if provider == 'crossref':
        query = urlencode({'query.title': title, 'rows': 5})
        items = json.loads(metadata('https://api.crossref.org/works?' + query))['message']['items']
        return [{'title': (item.get('title') or [''])[0], 'doi': item.get('DOI'), 'url': item.get('URL'),
                 'authors': [author.get('family') for author in item.get('author', [])[:6]],
                 'published': item.get('published', {}).get('date-parts')} for item in items]
    query = urlencode({'search_query': 'ti:"' + title.replace('"', '') + '"', 'max_results': 5})
    feed = ET.fromstring(metadata('https://export.arxiv.org/api/query?' + query))
    results = []
    for entry in feed.findall('{*}entry'):
        ident = entry.findtext('{*}id', '').split('/abs/')[-1]
        if not re.fullmatch(ARXIV, ident):
            raise ValueError('arXiv returned an unexpected search result')
        results.append({'title': ' '.join(entry.findtext('{*}title', '').split()), 'arxiv': ident,
                        'authors': [author.text for author in entry.findall('{*}author/{*}name')[:6]],
                        'published': entry.findtext('{*}published'), 'doi': entry.findtext('{*}doi'),
                        'url': 'https://arxiv.org/abs/' + ident})
    return results


def paper_id(value):
    match = re.fullmatch(r'(?:arXiv:|https://(?:www\.)?arxiv\.org/(?:abs|html|pdf)/)?(' + ARXIV + r')(?:\.pdf)?', value, re.I)
    if not match:
        raise ValueError('Provide an arXiv ID or URL; use acquire search for titles')
    return match[1]


def paper_version(ident):
    if re.search(r'v\d+$', ident):
        return ident
    page = metadata('https://arxiv.org/abs/' + ident)
    versions = re.findall(r'/abs/' + re.escape(ident) + r'v(\d+)\b', page)
    if not versions:
        raise ValueError('Cannot pin the paper; specify an explicit arXiv version')
    return ident + 'v' + str(max(map(int, versions)))


def repository_ref(value, ref):
    match = re.fullmatch(GITHUB + r'(?:/tree/([\w.\-]+))?/?', value, re.ASCII)
    if not match or match[1].split('/')[1].startswith('.') or (match[2] and ref and match[2] != ref):
        raise ValueError('Use https://github.com/OWNER/REPO and optionally --ref COMMIT_OR_TAG')
    name = match[1].removesuffix('.git')
    ref = ref or match[2] or 'HEAD'
    if not re.fullmatch(r'[\w.\-/]+', ref, re.ASCII) or '..' in ref:
        raise ValueError('Invalid GitHub ref')
    return name, ref


def repository(value, ref):
    name, ref = repository_ref(value, ref)
    if not re.fullmatch(SHA, ref):
        info = json.loads(metadata(f'https://api.github.com/repos/{name}/commits/' + quote(ref, safe='')))
        ref = info['sha']
    if not isinstance(ref, str) or not re.fullmatch(SHA, ref):
        raise ValueError('Could not resolve GitHub commit')
    return name, ref.lower()


def gitlab_project(value, ref):
    parsed = public_url(value)
    project = parsed.path.strip('/').removesuffix('.git')
    if not parsed.hostname.startswith('gitlab.') or not re.fullmatch(r'[\w-][\w.-]*(?:/[\w-][\w.-]*)+', project, re.ASCII):
        raise ValueError('Use a public GitLab project URL')
    if ref and (not re.fullmatch(r'[\w.\-/]+', ref, re.ASCII) or '..' in ref):
        raise ValueError('Invalid GitLab ref')
    return f'https://{parsed.hostname}/{project}', f'https://{parsed.hostname}/api/v4/projects/' + quote(project, safe='') + '/repository'


def gitlab_tree(value, ref, prefix, offset):
    project, api = gitlab_project(value, ref)
    if offset % 100 or prefix.startswith('/'):
        raise ValueError('Use a relative directory and the returned next_offset')
    commit = ref if ref and re.fullmatch(SHA, ref) else json.loads(metadata(api + '/commits/' + quote(ref or 'HEAD', safe='')))['id']
    if not isinstance(commit, str) or not re.fullmatch(SHA, commit):
        raise ValueError('Could not resolve GitLab commit')
    query = urlencode(dict(ref=commit, recursive='true', path=prefix.rstrip('/'), page=offset//100+1, per_page=100))
    rows = json.loads(metadata(api + '/tree?' + query))
    if not isinstance(rows, list) or len(rows) > 100:
        raise ValueError('Invalid GitLab tree response')
    files = []
    for row in rows:
        if row.get('type') != 'blob' or row.get('mode') == '120000':
            continue
        path = row['path']
        if any(part in ('', '.', '..') for part in path.split('/')) or '\\' in path:
            raise ValueError('Invalid repository file path')
        files.append(dict(path=path, blob=row['id'], size=None, url=f'{project}/-/raw/{commit}/' + quote(path)))
    return dict(repository=project, commit=commit, files=files, count=len(files), truncated=len(rows)==100,
                next_offset=offset+100 if len(rows)==100 else None)


def inspect_source(action, value, ref=None, prefix='', offset=0):
    if action == 'probe':
        value = file_url(value)
        try:
            sample = sample_source(value, maximum=65536)
        except (OSError, ValueError) as error:
            return dict(status=diagnosis(error))
        return dict(status='sampled', **sample)
    if action != 'tree' or offset < 0 or '..' in prefix.split('/'):
        raise ValueError('Use a relative repository prefix and nonnegative offset')
    if value.startswith('https://gitlab.'):
        return gitlab_tree(value, ref, prefix, offset)
    repo, commit = repository(value, ref)
    document = json.loads(metadata(f'https://api.github.com/repos/{repo}/git/trees/{commit}?recursive=1'))
    entries = [row for row in document['tree'] if row.get('type') == 'blob' and row.get('mode') != '120000'
               and (not prefix or row['path'].startswith(prefix.rstrip('/') + '/'))]
    files = [dict(path=row['path'], size=row.get('size'), blob=row['sha'],
                  url=f'https://raw.githubusercontent.com/{repo}/{commit}/' + quote(row['path']))
             for row in entries[offset:offset+100]]
    return dict(repository=repo, commit=commit, files=files, count=len(entries), truncated=bool(document.get('truncated')),
                next_offset=offset+100 if len(entries) > offset+100 else None)


def discover(value, ref):
    if value.startswith('https://github.com/'):
        name, branch = repository_ref(value, ref)
        url = f'https://raw.githubusercontent.com/{name}/{branch}/README.md'
        try:
            text = metadata(url)
        except ValueError:
            url = f'https://api.github.com/repos/{name}/readme?ref=' + quote(branch, safe='')
            text = base64.b64decode(json.loads(metadata(url))['content']).decode('utf-8')
    else:
        ident = paper_version(paper_id(value))
        url = 'https://arxiv.org/html/' + ident
        try:
            text = metadata(url)
        except ValueError:
            url = 'https://arxiv.org/abs/' + ident
            text = metadata(url)
    text = html.unescape(text)
    text = re.sub(r'https://[^\s"<>\)]+\?[^\s"<>\)]*', '', text)
    links = [link.rstrip('.') for link in re.findall(GITHUB, text, re.ASCII)
             if link.lower() not in ('arxiv/html_feedback', 'brucemiller/latexml')]
    papers = re.findall(r'(?:arxiv\.org/(?:abs|pdf|html)/|arxiv:\s*)(' + ARXIV + ')', text, re.I)
    resources = re.findall(r'https://(?:huggingface\.co|zenodo\.org|figshare\.com|raw\.githubusercontent\.com|doi\.org)/[\w./%-]+', text)
    return {'evidence': url, 'resource_candidates': list(dict.fromkeys(link.rstrip('.') for link in resources))[:30],
            'repository_candidates': list(dict.fromkeys('https://github.com/' + link for link in links))[:30],
            'paper_candidates': list(dict.fromkeys(papers))[:30]}
