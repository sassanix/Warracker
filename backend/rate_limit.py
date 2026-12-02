"""Conservative per-worker in-memory rate limiting for auth endpoints (AUTH-05)."""
from collections import OrderedDict
import threading
import time

LOGIN_MAX_FAILURES = 10
LOGIN_IP_MAX_FAILURES = 100
LOGIN_WINDOW_SECONDS = 300
RESET_MAX_REQUESTS = 5
RESET_WINDOW_SECONDS = 3600
MAX_TRACKED_KEYS = 10000


class _AttemptTracker:
    """Thread-safe per-key timestamp lists with bounded memory and window pruning."""

    def __init__(self, max_keys=MAX_TRACKED_KEYS, default_window=RESET_WINDOW_SECONDS):
        self._lock = threading.Lock()
        self._attempts = OrderedDict()
        self._max_keys = max_keys
        self._default_window = default_window
        self._writes_since_sweep = 0

    def _prune(self, key, window):
        cutoff = time.monotonic() - window
        stamps = [t for t in self._attempts.get(key, []) if t > cutoff]
        if stamps:
            self._attempts[key] = stamps
            self._attempts.move_to_end(key)
        else:
            self._attempts.pop(key, None)
        return stamps

    def _sweep_expired(self, window):
        cutoff = time.monotonic() - window
        expired = [k for k, stamps in self._attempts.items() if not stamps or stamps[-1] <= cutoff]
        for k in expired:
            self._attempts.pop(k, None)

    def record(self, key, window=None):
        now = time.monotonic()
        effective_window = self._default_window if window is None else window
        with self._lock:
            self._writes_since_sweep += 1
            if self._writes_since_sweep >= 256:
                self._sweep_expired(effective_window)
                self._writes_since_sweep = 0

            stamps = self._attempts.get(key)
            if stamps is None:
                if len(self._attempts) >= self._max_keys:
                    self._sweep_expired(effective_window)
                    while len(self._attempts) >= self._max_keys:
                        self._attempts.popitem(last=False)
                self._attempts[key] = [now]
            else:
                cutoff = now - effective_window
                self._attempts[key] = [t for t in stamps if t > cutoff] + [now]
                self._attempts.move_to_end(key)

    def count(self, key, window):
        with self._lock:
            return len(self._prune(key, window))

    def is_limited(self, key, limit, window):
        return self.count(key, window) >= limit

    def clear(self, key):
        with self._lock:
            self._attempts.pop(key, None)


_login_tracker = _AttemptTracker(default_window=LOGIN_WINDOW_SECONDS)
_login_ip_tracker = _AttemptTracker(default_window=LOGIN_WINDOW_SECONDS)
_reset_tracker = _AttemptTracker(default_window=RESET_WINDOW_SECONDS)


def _login_key(ip_address, username):
    return (ip_address or "", (username or "").lower())


def login_limited(ip_address, username):
    return (
        _login_tracker.is_limited(_login_key(ip_address, username), LOGIN_MAX_FAILURES, LOGIN_WINDOW_SECONDS)
        or (bool(ip_address) and _login_ip_tracker.is_limited(ip_address, LOGIN_IP_MAX_FAILURES, LOGIN_WINDOW_SECONDS))
    )


def record_login_failure(ip_address, username):
    _login_tracker.record(_login_key(ip_address, username), LOGIN_WINDOW_SECONDS)
    if ip_address:
        _login_ip_tracker.record(ip_address, LOGIN_WINDOW_SECONDS)


def clear_login_failures(ip_address, username):
    _login_tracker.clear(_login_key(ip_address, username))


def reset_request_limited(email):
    return _reset_tracker.is_limited((email or "").lower(), RESET_MAX_REQUESTS, RESET_WINDOW_SECONDS)


def record_reset_request(email):
    _reset_tracker.record((email or "").lower(), RESET_WINDOW_SECONDS)
