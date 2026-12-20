# backend/db_handler.py
from contextlib import contextmanager
from datetime import datetime, timedelta
import logging
import os
import threading  # cooperative under gevent: gunicorn_config.py calls monkey.patch_all()
import time
from typing import Dict, List, Optional, Tuple

from psycopg2 import extensions, pool

logger = logging.getLogger(__name__)

# DATABASE_URL takes precedence over the individual DB_* variables when set (issue #108).
DATABASE_URL = os.environ.get('DATABASE_URL')
DB_HOST = os.environ.get('DB_HOST', 'warrackerdb')
DB_PORT = os.environ.get('DB_PORT', '5432')
DB_NAME = os.environ.get('DB_NAME', 'warranty_db')
DB_USER = os.environ.get('DB_USER')
DB_PASSWORD = os.environ.get('DB_PASSWORD')


def _require_db_credentials():
    if not DATABASE_URL and (not DB_USER or not DB_PASSWORD):
        raise RuntimeError(
            "Missing required database environment variables: "
            "DB_USER and DB_PASSWORD must be set when DATABASE_URL is not used."
        )


def _connection_kwargs():
    """psycopg2 connection kwargs: DATABASE_URL wins over DB_* parts."""
    _require_db_credentials()
    if DATABASE_URL:
        return {'dsn': DATABASE_URL}
    return {
        'host': DB_HOST,
        'port': DB_PORT,
        'database': DB_NAME,
        'user': DB_USER,
        'password': DB_PASSWORD,
    }


def _env_number(name, default, cast, minimum):
    """Read a finite numeric setting >= minimum from the environment."""
    raw = os.environ.get(name, '').strip()
    if not raw:
        return default
    try:
        value = cast(raw)
    except ValueError:
        logger.warning(f"[DB_HANDLER] Ignoring {name}={raw!r}: not a valid number. Using {default}.")
        return default
    if value != value or value in (float('inf'), float('-inf')) or value < minimum:
        logger.warning(f"[DB_HANDLER] Ignoring {name}={raw!r}: must be a number of at least {minimum}. Using {default}.")
        return default
    return value


DB_POOL_MAX = _env_number('DB_POOL_MAX', 4, int, 1)
DB_POOL_MIN = min(_env_number('DB_POOL_MIN', 1, int, 0), DB_POOL_MAX)
DB_POOL_WAIT_SECONDS = _env_number('DB_POOL_WAIT_SECONDS', 30.0, float, 0)

connection_pool = None
pool_pid: Optional[int] = None
_pool_slots: Optional[threading.BoundedSemaphore] = None
_checked_out: Dict[int, Tuple[pool.AbstractConnectionPool, threading.BoundedSemaphore]] = {}
_init_lock = threading.Lock()


def _close_stale_pool_if_forked(current_pid: int) -> None:
    """Drop any pool inherited from a parent PID without sending Terminate on shared sockets (#299)."""
    global connection_pool, pool_pid, _pool_slots
    if connection_pool is not None and pool_pid is not None and pool_pid != current_pid:
        logger.warning(
            f"[DB_HANDLER] Detected PID change ({pool_pid} -> {current_pid}). Discarding inherited pool..."
        )
        connection_pool = None
        pool_pid = None
        _pool_slots = None
        _checked_out.clear()


class _RetainingThreadedConnectionPool(pool.ThreadedConnectionPool):
    """ThreadedConnectionPool that retains warm idle connections up to maxconn."""

    def _putconn(self, conn, key=None, close=False):
        if self.closed:
            raise pool.PoolError("connection pool is closed")
        if key is None:
            key = self._rused.get(id(conn))
            if key is None:
                raise pool.PoolError("trying to put unkeyed connection")

        if len(self._pool) < self.maxconn and not close and not conn.closed:
            status = conn.info.transaction_status
            if status == extensions.TRANSACTION_STATUS_UNKNOWN:
                conn.close()
            else:
                if status != extensions.TRANSACTION_STATUS_IDLE:
                    conn.rollback()
                self._pool.append(conn)
        else:
            conn.close()

        if not self.closed or key in self._used:
            del self._used[key]
            del self._rused[id(conn)]


def init_db_pool(max_retries=5, retry_delay=5):
    global connection_pool, pool_pid, _pool_slots
    current_pid = os.getpid()
    _close_stale_pool_if_forked(current_pid)

    if connection_pool is not None and pool_pid == current_pid:
        return connection_pool

    _require_db_credentials()
    last_exception = None
    for attempt in range(max_retries):
        try:
            logger.info(f"[DB_HANDLER] Initializing database pool (attempt {attempt + 1}/{max_retries})")
            connection_pool = _RetainingThreadedConnectionPool(
                DB_POOL_MIN, DB_POOL_MAX,
                **_connection_kwargs(),
                connect_timeout=10,
                application_name='warracker_optimized',
                options='-c statement_timeout=30000 -c TimeZone=UTC',
                keepalives=1,
                keepalives_idle=30,
                keepalives_interval=10,
                keepalives_count=5,
            )
            pool_pid = current_pid
            _pool_slots = threading.BoundedSemaphore(DB_POOL_MAX)
            _checked_out.clear()
            logger.info(f"[DB_HANDLER] Database pool initialized (min {DB_POOL_MIN}, max {DB_POOL_MAX}).")
            return connection_pool
        except Exception as e:
            last_exception = e
            logger.error(f"[DB_HANDLER] Pool initialization error: {e}; retrying in {retry_delay}s")
            time.sleep(retry_delay)

    logger.error(f"[DB_HANDLER] Failed to initialize database pool after {max_retries} attempts.")
    raise last_exception or Exception("Unknown error creating database pool")


