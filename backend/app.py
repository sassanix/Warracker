# backend/app.py
"""Warracker Flask application entry point."""
import logging
import os

from . import create_app, db_handler, notifications

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = create_app(os.getenv('FLASK_CONFIG') or 'default')

try:
    with app.app_context():
        notifications.init_scheduler(app, db_handler.get_db_connection, db_handler.release_db_connection)
except Exception as e:
    logger.error(f"Failed to initialize notification scheduler: {e}")

if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=5000)
