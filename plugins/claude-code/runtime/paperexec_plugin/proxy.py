"""Optional loopback transport for native hosts outside any benchmark runner."""
from __future__ import annotations
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import secrets
import threading
import time
import urllib.error
import urllib.request
import urllib.parse

from .storage import write_json
from .transport import RecoveryTransport


class NativeProxy:
    def __init__(self, host, base_url, api_key, policy, seconds, log_path, max_requests=None):
        if host not in {'claude-code','codex'} or not api_key:
            raise ValueError('Supported host and provider credential required')
        self.transport = RecoveryTransport(policy, seconds, max_requests=max_requests)
        self.records, self.log_path = [], log_path
        self.lock = threading.Lock()
        self.token = secrets.token_urlsafe(24)
        base = base_url.rstrip('/')
        if not base.startswith(('http://','https://')):
            raise ValueError('Expected HTTP(S) provider endpoint')
        if host == 'claude-code' and not base.endswith('/v1'):
            base += '/v1'
        target = base + ('/messages' if host == 'claude-code' else '/responses')
        route = '/'+self.token+('/v1/messages' if host == 'claude-code' else '/v1/responses')
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass

            def begin(self):
                path = urllib.parse.urlsplit(getattr(self, 'path', '')).path
                kind = ('generation' if path == route else 'count_tokens' if
                        host == 'claude-code' and path == route+'/count_tokens' else 'unknown')
                self.entry = {'started_at':time.time(), 'phase':proxy.transport.phase,
                              'request_kind':kind, 'admitted':False, 'failure_stage':None,
                              'usage_observations':[]}
                with proxy.lock:
                    proxy.records.append(self.entry)
                    proxy.save()

            def reply(self, status, value, extra=None):
                data = json.dumps(value).encode()
                self.entry.update(http_status=status, finished_at=time.time())
                with proxy.lock:
                    proxy.save()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.send_header('Connection', 'close')
                self.close_connection = True
                for k,v in (extra or {}).items():
                    if v and '\r' not in v and '\n' not in v:
                        self.send_header(k,v)
                self.end_headers()
                try:
                    self.wfile.write(data)
                except OSError:
                    pass

            def reject(self, status, stage, message, extra=None):
                self.entry['failure_stage'] = stage
                kind = {401:'authentication_error',403:'permission_error',404:'not_found_error',
                        429:'rate_limit_error'}.get(status, 'api_error' if status>=500 else 'invalid_request_error')
                self.reply(status, {'type':'error','error':{'type':kind,'message':message}}, extra)

            def send_error(self, code, message=None, explain=None):
                self.begin()
                self.reject(code, 'http_parse_or_method', 'Invalid HTTP request or unsupported method')

            def do_POST(self):
                self.begin()
                entry = self.entry
                started = False
                observed = bytearray()
                sse = False
                counting = entry['request_kind'] == 'count_tokens'
                def observe(value):
                    if not isinstance(value,dict) or counting:
                        return
                    for obj in [value,value.get('message'),value.get('response')]:
                        if isinstance(obj,dict) and isinstance(obj.get('usage'),dict):
                            entry['usage_observations'].append({'event':value.get('type'),'usage':obj['usage']})
                    if value.get('type') in {'message_stop','response.completed'}:
                        entry['terminal_event_seen'] = True
                try:
                    if entry['request_kind'] == 'unknown':
                        return self.reject(404, 'routing', 'Unknown model endpoint')
                    lengths = self.headers.get_all('Content-Length', [])
                    if self.headers.get('Transfer-Encoding') or len(lengths) != 1:
                        return self.reject(400, 'request_framing', 'Exactly one Content-Length required')
                    try:
                        n = int(lengths[0])
                    except ValueError:
                        n = -1
                    if not 0 < n <= 32*1024*1024:
                        return self.reject(413 if n>32*1024*1024 else 400, 'request_framing', 'Invalid request size')
                    self.connection.settimeout(30)
                    data = self.rfile.read(n)
                    if len(data) != n:
                        return self.reject(400, 'request_body', 'Incomplete request body')
                    entry.update(request_sha256=hashlib.sha256(data).hexdigest(), admitted=True)
                    headers = {'Content-Type':'application/json', 'Accept':self.headers.get('Accept','application/json')}
                    for name in ('anthropic-version','anthropic-beta','Content-Encoding'):
                        if self.headers.get(name):
                            headers[name] = self.headers[name]
                    headers['x-api-key' if host=='claude-code' else 'Authorization'] = api_key if host=='claude-code' else 'Bearer '+api_key
                    url = target + ('/count_tokens' if counting else '')
                    if '?' in self.path:
                        url += '?' + self.path.split('?',1)[1]
                    req = urllib.request.Request(url,data=data,headers=headers)
                    if counting:
                        entry['billing_scope'] = 'excluded_auxiliary'
                        if proxy.transport.exhausted():
                            return self.reject(429, 'budget', 'Task phase ended')
                        remote = urllib.request.urlopen(req, timeout=max(.001,min(120,proxy.transport.phase_deadline-time.monotonic())))
                    else:
                        remote = proxy.transport.open(req,entry)
                    with remote:
                        entry['http_status'] = remote.status
                        content_type = remote.headers.get('Content-Type','application/json')
                        if counting:
                            value = json.loads(remote.read(1024*1024))
                            if not isinstance(value,dict) or type(value.get('input_tokens')) is not int or value['input_tokens']<0:
                                raise ValueError('Invalid count response')
                            entry['counted_input_tokens'] = value['input_tokens']
                            return self.reply(remote.status, {'input_tokens':value['input_tokens']})
                        sse = 'text/event-stream' in content_type
                        self.send_response(remote.status)
                        self.send_header('Content-Type',content_type)
                        self.send_header('Connection','close')
                        self.close_connection = True
                        self.end_headers()
                        started = True
                        while True:
                            chunk = remote.read1(65536)
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            self.wfile.flush()
                            observed.extend(chunk)
                            if sse:
                                while b'\n' in observed:
                                    line, _, rest = observed.partition(b'\n')
                                    observed[:] = rest
                                    if line.startswith(b'data:'):
                                        try:
                                            observe(json.loads(line[5:]))
                                        except ValueError:
                                            pass
                            if len(observed)>16*1024*1024:
                                observed.clear()
                                entry['usage_capture_truncated'] = True
                        entry['body_eof'] = True
                        if not sse and not entry.get('usage_capture_truncated'):
                            try:
                                observe(json.loads(observed))
                            except ValueError:
                                entry['invalid_json'] = True
                except urllib.error.HTTPError as exc:
                    entry.update(upstream_http_status=exc.code,error='HTTPError')
                    if not started:
                        self.reject(exc.code,'upstream_http','Upstream rejected the request',
                                    {'Retry-After':exc.headers.get('Retry-After','')})
                    exc.close()
                except (OSError, RuntimeError, ValueError) as exc:
                    entry.update(error=type(exc).__name__, failure_stage='upstream_transport_or_response')
                    if not started:
                        self.reject(502,'upstream_transport_or_response','Upstream transport failed')
                finally:
                    entry['finished_at'] = time.time()
                    if entry.get('attempts'):
                        entry['attempts'][-1].setdefault('finished_at',entry['finished_at'])
                    with proxy.lock:
                        proxy.save()

        self.server = ThreadingHTTPServer(('127.0.0.1',0),Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever,daemon=True)

    def start(self):
        self.thread.start()
        return f'http://127.0.0.1:{self.server.server_port}/{self.token}'

    def save(self):
        write_json(self.log_path, {'schema':1,'scope':'raw transport observations; no billing aggregation',
                                   'records':self.records})

    def close(self):
        self.transport.close()
        self.server.shutdown()
        self.server.server_close()
        self.save()
