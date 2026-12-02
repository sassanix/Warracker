# backend/db_handler.py
import os
import psycopg2
from psycopg2 import pool, extensions
import logging
import time
import threading  # cooperative under gevent: gunicorn_config.py calls monkey.patch_all()
from datetime import datetime, timedelta
from typing import List, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

# PostgreSQL connection details
# DATABASE_URL (e.g. postgresql://user:pass@host:5432/dbname) takes precedence
# over the individual DB_* variables when set (issue #108).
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
    """Read a numeric setting from the environment.

    Falls back to the default (with a warning) when the value is not a finite
    number or is below the minimum, so a typo can't stop the app from starting.
    """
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

# Connection pool settings (per worker process).
# DB_POOL_MAX: most connections a worker holds at once (default 4).
# DB_POOL_MIN: idle connections kept open (default 1). psycopg2 closes a
#   returned connection when this many are already idle, so under sustained
#   load a value below DB_POOL_MAX means reconnecting; raise it to keep
#   connections open at the cost of holding them while idle.
# DB_POOL_WAIT_SECONDS: how long a request waits for a free connection before
#   failing with "connection pool exhausted" (default 30, 0 = don't wait).
DB_POOL_MAX = _env_number('DB_POOL_MAX', 4, int, 1)
DB_POOL_MIN = _env_number('DB_POOL_MIN', 1, int, 0)
if DB_POOL_MIN > DB_POOL_MAX:
    logger.warning(f"[DB_HANDLER] DB_POOL_MIN ({DB_POOL_MIN}) is above DB_POOL_MAX ({DB_POOL_MAX}). Using {DB_POOL_MAX}.")
    DB_POOL_MIN = DB_POOL_MAX
DB_POOL_WAIT_SECONDS = _env_number('DB_POOL_WAIT_SECONDS', 30.0, float, 0)

connection_pool = None # Global connection pool for this module
# Track the PID that created the current pool to detect post-fork reuse
pool_pid: Optional[int] = None
# Caps checkouts at DB_POOL_MAX so callers wait for a free connection instead
# of failing straight away.
_pool_slots: Optional[threading.BoundedSemaphore] = None
# Connections handed out by get_db_connection(), mapped to the pool and
# semaphore they came from, so each is returned exactly once, to its own pool.
_checked_out: Dict[int, Tuple[pool.AbstractConnectionPool, threading.BoundedSemaphore]] = {}
# Serialises pool creation. Under gevent, the first requests on a new worker
# (for example after a max_requests restart) would otherwise each create a pool.
_init_lock = threading.Lock()

def _close_stale_pool_if_forked(current_pid: int) -> None:
    """Drop any pool created in a different process.

    Gunicorn with preload_app=True forks workers after the app (and
    pool) may be initialized. Psycopg2 connections/pools are not
    fork-safe. If we detect that the pool was created in a different
    PID, drop the reference so a fresh, per-process pool is created.

    Do NOT close the inherited connections: closing one sends a
    Terminate message on the socket the parent still shares, which
    kills the parent's connection ("server closed the connection
    unexpectedly", #299). Dropping the reference is safe: the child's
    copies of the sockets are closed by the kernel without a
    Terminate message, and the parent keeps its own references.
    """
    global connection_pool, pool_pid, _pool_slots
    if connection_pool is not None and pool_pid is not None and pool_pid != current_pid:
        logger.warning(f"[DB_HANDLER] Detected PID change (pool pid {pool_pid} -> current pid {current_pid}). Discarding inherited pool and reinitializing...")
        connection_pool = None
        pool_pid = None
        _pool_slots = None
        _checked_out.clear()

class _RetainingThreadedConnectionPool(pool.ThreadedConnectionPool):
    """ThreadedConnectionPool that retains warm idle connections up to maxconn.

    psycopg2's stock AbstractConnectionPool._putconn closes any returned
    connection whenever len(self._pool) >= self.minconn. With DB_POOL_MIN=1,
    every concurrent burst (>1 in-flight request) repeatedly creates,
    authenticates, and destroys PostgreSQL backend processes. Retaining up to
    maxconn keeps lazy startup (only minconn opened at boot) while avoiding
    reconnect storms under concurrent page loads.
    """

    def _putconn(self, conn, key=None, close=False):
        if self.closed:
            raise pool.PoolError("connection pool is closed")
        if key is None:
            key = self._rused.get(id(conn))
            if key is None:
                raise pool.PoolError("trying to put unkeyed connection")

        if len(self._pool) < self.maxconn and not close:
            if not conn.closed:
                status = conn.info.transaction_status
                if status == extensions.TRANSACTION_STATUS_UNKNOWN:
                    conn.close()
                elif status != extensions.TRANSACTION_STATUS_IDLE:
                    conn.rollback()
                    self._pool.append(conn)
                else:
                    self._pool.append(conn)
        else:
            conn.close()

        if not self.closed or key in self._used:
            del self._used[key]
            del self._rused[id(conn)]


