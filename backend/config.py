# backend/config.py
import base64
from datetime import timedelta
import logging
import os
from urllib.parse import unquote, urlparse

logger = logging.getLogger(__name__)


def _secret_key_file_paths():
    """Candidate locations for the persisted generated SECRET_KEY, best first (CFG-02)."""
    override = os.environ.get('SECRET_KEY_FILE')
    if override:
        return [override]
    upload_folder = os.environ.get('UPLOAD_FOLDER', '/data/uploads')
    return [os.path.join(upload_folder, '.secret_key'), 'secret_key']


def _write_secret_file(path, secret):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, 'w') as fh:
        fh.write(secret)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _migrate_secret_key_file(source, target):
    """Copy a legacy key file to the persisted volume location, best effort."""
    if source == target or os.path.exists(target):
        return
    try:
        with open(source, 'r') as fh:
            secret = fh.read().strip()
        if secret:
            _write_secret_file(target, secret)
            logger.info(f"Migrated SECRET_KEY file from {source} to {target}")
    except OSError:
        pass


def get_try_create_secret():
    secret = os.environ.get('SECRET_KEY')
    if secret:
        return secret
    paths = _secret_key_file_paths()
    for path in paths:
        if os.path.exists(path):
            try:
                with open(path, 'r') as fh:
                    secret = fh.read().strip()
                if secret:
                    _migrate_secret_key_file(path, paths[0])
                    return secret
            except OSError:
                continue
    # Generate and persist; fail closed if no location is writable (CFG-03).
    secret = base64.b64encode(os.urandom(32)).decode('ascii')
    for path in paths:
        try:
            _write_secret_file(path, secret)
            logger.info(f"Generated new SECRET_KEY and saved to {path}")
            return secret
        except OSError:
            continue
    raise RuntimeError(
        "Could not persist a generated SECRET_KEY: none of the key file "
        f"locations ({', '.join(paths)}) is writable. Set the SECRET_KEY "
        "environment variable or make one of those locations writable."
    )


def _positive_env_number(name, default, cast, unit=''):
    raw = os.environ.get(name, '').strip()
    if not raw:
        return default
    try:
        value = cast(raw)
    except ValueError:
        logger.warning(f"{name}={raw!r} was not a valid number, defaulting to {default}{unit}.")
        return default
    if value != value or value in (float('inf'), float('-inf')) or value <= 0:
        logger.warning(f"{name}={raw!r} must be positive and finite, defaulting to {default}{unit}.")
        return default
    return value


