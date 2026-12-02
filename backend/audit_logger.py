import ipaddress
import logging
from flask import request
from psycopg2.extras import execute_values
from .db_handler import get_db_connection, release_db_connection

logger = logging.getLogger(__name__)


def _validated_ip(raw_ip):
    """Return a canonical IP string, or None if the value is not a valid IP."""
    if not raw_ip:
        return None
    try:
        return str(ipaddress.ip_address(str(raw_ip).strip()))
    except ValueError:
        return None


def _request_actor():
    user_id = None
    username = 'System'
    ip_address = None
    if request:
        ip_address = _validated_ip(request.remote_addr)
        if hasattr(request, 'user') and request.user:
            user_id = request.user.get('id')
            username = request.user.get('username')
    return user_id, username, ip_address


def create_audit_log(action, target_type=None, target_id=None, details=None, cur=None):
    """Helper function to insert a new record into the audit log.

    Pass an existing cursor `cur` to record the entry inside the caller's
    transaction without checking out a nested DB connection.
    """
    user_id, username, ip_address = _request_actor()
    params = (user_id, username, action, target_type, str(target_id), details, ip_address)

    if cur is not None:
        try:
            cur.execute("""
                INSERT INTO audit_log (user_id, username, action, target_type, target_id, details, ip_address)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            """, params)
        except Exception as e:
            logger.error(f'Failed to create audit log: {e}')
        return

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as own_cur:
            own_cur.execute("""
                INSERT INTO audit_log (user_id, username, action, target_type, target_id, details, ip_address)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            """, params)
            conn.commit()
    except Exception as e:
        logger.error(f'Failed to create audit log: {e}')
        if conn:
            conn.rollback()
    finally:
        if conn:
            release_db_connection(conn)


def create_audit_logs_batch(entries, cur=None):
    """Insert multiple audit log entries in a single batched INSERT.

    Each entry is a tuple of (action, target_type, target_id, details).
    """
    if not entries:
        return
    user_id, username, ip_address = _request_actor()
    rows = [
        (user_id, username, action, target_type, str(target_id), details, ip_address)
        for action, target_type, target_id, details in entries
    ]
    sql = """
        INSERT INTO audit_log (user_id, username, action, target_type, target_id, details, ip_address)
        VALUES %s
    """
    if cur is not None:
        try:
            execute_values(cur, sql, rows)
        except Exception as e:
            logger.error(f'Failed to create batched audit logs: {e}')
        return

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as own_cur:
            execute_values(own_cur, sql, rows)
            conn.commit()
    except Exception as e:
        logger.error(f'Failed to create batched audit logs: {e}')
        if conn:
            conn.rollback()
    finally:
        if conn:
            release_db_connection(conn)



