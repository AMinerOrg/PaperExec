"""Portable pre-header retries and phase budgets. No bench, SDK or dataset dependency."""
from __future__ import annotations

from email.utils import parsedate_to_datetime
import hashlib
import json
import math
import threading
import time
import urllib.error
import urllib.request

from .recovery import validate_policy


def policy_hash(policy):
    return hashlib.sha256(json.dumps(policy, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


class RecoveryTransport:
    def __init__(self, policy, total_seconds, max_requests=None, socket_timeout=600, observe=None):
        self.policy = validate_policy(policy)
        if not math.isfinite(total_seconds) or total_seconds <= 0:
            raise ValueError('Expected finite positive total budget')
        if max_requests is not None and (type(max_requests) is not int or max_requests < 1):
            raise ValueError('Invalid external request limit')
        if not math.isfinite(socket_timeout) or socket_timeout <= 0:
            raise ValueError('Invalid socket timeout')
        self.total_seconds, self.max_requests = total_seconds, max_requests
        self.socket_timeout, self.observe = socket_timeout, observe
        self.phase = 'setup'
        self.deadline = self.phase_deadline = None
        self.attempt_count = self.phase_attempt_start = 0
        self.stop_event = threading.Event()
        self.lock = threading.RLock()

    def emit(self, kind, value):
        if self.observe:
            self.observe(kind, value)

    def exhausted(self):
        with self.lock:
            return (self.stop_event.is_set() or self.phase == 'setup' or
                    (self.phase_deadline is not None and time.monotonic() >= self.phase_deadline) or
                    (self.max_requests is not None and self.attempt_count >= self.max_requests) or
                    (self.phase == 'recovery' and self.attempt_count - self.phase_attempt_start >=
                     self.policy['session']['max_upstream_attempts']) or
                    (self.phase == 'continuation' and self.attempt_count - self.phase_attempt_start >=
                     self.policy['continuation']['max_upstream_attempts']))

    def set_phase(self, phase):
        with self.lock:
            now = time.monotonic()
            allowed = {'primary', 'recovery'} | ({'continuation'} if 'continuation' in self.policy else set())
            if phase not in allowed or self.stop_event.is_set():
                raise ValueError('Unsupported or closed phase')
            if self.deadline is not None and now >= self.deadline:
                raise ValueError('Total deadline expired')
            if phase != self.phase:
                if self.phase == 'setup' and phase == 'primary':
                    self.deadline = now + self.total_seconds
                    reserve = min(self.policy['session']['max_seconds'],
                                  self.total_seconds * self.policy['session']['reserve_fraction'])
                    self.phase_deadline = self.deadline - reserve
                elif self.phase == 'primary' and phase == 'continuation':
                    reserve = min(self.policy['session']['max_seconds'],
                                  self.total_seconds * self.policy['session']['reserve_fraction'])
                    self.phase_deadline = min(self.deadline - reserve,
                                              now + self.policy['continuation']['max_seconds'])
                    self.phase_attempt_start = self.attempt_count
                elif self.phase in {'primary', 'continuation'} and phase == 'recovery':
                    self.phase_deadline = min(self.deadline, now + self.policy['session']['max_seconds'])
                    self.phase_attempt_start = self.attempt_count
                else:
                    raise ValueError('Cannot rewind phases or reset recovery allowance')
                self.phase = phase
            ack = {'phase':self.phase, 'policy_id':self.policy['id'], 'policy_sha256':policy_hash(self.policy),
                   'remaining_seconds':max(0, self.phase_deadline-now)}
            self.emit('phase', ack)
            return ack

    def admit(self, entry):
        with self.lock:
            if entry.setdefault('phase', self.phase) != self.phase:
                raise RuntimeError('Request belongs to an ended host phase; no replay')
            if self.exhausted():
                raise RuntimeError('Upstream attempt budget exhausted or trial ended')
            self.attempt_count += 1
            attempt = {'number':self.attempt_count, 'phase':self.phase, 'started_at':time.time()}
            entry.setdefault('attempts', []).append(attempt)
            self.emit('attempt_start', attempt)
            return attempt

    def open(self, request, entry):
        """Return raw response after headers; never replay a partially delivered body."""
        for retry in range(self.policy['transport']['retries'] + 1):
            attempt = self.admit(entry)
            try:
                timeout = max(.001, min(self.socket_timeout, self.phase_deadline-time.monotonic()))
                remote = urllib.request.urlopen(request, timeout=timeout)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                attempt.update(error=type(exc).__name__, finished_at=time.time())
                retryable = not isinstance(exc, urllib.error.HTTPError) or exc.code in {408,429,500,502,503,504}
                if isinstance(exc, urllib.error.HTTPError):
                    attempt['http_status'] = exc.code
                self.emit('attempt_error', attempt)
                if not retryable or retry == self.policy['transport']['retries']:
                    raise
                delay = min(self.policy['transport']['max_backoff_seconds'],
                            self.policy['transport']['backoff_seconds'] * 2**retry)
                if isinstance(exc, urllib.error.HTTPError) and exc.headers.get('Retry-After'):
                    value = exc.headers['Retry-After']
                    try:
                        after = float(value)
                    except ValueError:
                        try:
                            after = parsedate_to_datetime(value).timestamp() - time.time()
                        except (ValueError, TypeError, OverflowError):
                            after = 0
                    if math.isfinite(after):
                        delay = max(delay, after)
                if time.monotonic() + delay >= self.phase_deadline:
                    attempt['retry_wait_exceeds_budget'] = True
                    raise
                attempt['retry_delay_seconds'] = delay
                self.emit('retry_wait', attempt)
                if isinstance(exc, urllib.error.HTTPError):
                    exc.close()
                if self.stop_event.wait(delay):
                    raise RuntimeError('Trial ended during retry backoff')
            else:
                # Observer failures are local failures, never grounds to replay
                # a request whose provider has already returned headers.
                attempt['http_status'] = remote.status
                try:
                    self.emit('response_headers', attempt)
                except Exception:
                    remote.close()
                    raise
                return remote
        raise RuntimeError('Unreachable retry state')

    def close(self):
        self.stop_event.set()