def init_db_pool(max_retries=5, retry_delay=5):
    global connection_pool, pool_pid, _pool_slots # Ensure we're modifying the global variable in this module
    attempt = 0
    last_exception = None
    
    current_pid = os.getpid()
    # If a pool exists but was created in a different PID, ensure we drop it first
    _close_stale_pool_if_forked(current_pid)

    if connection_pool is not None and pool_pid == current_pid:
        logger.info("[DB_HANDLER] Database connection pool already initialized for this process.")
        return connection_pool

    _require_db_credentials()

    while attempt < max_retries:
        try:
            logger.info(f"[DB_HANDLER] Attempting to initialize database pool (attempt {attempt+1}/{max_retries})")
            # Retaining pool opens DB_POOL_MIN at boot and keeps up to
            # DB_POOL_MAX connections warm across concurrent bursts.
            connection_pool = _RetainingThreadedConnectionPool(
                DB_POOL_MIN, DB_POOL_MAX,
                **_connection_kwargs(),
                # Memory optimization settings
                connect_timeout=10,  # Connection timeout
                application_name='warracker_optimized',  # Identify connections
                # Resilience against stale/dead connections (see issue #239):
                # - statement_timeout bounds any single query so a greenlet can
                #   never block inside libpq forever on a dead connection
                # - TCP keepalives let the OS detect a dead peer on idle conns
                options='-c statement_timeout=30000',
                keepalives=1,
                keepalives_idle=30,
                keepalives_interval=10,
                keepalives_count=5,
            )
            logger.info(f"[DB_HANDLER] Database connection pool initialized successfully (min {DB_POOL_MIN}, max {DB_POOL_MAX}).")
            pool_pid = current_pid
            _pool_slots = threading.BoundedSemaphore(DB_POOL_MAX)
            _checked_out.clear()
            return connection_pool # Return the pool for external check if needed
        except Exception as e:
            last_exception = e
            logger.error(f"[DB_HANDLER] Database connection pool initialization error: {e}")
            logger.info(f"[DB_HANDLER] Retrying in {retry_delay} seconds...")
            time.sleep(retry_delay)
            attempt += 1
    
    logger.error(f"[DB_HANDLER] Failed to initialize database pool after {max_retries} attempts.")
    if last_exception:
        raise last_exception
    else:
        raise Exception("Unknown error creating database pool")

def get_db_connection():
    global connection_pool, pool_pid
    current_pid = os.getpid()

    # Detect and clean up any forked/stale pool
    _close_stale_pool_if_forked(current_pid)

    if connection_pool is None or pool_pid != current_pid:
        with _init_lock:
            if connection_pool is None or pool_pid != current_pid:
                if connection_pool is None:
                    logger.info("[DB_HANDLER] Database connection pool not initialized in this process. Initializing now...")
                else:
                    logger.warning("[DB_HANDLER] Pool PID mismatch detected. Reinitializing pool for current process...")
                init_db_pool() # Attempt to initialize it for this PID
        if connection_pool is None or pool_pid != current_pid: # If still invalid after attempt
            logger.critical("[DB_HANDLER] CRITICAL: Database pool initialization failed for current process.")
            raise Exception("Database connection pool is not initialized and could not be re-initialized.")
    # If getconn fails (e.g. the database restarted and a new connection can't
    # be opened yet), release the slot and try once more. A closed pool is
    # replaced before the retry.
    for attempt in (1, 2):
        # Use the pool and its semaphore as a pair, even if the globals change
        # before the connection is released.
        the_pool, slots = connection_pool, _pool_slots
        if not slots.acquire(timeout=DB_POOL_WAIT_SECONDS):
            logger.error(f"[DB_HANDLER] Error getting connection from pool: connection pool exhausted (waited {DB_POOL_WAIT_SECONDS}s)")
            raise pool.PoolError("connection pool exhausted")
        try:
            conn = the_pool.getconn()
            if conn.closed:  # closed by the server since it was last used: replace it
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
                        logger.warning("[DB_HANDLER] Connection pool is closed. Reinitializing...")
                        connection_pool = None
                        init_db_pool()
            continue
        _checked_out[id(conn)] = (the_pool, slots)
        return conn

def release_db_connection(conn):
    if conn is None:
        return
    key = id(conn)
    owner = _checked_out.pop(key, None)
    if owner is None:
        # Already released (some code paths release twice). Returning or
        # closing it again could close a connection another request now holds.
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

