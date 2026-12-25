# backend/utils.py
"""Shared utility functions for the Warracker application."""
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
import ipaddress
import os
import smtplib
import socket
from urllib.parse import urlparse

ALLOWED_EXTENSIONS = frozenset({'pdf', 'png', 'jpg', 'jpeg', 'zip', 'rar', 'webp', 'gif'})

# Cloud instance metadata hostnames and link-local / IMDS IP ranges blocked on
# admin-configured outbound integrations while still permitting self-hosted LAN
# and Docker private networks (RFC 1918 / ULA).
_METADATA_HOSTNAMES = frozenset({
    'metadata.google.internal',
    'metadata.goog',
    'instance-data',
})
_METADATA_NETWORKS = (
    ipaddress.ip_network('169.254.0.0/16'),     # IPv4 link-local (AWS/GCP/Azure/DO IMDS)
    ipaddress.ip_network('100.100.100.200/32'), # Alibaba Cloud IMDS
    ipaddress.ip_network('fe80::/10'),          # IPv6 link-local
    ipaddress.ip_network('fd00:ec2::254/128'),  # AWS IPv6 IMDS
)
_IPV6_NAT64_WELL_KNOWN = ipaddress.ip_network('64:ff9b::/96')
_IPV6_NAT64_LOCAL_USE = ipaddress.ip_network('64:ff9b:1::/48')
_IPV6_SIIT_TRANSLATED = ipaddress.ip_network('::ffff:0:0:0/96')


def _is_metadata_or_link_local_ip(addr) -> bool:
    """Return True if an IP address targets link-local or cloud metadata ranges."""
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None and _is_metadata_or_link_local_ip(addr.ipv4_mapped):
            return True
        if addr.sixtofour is not None and _is_metadata_or_link_local_ip(addr.sixtofour):
            return True
        if addr.teredo is not None and any(_is_metadata_or_link_local_ip(v4) for v4 in addr.teredo):
            return True
        if addr in _IPV6_NAT64_WELL_KNOWN or addr in _IPV6_NAT64_LOCAL_USE or addr in _IPV6_SIIT_TRANSLATED:
            embedded = ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF)
            if _is_metadata_or_link_local_ip(embedded):
                return True
    return any(addr.version == net.version and addr in net for net in _METADATA_NETWORKS)


def is_blocked_metadata_host(hostname: str) -> bool:
    """Return True if a hostname or any of its resolved IPs targets cloud metadata / link-local."""
    host = (hostname or '').strip().rstrip('.').lower()
    if not host:
        return False
    if host in _METADATA_HOSTNAMES:
        return True
    try:
        return _is_metadata_or_link_local_ip(ipaddress.ip_address(host))
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    for _, _, _, _, sockaddr in infos:
        try:
            if _is_metadata_or_link_local_ip(ipaddress.ip_address(sockaddr[0])):
                return True
        except ValueError:
            continue
    return False


def validate_admin_http_url(raw_url, field_name='URL', *, allow_empty=True, check_metadata=True) -> str:
    """Validate an admin-configured HTTP(S) URL and optionally block metadata/link-local hosts."""
    text = ('' if raw_url is None else str(raw_url)).strip()
    if not text:
        if allow_empty:
            return ''
        raise ValueError(f"{field_name} is required.")
    if any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in text):
        raise ValueError(f"{field_name} contains invalid whitespace or control characters.")
    parsed = urlparse(text)
    if parsed.scheme.lower() not in ('http', 'https') or not parsed.hostname:
        raise ValueError(f"{field_name} must be a valid http:// or https:// URL.")
    if check_metadata and is_blocked_metadata_host(parsed.hostname):
        raise ValueError(f"{field_name} cannot target a link-local or cloud metadata address.")
    return text


def validate_apprise_url_safe(raw_url) -> str:
    """Reject Apprise URLs targeting file:// or link-local/cloud metadata addresses."""
    text = ('' if raw_url is None else str(raw_url)).strip()
    if not text:
        return ''
    parsed = urlparse(text)
    if parsed.scheme.lower() == 'file':
        raise ValueError("Apprise URL cannot use the file:// scheme.")
    if parsed.hostname and is_blocked_metadata_host(parsed.hostname):
        raise ValueError("Apprise URL cannot target a link-local or cloud metadata address.")
    return text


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