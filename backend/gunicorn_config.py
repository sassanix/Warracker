#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Gunicorn configuration for Warracker with configurable memory modes."""
import os

# Mark this process tree as running under gunicorn before create_app loads (#299).
os.environ["WARRACKER_GUNICORN_MASTER"] = "1"

memory_mode = os.environ.get('WARRACKER_MEMORY_MODE', 'optimized').lower()

# Apply gevent + psycogreen monkey patching early for SSL/psycopg2 compatibility (#239).
if memory_mode in ('optimized', 'performance'):
    try:
        from gevent import monkey
        monkey.patch_all()
        print("✅ Early gevent monkey patch applied for SSL compatibility.")
    except ImportError:
        print("⚠️ Gevent not found, but gevent workers will be requested.")
    try:
        from psycogreen.gevent import patch_psycopg
        patch_psycopg()
        print("✅ psycogreen gevent patch applied for psycopg2.")
    except ImportError:
        print("⚠️ psycogreen not installed; psycopg2 will block gevent workers on slow queries.")

bind = "0.0.0.0:5000"


def _resolve_forwarded_allow_ips():
    """Limit which peers Gunicorn trusts for X-Forwarded-* headers (H-03)."""
    explicit = os.environ.get('GUNICORN_FORWARDED_ALLOW_IPS', '').strip()
    if explicit:
        return explicit
    trust_override = os.environ.get('TRUST_PROXY_HEADERS', '').strip().lower()
    if trust_override == 'true':
        return '*'
    if trust_override == 'false':
        return ''
    if os.environ.get('DISABLE_NGINX', 'false').strip().lower() == 'true':
        return '127.0.0.1,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,169.254.0.0/16,fc00::/7,fe80::/10'
    return '127.0.0.1,::1'


forwarded_allow_ips = _resolve_forwarded_allow_ips()

_MEMORY_MODES = {
    'ultra-light': (1, 'sync', 50, 2000, 67108864),
    'performance': (4, 'gevent', 200, 10000, 268435456),
    'optimized': (2, 'gevent', 100, 5000, 134217728),
}
workers, worker_class, worker_connections, max_requests, worker_rlimit_as = _MEMORY_MODES.get(
    memory_mode, _MEMORY_MODES['optimized']
)

os.environ["GUNICORN_WORKER_CLASS"] = worker_class
os.environ["WARRACKER_GUNICORN_MASTER_PID"] = str(os.getpid())

timeout = 120
keepalive = 65  # Above Nginx upstream keepalive_timeout (60s)
max_requests_jitter = 250
limit_request_line = 8190
limit_request_fields = 200
limit_request_field_size = 8190
preload_app = True
worker_tmp_dir = "/dev/shm"


def worker_int(worker):
    print(f"Worker {worker.pid} received SIGINT/SIGQUIT")


def worker_abort(worker):
    print(f"Worker {worker.pid} received SIGABRT")


def worker_exit(server, worker):
    print(f"Worker {worker.pid} exited")


def on_starting(server):
    print("Server is starting with memory-optimized configuration")


def when_ready(server):
    """Start the single notification scheduler in the master before workers spawn (#299)."""
    try:
        from backend.notifications import init_scheduler
        from backend.db_handler import get_db_connection, release_db_connection
        app = server.app.wsgi()
        if init_scheduler(app, get_db_connection, release_db_connection, force=True):
            print("Notification scheduler started in the gunicorn master")
        else:
            print("Warning: notification scheduler did not start in the gunicorn master")
    except Exception as e:
        print(f"Warning: failed to start notification scheduler in the gunicorn master: {e}")


def post_fork(server, worker):
    """Label worker and discard any scheduler inherited from the master (#299)."""
    os.environ["GUNICORN_WORKER_ID"] = str(worker.age - 1)
    os.environ["GUNICORN_WORKER_PROCESS_NAME"] = f"worker-{worker.age - 1}"
    os.environ["GUNICORN_WORKER_CLASS"] = worker_class
    try:
        from backend.notifications import discard_inherited_scheduler
        discard_inherited_scheduler()
    except Exception as e:
        print(f"Warning: could not discard inherited scheduler: {e}")
    print(f"Worker {worker.pid} (ID: {worker.age - 1}) forked")


def pre_fork(server, worker):
    print(f"Forking worker #{worker.age}")


print(
    f"Gunicorn configuration loaded: {workers} {worker_class} workers in {memory_mode.upper()} mode "
    f"(limit {worker_rlimit_as // 1024 // 1024}MB, max_connections={worker_connections})"
)