# Short-TTL in-process cache for site_settings reads.
# Automatically bypassed when Flask app.config['TESTING'] is True so tests that
# mutate site_settings directly via SQL see changes immediately.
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
                    val = entry[0]
                    result[key] = val if val is not None else defaults.get(key, '')
                else:
                    missing.append(key)
    else:
        missing = list(setting_names)

    if not missing:
        return result

    conn = None
    try:
        conn = get_db_connection()
        conn.autocommit = True
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT key, value FROM site_settings WHERE key = ANY(%s)",
                (missing,),
            )
            fetched = dict(cursor.fetchall())

        ts = time.monotonic()
        if use_cache:
            with _site_settings_cache_lock:
                for key in missing:
                    val = fetched.get(key)
                    _site_settings_cache[key] = (val, ts)
                    result[key] = val if val is not None else defaults.get(key, '')
        else:
            for key in missing:
                val = fetched.get(key)
                result[key] = val if val is not None else defaults.get(key, '')
        return result
    except Exception as e:
        logger.error(f"Error getting site settings {missing}: {e}")
        for key in missing:
            result[key] = defaults.get(key, '')
        return result
    finally:
        if conn:
            release_db_connection(conn)


def get_site_setting(setting_name: str, default_value: str = '') -> str:
    """Get a site setting value from the database"""
    return get_site_settings([setting_name], {setting_name: default_value}).get(setting_name, default_value)

def get_expiring_warranties(days: int) -> List[Dict]:
    """Get warranties expiring within the specified number of days"""
    conn = None
    try:
        conn = get_db_connection()
        conn.autocommit = True
        cursor = conn.cursor()
        
        # Calculate the date range
        today = datetime.now().date()
        end_date = today + timedelta(days=days)
        
        # Query for non-lifetime warranties expiring within the specified days
        # Include warranties expiring from today up to the target date
        cursor.execute("""
            SELECT 
                id, product_name, expiration_date, user_id,
                purchase_date, vendor, warranty_type, notes
            FROM warranties 
            WHERE is_lifetime = false 
            AND expiration_date BETWEEN %s AND %s
            ORDER BY user_id, expiration_date, product_name
        """, (today, end_date))
        
        results = cursor.fetchall()
        cursor.close()
        
        warranties = []
        for row in results:
            warranty = {
                'id': row[0],
                'product_name': row[1],
                'expiration_date': row[2].isoformat() if row[2] else None,
                'user_id': row[3],
                'purchase_date': row[4].isoformat() if row[4] else None,
                'vendor': row[5],
                'warranty_type': row[6],
                'notes': row[7]
            }
            warranties.append(warranty)
        
        logger.info(f"Found {len(warranties)} warranties expiring in {days} days")
        return warranties
        
    except Exception as e:
        logger.error(f"Error getting expiring warranties for {days} days: {e}")
        return []
    finally:
        if conn:
            release_db_connection(conn)

def get_all_expiring_warranties(max_days: int = 30) -> Dict[int, List[Dict]]:
    """Get all warranties expiring within max_days, grouped by days until expiration"""
    conn = None
    try:
        conn = get_db_connection()
        conn.autocommit = True
        cursor = conn.cursor()
        
        today = datetime.now().date()
        max_date = today + timedelta(days=max_days)
        
        cursor.execute("""
            SELECT 
                id, product_name, expiration_date, user_id,
                purchase_date, vendor, warranty_type, notes,
                (expiration_date - %s) as days_until_expiry
            FROM warranties 
            WHERE is_lifetime = false 
            AND expiration_date BETWEEN %s AND %s
            ORDER BY expiration_date, product_name
        """, (today, today, max_date))
        
        results = cursor.fetchall()
        cursor.close()
        
        # Group by days until expiry
        grouped_warranties = {}
        for row in results:
            days_until = row[8].days if row[8] else 0
            
            if days_until not in grouped_warranties:
                grouped_warranties[days_until] = []
            
            warranty = {
                'id': row[0],
                'product_name': row[1],
                'expiration_date': row[2].isoformat() if row[2] else None,
                'user_id': row[3],
                'purchase_date': row[4].isoformat() if row[4] else None,
                'vendor': row[5],
                'warranty_type': row[6],
                'notes': row[7],
                'days_until_expiry': days_until
            }
            grouped_warranties[days_until].append(warranty)
        
        return grouped_warranties
        
    except Exception as e:
        logger.error(f"Error getting all expiring warranties: {e}")
        return {}
    finally:
        if conn:
            release_db_connection(conn)

def update_site_setting(setting_name: str, setting_value: str) -> bool:
    """Update a site setting in the database"""
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        
        cursor.execute("""
            INSERT INTO site_settings (key, value) 
            VALUES (%s, %s)
            ON CONFLICT (key) 
            DO UPDATE SET value = EXCLUDED.value, updated_at = CURRENT_TIMESTAMP
        """, (setting_name, setting_value))
        
        conn.commit()
        cursor.close()
        invalidate_site_settings_cache([setting_name])
        return True
        
    except Exception as e:
        logger.error(f"Error updating site setting {setting_name}: {e}")
        if conn:
            conn.rollback()
        return False
    finally:
        if conn:
            release_db_connection(conn)