class Config:
    """Base configuration class."""

    SECRET_KEY = get_try_create_secret()
    JWT_EXPIRATION_DELTA = timedelta(hours=int(os.environ.get('JWT_EXPIRATION_HOURS', '24')))

    DB_HOST = os.environ.get('DB_HOST', 'warrackerdb')
    DB_NAME = os.environ.get('DB_NAME', 'warranty_db')
    DB_USER = os.environ.get('DB_USER')
    DB_PASSWORD = os.environ.get('DB_PASSWORD')
    DB_ADMIN_USER = os.environ.get('DB_ADMIN_USER')
    DB_ADMIN_PASSWORD = os.environ.get('DB_ADMIN_PASSWORD')

    UPLOAD_FOLDER = os.environ.get('UPLOAD_FOLDER', '/data/uploads')
    DEFAULT_MAX_UPLOAD_MB = 32
    DEFAULT_PHOTO_FETCH_TIMEOUT_SECONDS = 60

    EMAIL_CHANGE_TOKEN_EXPIRATION_HOURS = 24
    EMAIL_CHANGE_VERIFICATION_ENDPOINT = '/verify-email-change.html'

    JSON_SORT_KEYS = False
    JSONIFY_PRETTYPRINT_REGULAR = False
    SEND_FILE_MAX_AGE_DEFAULT = 31536000
    PROPAGATE_EXCEPTIONS = False

    SESSION_COOKIE_SECURE = False
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    PERMANENT_SESSION_LIFETIME = 3600

    MAX_COOKIE_SIZE = 4093
    USE_X_SENDFILE = False

    REQUIRED_DB_VARS = ('DB_USER', 'DB_PASSWORD')
    OPTIONAL_DB_ADMIN_VARS = ('DB_ADMIN_USER', 'DB_ADMIN_PASSWORD')
    DB_VARS = REQUIRED_DB_VARS + OPTIONAL_DB_ADMIN_VARS

    @staticmethod
    def _get_max_upload_mb():
        max_upload_mb = _positive_env_number('MAX_UPLOAD_MB', Config.DEFAULT_MAX_UPLOAD_MB, int, 'MB')
        logger.info(f"Max upload file size set to: {max_upload_mb}MB")
        return max_upload_mb

    @staticmethod
    def _get_photo_fetch_timeout_seconds():
        return _positive_env_number(
            'PHOTO_FETCH_TIMEOUT_SECONDS', Config.DEFAULT_PHOTO_FETCH_TIMEOUT_SECONDS, float, 's'
        )

    @staticmethod
    def _missing_db_vars(app):
        """Return required database credential variables with no value."""
        if app.config.get('TESTING'):
            return []

        values = {var: app.config.get(var) for var in Config.DB_VARS}
        database_url = os.environ.get('DATABASE_URL')
        if database_url:
            parsed = urlparse(database_url)
            if parsed.username and not values['DB_USER']:
                values['DB_USER'] = unquote(parsed.username)
            if parsed.password and not values['DB_PASSWORD']:
                values['DB_PASSWORD'] = unquote(parsed.password)

        missing = [var for var in Config.REQUIRED_DB_VARS if not values[var]]
        if bool(values['DB_ADMIN_USER']) != bool(values['DB_ADMIN_PASSWORD']):
            missing.append('DB_ADMIN_USER' if not values['DB_ADMIN_USER'] else 'DB_ADMIN_PASSWORD')
        return missing

    @staticmethod
    def _validate_db_vars(app):
        missing_vars = Config._missing_db_vars(app)
        if missing_vars:
            raise RuntimeError(
                "Missing required database environment variables: "
                + ', '.join(missing_vars)
                + ". Set DB_USER and DB_PASSWORD (or DATABASE_URL with credentials) in your "
                "environment or .env file. DB_ADMIN_USER and DB_ADMIN_PASSWORD are optional, "
                "but must be set together if used."
            )

    @staticmethod
    def _upgrade_session_cookie_secure(app):
        """Emit the session cookie with Secure when the deployment serves HTTPS (CFG-01c)."""
        if app.config.get('SESSION_COOKIE_SECURE'):
            return
        base_url = os.environ.get('FRONTEND_URL') or os.environ.get('APP_BASE_URL') or ''
        if urlparse(base_url).scheme == 'https':
            app.config['SESSION_COOKIE_SECURE'] = True
            logger.info("Session cookie Secure flag enabled (deployment URL uses https).")

    @classmethod
    def init_app(cls, app):
        """Initialize configuration-specific settings."""
        Config._validate_db_vars(app)
        Config._upgrade_session_cookie_secure(app)

        if not os.path.exists(Config.UPLOAD_FOLDER):
            try:
                os.makedirs(Config.UPLOAD_FOLDER)
                logger.info(f"Created upload folder at {Config.UPLOAD_FOLDER}")
            except Exception as e:
                logger.error(f"Failed to create upload folder at {Config.UPLOAD_FOLDER}: {e}")

        app.config['MAX_CONTENT_LENGTH'] = Config._get_max_upload_mb() * 1024 * 1024
        app.config['PHOTO_FETCH_TIMEOUT_SECONDS'] = Config._get_photo_fetch_timeout_seconds()
        logger.info(f"{cls.__name__} initialized successfully")


class DefaultConfig(Config):
    DEBUG = False


class DevelopmentConfig(Config):
    DEBUG = True


class ProductionConfig(Config):
    DEBUG = False
    SESSION_COOKIE_SECURE = True


class TestingConfig(Config):
    TESTING = True
    DEBUG = True
    PROPAGATE_EXCEPTIONS = True
    DB_HOST = 'localhost'
    DB_NAME = 'warranty_test'


config = {
    'development': DevelopmentConfig,
    'production': ProductionConfig,
    'testing': TestingConfig,
    'default': DefaultConfig,
}