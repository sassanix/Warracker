# backend/__init__.py
import ipaddress
import logging
import os

from flask import Flask, current_app, jsonify, send_from_directory
import psycopg2.errors
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import safe_join

logger = logging.getLogger(__name__)

# Explicit proxy networks (not ip.is_private, which includes documentation CIDRs).
_TRUSTED_PROXY_NETWORKS = (
    ipaddress.ip_network('127.0.0.0/8'),
    ipaddress.ip_network('10.0.0.0/8'),
    ipaddress.ip_network('172.16.0.0/12'),
    ipaddress.ip_network('192.168.0.0/16'),
    ipaddress.ip_network('169.254.0.0/16'),
    ipaddress.ip_network('::1/128'),
    ipaddress.ip_network('fc00::/7'),
    ipaddress.ip_network('fe80::/10'),
)

_NO_STORE_HTML_FILES = frozenset({'reset-password.html', 'auth-redirect.html'})


def _proxy_fix_x_for():
    """Number of trusted X-Forwarded-For hops to strip (default 1; set 2 behind outer proxy + nginx)."""
    raw = (os.environ.get('PROXY_FIX_X_FOR') or '').strip()
    if not raw:
        return 1
    try:
        val = int(raw)
    except ValueError:
        logger.warning(f"Invalid PROXY_FIX_X_FOR={raw!r}; defaulting to 1.")
        return 1
    return max(0, min(val, 10))


def _forwarded_headers_trusted(remote_addr):
    """Whether X-Forwarded-* headers from this peer may be believed (CFG-11)."""
    override = os.environ.get('TRUST_PROXY_HEADERS', '').lower()
    if override in ('true', 'false'):
        return override == 'true'
    try:
        addr = ipaddress.ip_address(remote_addr or '')
    except ValueError:
        return False
    return any(addr.version == net.version and addr in net for net in _TRUSTED_PROXY_NETWORKS)


class _ForwardedHeaderGuard:
    """Strip forwarded headers from untrusted peers before ProxyFix sees them."""
    _FORWARDED_HEADERS = (
        'HTTP_X_FORWARDED_FOR',
        'HTTP_X_FORWARDED_PROTO',
        'HTTP_X_FORWARDED_HOST',
        'HTTP_X_FORWARDED_PREFIX',
    )

    def __init__(self, app):
        self.app = app

    def __call__(self, environ, start_response):
        if not _forwarded_headers_trusted(environ.get('REMOTE_ADDR', '')):
            for header in self._FORWARDED_HEADERS:
                environ.pop(header, None)
        return self.app(environ, start_response)


def ensure_owner_exists():
    """Ensure an application owner exists on startup as a backup to migrations."""
    from .db_handler import db_cursor

    try:
        with db_cursor() as (cur, conn):
            try:
                cur.execute(
                    "SELECT 1 FROM information_schema.columns "
                    "WHERE table_name = 'users' AND column_name = 'is_owner'"
                )
                if not cur.fetchone():
                    logger.info("is_owner column not yet created, skipping owner check")
                    return
                cur.execute("SELECT id, username FROM users WHERE is_owner = TRUE")
                owners = cur.fetchall()
            except psycopg2.errors.UndefinedColumn:
                logger.info("is_owner column not yet created, skipping owner check")
                return

            if owners:
                logger.info(f"Application owner(s) confirmed: {[f'{o[1]} (ID:{o[0]})' for o in owners]}")
                return

            logger.info("No application owner found, attempting to promote first user...")
            first_user_id = None
            for query in (
                "SELECT id FROM users WHERE created_at IS NOT NULL ORDER BY created_at ASC, id ASC LIMIT 1",
                "SELECT id FROM users ORDER BY id ASC LIMIT 1",
                "SELECT id FROM users WHERE is_admin = TRUE ORDER BY id ASC LIMIT 1",
            ):
                try:
                    cur.execute(query)
                    row = cur.fetchone()
                    if row:
                        first_user_id = row[0]
                        break
                except Exception as e:
                    logger.warning(f"Owner lookup strategy failed: {e}")

            if first_user_id is None:
                logger.warning("No users found in system. First registered user will become owner.")
                return

            cur.execute(
                "UPDATE users SET is_owner = TRUE, is_admin = TRUE WHERE id = %s RETURNING username, email",
                (first_user_id,),
            )
            user_info = cur.fetchone()
            conn.commit()
            logger.info(
                f"Automatically promoted user ID {first_user_id} "
                f"({user_info[0] if user_info else ''}) to application owner"
            )
    except Exception as e:
        logger.error(f"Error in ensure_owner_exists: {e}")


