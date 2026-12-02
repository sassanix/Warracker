# backend/utils.py
"""Shared utility functions for the Warracker application."""
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
import os
import smtplib

ALLOWED_EXTENSIONS = frozenset({'pdf', 'png', 'jpg', 'jpeg', 'zip', 'rar', 'webp', 'gif'})


def get_smtp_from_address():
    """Resolve the sender From address for outgoing mail (issue #201)."""
    return (
        os.environ.get('SMTP_FROM_ADDRESS')
        or os.environ.get('SMTP_SENDER_EMAIL')
        or os.environ.get('SMTP_USERNAME')
        or 'notifications@warracker.com'
    )


def get_smtp_config():
    """Read SMTP connection settings from the environment."""
    password = os.environ.get('SMTP_PASSWORD') or ''
    password_file = os.environ.get('SMTP_PASSWORD_FILE')
    if password_file:
        with open(password_file, 'r') as fh:
            password = fh.read().strip()
    return (
        os.environ.get('SMTP_HOST', 'localhost'),
        int(os.environ.get('SMTP_PORT', 1025)),
        os.environ.get('SMTP_USERNAME'),
        password,
    )


def open_smtp_connection(*, starttls_default_on=True, timeout=10):
    """Open and optionally authenticate an SMTP connection."""
    host, port, username, password = get_smtp_config()
    if port == 465:
        server = smtplib.SMTP_SSL(host, port, timeout=timeout)
    else:
        server = smtplib.SMTP(host, port, timeout=timeout)
        tls_env = os.environ.get('SMTP_USE_TLS')
        if starttls_default_on:
            use_tls = (tls_env if tls_env is not None else 'true').lower() == 'true'
        else:
            tls_val = (tls_env or 'not_set').lower()
            use_tls = (tls_val != 'false') if port == 587 else (tls_val == 'true')
        if use_tls:
            server.starttls()
    if username and password:
        server.login(username, password)
    return server, username


def send_html_email(recipient, subject, html_content):
    """Send a single HTML email via the configured SMTP server."""
    sender = get_smtp_from_address()
    msg = MIMEMultipart('alternative')
    msg['Subject'] = subject
    msg['From'] = sender
    msg['To'] = recipient
    msg.attach(MIMEText(html_content, 'html'))
    server, _ = open_smtp_connection(starttls_default_on=True)
    server.sendmail(sender, recipient, msg.as_string())
    server.quit()


def allowed_file(filename):
    """Check if the file extension is allowed."""
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


def format_display_name(first_name, last_name, username, fallback='Unknown User'):
    """Format a user's display name from first/last name or username."""
    first = (first_name or '').strip()
    last = (last_name or '').strip()
    if first and last:
        return f"{first} {last}"
    return first or (username or '').strip() or fallback