def get_db_connection():
    global connection_pool, pool_pid
    current_pid = os.getpid()
    _close_stale_pool_if_forked(current_pid)

    if connection_pool is None or pool_pid != current_pid:
        with _init_lock:
            if connection_pool is None or pool_pid != current_pid:
                init_db_pool()
        if connection_pool is None or pool_pid != current_pid:
            raise Exception("Database connection pool is not initialized and could not be re-initialized.")

    for attempt in (1, 2):
        the_pool, slots = connection_pool, _pool_slots
        if not slots.acquire(timeout=DB_POOL_WAIT_SECONDS):
            logger.error(f"[DB_HANDLER] Connection pool exhausted (waited {DB_POOL_WAIT_SECONDS}s)")
            raise pool.PoolError("connection pool exhausted")
        try:
            conn = the_pool.getconn()
            if conn.closed:
                the_pool.putconn(conn, close=True)
                conn = the_pool.getconn()
        except Exception as e:
            slots.release()
            if attempt == 2:
                logger.error(f"[DB_HANDLER] Error getting connection from pool: {e}")
                raise
            logger.warning(f"[DB_HANDLER] Error getting connection from pool: {e}. Retrying once.")
            if the_pool.closed:
                with _init_lock:
                    if connection_pool is the_pool:
                        connection_pool = None
                        init_db_pool()
            continue
        _checked_out[id(conn)] = (the_pool, slots)
        return conn


def release_db_connection(conn):
    if conn is None:
        return
    owner = _checked_out.pop(id(conn), None)
    if owner is None:
        return
    the_pool, slots = owner
    try:
        broken = conn.closed or conn.info.transaction_status == extensions.TRANSACTION_STATUS_UNKNOWN
        if not broken and (
            conn.info.transaction_status != extensions.TRANSACTION_STATUS_IDLE
            or conn.status != extensions.STATUS_READY
        ):
            try:
                conn.rollback()
            except Exception as e:
                logger.warning(f"[DB_HANDLER] Rollback on release failed, discarding connection: {e}")
                broken = True
        if not broken and conn.autocommit:
            try:
                conn.autocommit = False
            except Exception as e:
                logger.warning(f"[DB_HANDLER] Resetting autocommit on release failed, discarding connection: {e}")
                broken = True
        the_pool.putconn(conn, close=broken)
    except Exception as e:
        logger.error(f"[DB_HANDLER] Error releasing connection to pool: {e}. Discarding it.")
        try:
            the_pool.putconn(conn, close=True)
        except Exception:
            try:
                if not conn.closed:
                    conn.close()
            except Exception:
                pass
    finally:
        try:
            slots.release()
        except ValueError:
            pass


@contextmanager
def db_connection(autocommit=False):
    """Borrow a pooled connection, rolling back on unhandled errors and always releasing."""
    conn = get_db_connection()
    try:
        if autocommit:
            conn.autocommit = True
        yield conn
    except BaseException:
        if not autocommit and not conn.closed:
            try:
                conn.rollback()
            except Exception:
                pass
        raise
    finally:
        release_db_connection(conn)


@contextmanager
def db_cursor(autocommit=False, commit=False):
    """Borrow a pooled connection + cursor with automatic rollback and release."""
    with db_connection(autocommit=autocommit) as conn:
        with conn.cursor() as cur:
            yield cur, conn
        if commit and not autocommit:
            conn.commit()


# Short-TTL in-process cache for site_settings reads (bypassed when app.config['TESTING'] is True).
_SITE_SETTINGS_CACHE_TTL = 5.0
_site_settings_cache: Dict[str, Tuple[Optional[str], float]] = {}
_site_settings_cache_lock = threading.Lock()


def _site_settings_cache_enabled() -> bool:
    try:
        from flask import current_app, has_app_context
        if has_app_context() and current_app.config.get('TESTING'):
            return False
    except Exception:
        pass
    return True


def invalidate_site_settings_cache(keys: Optional[List[str]] = None) -> None:
    """Clear cached site_settings entries (all keys or a subset)."""
    with _site_settings_cache_lock:
        if keys is None:
            _site_settings_cache.clear()
        else:
            for k in keys:
                _site_settings_cache.pop(k, None)