# Content-Security-Policy for Flask responses (CFG-07b); omits upgrade-insecure-requests
# so plain-HTTP self-hosted deployments keep loading same-origin assets.
_CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "img-src 'self' data: blob: https://images.unsplash.com; "
    "font-src 'self' data: https://fonts.gstatic.com; "
    "connect-src 'self' https://api.github.com; "
    "frame-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'self'"
)


def create_app(config_name=None):
    """Create and configure an instance of the Flask application."""
    logging.basicConfig(level=logging.INFO)
    config_name = config_name or os.environ.get('FLASK_CONFIG', 'default')

    app = Flask(__name__)
    app.json.sort_keys = False
    app.json.compact = True
    app.wsgi_app = _ForwardedHeaderGuard(
        ProxyFix(app.wsgi_app, x_for=_proxy_fix_x_for(), x_proto=1, x_host=1, x_prefix=1)
    )

    @app.after_request
    def _set_security_headers(response):
        response.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
        response.headers.setdefault('Content-Security-Policy', _CONTENT_SECURITY_POLICY)
        response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
        response.headers.setdefault('X-Content-Type-Options', 'nosniff')
        return response

    from .config import config
    app.config.from_object(config[config_name])
    config[config_name].init_app(app)

    from .extensions import initialize_extensions
    initialize_extensions(app)

    with app.app_context():
        from .admin_routes import admin_bp
        from .auth_routes import auth_bp
        from .db_handler import db_cursor, get_db_connection, release_db_connection
        from .file_routes import file_bp
        from .notifications import init_scheduler
        from .oidc_handler import init_oidc_client, oidc_bp
        from .statistics_routes import statistics_bp
        from .tags_routes import tags_bp
        from .warranties_routes import warranties_bp

        for bp, prefix in (
            (auth_bp, '/api/auth'),
            (oidc_bp, '/api'),
            (warranties_bp, '/api'),
            (admin_bp, '/api/admin'),
            (statistics_bp, '/api'),
            (tags_bp, '/api'),
            (file_bp, '/api'),
        ):
            app.register_blueprint(bp, url_prefix=prefix)

        if os.environ.get('DISABLE_NGINX', 'false').lower() == 'true':
            frontend_dir = os.environ.get('FRONTEND_DIR', '/var/www/html')

            @app.route('/', defaults={'path': ''})
            @app.route('/<path:path>')
            def serve_frontend(path):
                if path.startswith('api/'):
                    return jsonify({'error': 'Not found'}), 404
                # Contain path inside frontend_dir BEFORE touching the filesystem so
                # dot-segments cannot probe arbitrary files via 404 vs 200 responses.
                safe_full = safe_join(frontend_dir, path) if path else None
                target = path if (safe_full and os.path.isfile(safe_full)) else 'index.html'
                lower = target.lower()
                if lower in _NO_STORE_HTML_FILES:
                    resp = send_from_directory(frontend_dir, target, max_age=0)
                    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
                    return resp
                if lower.endswith(('.html', '.js')) or lower == 'sw.js':
                    max_age = 0
                elif lower.startswith('locales/'):
                    max_age = 300
                else:
                    max_age = 604800
                return send_from_directory(frontend_dir, target, max_age=max_age)

        init_oidc_client(app, get_db_connection, release_db_connection)
        ensure_owner_exists()

        try:
            init_scheduler(app, get_db_connection, release_db_connection)
        except Exception as e:
            logger.error(f"Failed to initialize notification scheduler: {e}")

    @app.errorhandler(413)
    def request_entity_too_large(e):
        limit_mb = current_app.config.get('MAX_CONTENT_LENGTH', 0) // (1024 * 1024)
        return jsonify({"error": f"File too large. Maximum upload size is {limit_mb}MB."}), 413

    @app.route('/api/health', methods=['GET'])
    def health_check():
        """Unauthenticated DB-backed health check (issue #239)."""
        try:
            with db_cursor() as (cur, conn):
                cur.execute("SET LOCAL statement_timeout = '5s'")
                cur.execute("SELECT 1")
                cur.fetchone()
                conn.rollback()
            return jsonify({"status": "ok"}), 200
        except Exception as e:
            logger.warning(f"Health check failed: {e}")
            return jsonify({"status": "error"}), 503

    return app
