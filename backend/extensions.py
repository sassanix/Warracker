# backend/extensions.py
import logging
import os
from authlib.integrations.flask_client import OAuth
from flask_bcrypt import Bcrypt
from flask_cors import CORS

logger = logging.getLogger(__name__)

oauth = OAuth()
cors = CORS()
bcrypt = Bcrypt()
db_pool = None


def cors_settings():
    """CORS origins and credential support (AUTH-14).

    Credentials are honored only for origins listed in CORS_ALLOWED_ORIGINS.
    When unset, emit a literal wildcard origin with supports_credentials=False.
    """
    origins = [o.strip() for o in os.environ.get('CORS_ALLOWED_ORIGINS', '').split(',') if o.strip()]
    return (origins, True) if origins else ('*', False)


def initialize_extensions(app):
    """Initialize Flask extensions, DB connection pool, and Apprise handler."""
    global db_pool
    oauth.init_app(app)
    origins, supports_credentials = cors_settings()
    cors.init_app(app, origins=origins, supports_credentials=supports_credentials, send_wildcard=(origins == '*'))
    bcrypt.init_app(app)

    from .db_handler import init_db_pool
    db_pool = init_db_pool()

    try:
        from .apprise_handler import apprise_handler
        app.config['APPRISE_HANDLER'] = apprise_handler
        app.config['APPRISE_AVAILABLE'] = True
    except ImportError as e:
        app.config['APPRISE_HANDLER'] = None
        app.config['APPRISE_AVAILABLE'] = False
        logger.warning(f"Apprise not available: {e}. Notification features will be disabled.")

    logger.info("All extensions initialized successfully")