def get_site_settings(setting_names: List[str], defaults: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Fetch multiple site_settings keys in a single query with optional short-TTL caching."""
    defaults = defaults or {}
    result: Dict[str, str] = {}
    if not setting_names:
        return result

    use_cache = _site_settings_cache_enabled()
    now = time.monotonic()
    missing: List[str] = []

    if use_cache:
        with _site_settings_cache_lock:
            for key in setting_names:
                entry = _site_settings_cache.get(key)
                if entry is not None and (now - entry[1]) < _SITE_SETTINGS_CACHE_TTL:
                    result[key] = entry[0] if entry[0] is not None else defaults.get(key, '')
                else:
                    missing.append(key)
    else:
        missing = list(setting_names)

    if not missing:
        return result

    try:
        with db_cursor(autocommit=True) as (cursor, _):
            cursor.execute("SELECT key, value FROM site_settings WHERE key = ANY(%s)", (missing,))
            fetched = dict(cursor.fetchall())

        ts = time.monotonic()
        for key in missing:
            val = fetched.get(key)
            result[key] = val if val is not None else defaults.get(key, '')
        if use_cache:
            with _site_settings_cache_lock:
                for key in missing:
                    _site_settings_cache[key] = (fetched.get(key), ts)
    except Exception as e:
        logger.error(f"Error getting site settings {missing}: {e}")
        for key in missing:
            result[key] = defaults.get(key, '')
    return result


def get_site_setting(setting_name: str, default_value: str = '') -> str:
    """Get a site setting value from the database."""
    return get_site_settings([setting_name], {setting_name: default_value}).get(setting_name, default_value)


def check_global_view_access(is_admin: bool, cur=None) -> Optional[Tuple[str, int]]:
    """Return (error_message, status_code) if global view is denied, else None.

    Missing, NULL, malformed, or unreadable settings fail closed. Fresh
    installs still get the intended shared-instance posture from the
    migration seed rows.
    """
    fail_closed_defaults = {'global_view_enabled': 'false', 'global_view_admin_only': 'true'}
    if cur is not None:
        conn = getattr(cur, 'connection', None)
        use_savepoint = conn is not None and not getattr(conn, 'autocommit', True)
        try:
            if use_savepoint:
                cur.execute("SAVEPOINT check_global_view_settings")
            cur.execute(
                "SELECT key, value FROM site_settings WHERE key IN ('global_view_enabled', 'global_view_admin_only')"
            )
            settings = dict(cur.fetchall())
            if use_savepoint:
                cur.execute("RELEASE SAVEPOINT check_global_view_settings")
        except Exception as exc:
            logger.error(f"Error reading global view settings; failing closed: {exc}")
            if use_savepoint:
                try:
                    cur.execute("ROLLBACK TO SAVEPOINT check_global_view_settings")
                    cur.execute("RELEASE SAVEPOINT check_global_view_settings")
                except Exception:
                    pass
            settings = fail_closed_defaults
    else:
        settings = get_site_settings(
            ['global_view_enabled', 'global_view_admin_only'],
            fail_closed_defaults,
        )
    enabled_raw = settings.get('global_view_enabled')
    admin_only_raw = settings.get('global_view_admin_only')
    if str(enabled_raw if enabled_raw is not None else 'false').strip().lower() != 'true':
        return "Global view is disabled by administrator", 403
    if str(admin_only_raw if admin_only_raw is not None else 'true').strip().lower() != 'false' and not is_admin:
        return "Global view is restricted to administrators only", 403
    return None


def find_primary_admin_user_id(cur) -> Optional[int]:
    """Return the owner's user ID, or the first admin's ID if no owner exists."""
    cur.execute(
        "SELECT id FROM users WHERE is_owner = TRUE OR is_admin = TRUE "
        "ORDER BY is_owner DESC, id ASC LIMIT 1"
    )
    row = cur.fetchone()
    return row[0] if row else None


def get_expiring_warranties(days: int) -> List[Dict]:
    """Get non-lifetime warranties expiring within the specified number of days."""
    try:
        today = datetime.now().date()
        end_date = today + timedelta(days=days)
        with db_cursor(autocommit=True) as (cursor, _):
            cursor.execute("""
                SELECT id, product_name, expiration_date, user_id,
                       purchase_date, vendor, warranty_type, notes
                FROM warranties
                WHERE is_lifetime = false AND expiration_date BETWEEN %s AND %s
                ORDER BY user_id, expiration_date, product_name
            """, (today, end_date))
            warranties = [
                {
                    'id': row[0],
                    'product_name': row[1],
                    'expiration_date': row[2].isoformat() if row[2] else None,
                    'user_id': row[3],
                    'purchase_date': row[4].isoformat() if row[4] else None,
                    'vendor': row[5],
                    'warranty_type': row[6],
                    'notes': row[7],
                }
                for row in cursor.fetchall()
            ]
        logger.info(f"Found {len(warranties)} warranties expiring in {days} days")
        return warranties
    except Exception as e:
        logger.error(f"Error getting expiring warranties for {days} days: {e}")
        return []