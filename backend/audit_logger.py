import ipaddress
import logging
from flask import request
from psycopg2.extras import execute_values

from .db_handler import db_cursor

logger = logging.getLogger(__name__)

_INSERT_SINGLE = (
    "INSERT INTO audit_log (user_id, username, action, target_type, target_id, details, ip_address) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s)"
)
_INSERT_BATCH = (
    "INSERT INTO audit_log (user_id, username, action, target_type, target_id, details, ip_address) "
    "VALUES %s"
)


def _validated_ip(raw_ip):
    """Return a canonical IP string, or None if the value is not a valid IP."""
    if not raw_ip:
        return None
    try:
        return str(ipaddress.ip_address(str(raw_ip).strip()))
    except ValueError:
        return None


def _request_actor():
    user_id, username, ip_address = None, 'System', None
    if request:
        ip_address = _validated_ip(request.remote_addr)
        if getattr(request, 'user', None):
            user_id = request.user.get('id')
            username = request.user.get('username')
    return user_id, username, ip_address


def _write_audit(writer, label, cur=None):
    try:
        if cur is not None:
            writer(cur)
        else:
            with db_cursor(commit=True) as (own_cur, _):
                writer(own_cur)
    except Exception as e:
        logger.error(f'Failed to create {label}: {e}')


def create_audit_log(action, target_type=None, target_id=None, details=None, cur=None):
    """Insert a new record into the audit log, reusing `cur` when supplied."""
    user_id, username, ip_address = _request_actor()
    params = (user_id, username, action, target_type, str(target_id), details, ip_address)
    _write_audit(lambda c: c.execute(_INSERT_SINGLE, params), 'audit log', cur=cur)


def create_audit_logs_batch(entries, cur=None):
    """Insert multiple (action, target_type, target_id, details) audit entries in one query."""
    if not entries:
        return
    user_id, username, ip_address = _request_actor()
    rows = [
        (user_id, username, action, target_type, str(target_id), details, ip_address)
        for action, target_type, target_id, details in entries
    ]
    _write_audit(lambda c: execute_values(c, _INSERT_BATCH, rows), 'batched audit logs', cur=cur)
