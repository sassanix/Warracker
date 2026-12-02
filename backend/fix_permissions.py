#!/usr/bin/env python3
import grp
import logging
import os
import pwd
import sys
import time
from urllib.parse import parse_qsl, unquote, urlparse

import psycopg2
from psycopg2.extensions import AsIs

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def _quote_ident(name):
    """Quote a PostgreSQL identifier, preserving case (issue #187)."""
    return '"' + str(name).replace('"', '""') + '"'


def _db_parts():
    url = os.environ.get('DATABASE_URL')
    if url:
        p = urlparse(url)
        parts = {
            'host': p.hostname or 'localhost',
            'port': str(p.port) if p.port else '5432',
            'name': (p.path or '').lstrip('/') or 'warranty_db',
            'user': unquote(p.username) if p.username else None,
            'password': unquote(p.password) if p.password else None,
        }
        options = dict(parse_qsl(p.query, keep_blank_values=True))
        if options:
            parts['options'] = options
        return parts
    return {
        'host': os.environ.get('DB_HOST', 'warrackerdb'),
        'port': os.environ.get('DB_PORT', '5432'),
        'name': os.environ.get('DB_NAME', 'warranty_db'),
        'user': os.environ.get('DB_USER'),
        'password': os.environ.get('DB_PASSWORD'),
    }


_DB = _db_parts()
DB_HOST = _DB['host']
DB_PORT = _DB['port']
DB_NAME = _DB['name']
DB_USER = _DB['user']
DB_PASSWORD = _DB['password']


def create_db_connection(max_retries=5, retry_delay=5):
    """Create a database connection with retry logic."""
    if not DB_USER or not DB_PASSWORD:
        raise RuntimeError(
            "Missing required database environment variables: "
            "DB_USER and DB_PASSWORD must be set (or DATABASE_URL must include credentials)."
        )
    last_exception = None
    for attempt in range(max_retries):
        try:
            logger.info(f"Connecting to database (attempt {attempt + 1}/{max_retries})")
            return psycopg2.connect(
                host=DB_HOST, port=DB_PORT, database=DB_NAME,
                user=DB_USER, password=DB_PASSWORD, **_DB.get('options', {}),
            )
        except Exception as e:
            last_exception = e
            logger.error(f"Database connection error: {e}; retrying in {retry_delay}s")
            time.sleep(retry_delay)
    raise last_exception


def fix_upload_folder_permissions():
    """Fix upload folder ownership for warracker user (uid:999, gid:999)."""
    try:
        upload_folder = os.environ.get('UPLOAD_FOLDER', '/data/uploads')
        warracker_uid = warracker_gid = 999

        if not os.path.exists(upload_folder):
            os.makedirs(upload_folder, mode=0o755, exist_ok=True)
            os.chown(upload_folder, warracker_uid, warracker_gid)
            return

        stat_info = os.stat(upload_folder)
        if stat_info.st_uid == warracker_uid and stat_info.st_gid == warracker_gid:
            return

        try:
            owner_str = f"{pwd.getpwuid(stat_info.st_uid).pw_name}:{grp.getgrgid(stat_info.st_gid).gr_name}"
        except KeyError:
            owner_str = f"{stat_info.st_uid}:{stat_info.st_gid}"
        logger.info(f"Fixing upload folder ownership from {owner_str} to {warracker_uid}:{warracker_gid}")

        # Never follow symlinks inside the writable uploads volume.
        for root, dirs, files in os.walk(upload_folder, followlinks=False):
            for path in [root, *(os.path.join(root, name) for name in dirs + files)]:
                if not os.path.islink(path):
                    os.lchown(path, warracker_uid, warracker_gid)
    except PermissionError as e:
        logger.warning(f"Permission denied fixing upload folder (requires root): {e}")
    except Exception as e:
        logger.error(f"Error fixing upload folder permissions: {e}")


def fix_database_permissions():
    """Run the fix_permissions.sql script."""
    conn = None
    try:
        conn = create_db_connection()
        conn.autocommit = True
        script_path = os.path.join(os.path.dirname(__file__), 'fix_permissions.sql')
        with open(script_path, 'r') as fh:
            sql_script = fh.read()
        with conn.cursor() as cursor:
            cursor.execute(sql_script, {
                "db_name": AsIs(_quote_ident(DB_NAME)),
                "db_user": AsIs(_quote_ident(DB_USER)),
            })
        logger.info("Database permissions fixed successfully")
    except Exception as e:
        logger.error(f"Error fixing database permissions: {e}")
        sys.exit(1)
    finally:
        if conn:
            conn.close()


def fix_permissions():
    """Fix both upload folder and database permissions."""
    fix_upload_folder_permissions()
    fix_database_permissions()


if __name__ == "__main__":
    fix_permissions()
