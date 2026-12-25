# backend/warranties_routes.py
from flask import Blueprint, request, jsonify, current_app, send_file, send_from_directory
from werkzeug.utils import secure_filename
from datetime import UTC, datetime, date, timedelta
from decimal import Decimal
import calendar
import glob
import inspect
import math
import os
import re
import json
import csv
import io
import shutil
import subprocess
import tempfile
import time
import zipfile
import zlib
from dateutil.relativedelta import relativedelta


def _add_warranty_duration(purchase_date, years=0, months=0, days=0):
    """Fast calendar addition matching dateutil.relativedelta(years, months, days)."""
    total_months = (purchase_date.month - 1) + years * 12 + months
    target_year = purchase_date.year + total_months // 12
    target_month = (total_months % 12) + 1
    max_day = calendar.monthrange(target_year, target_month)[1]
    result = date(target_year, target_month, min(purchase_date.day, max_day))
    if days:
        result = result + timedelta(days=days)
    return result

# CSV-04: explicit allow-list of unambiguous date formats. The CSV
# importer and the claim endpoints used to accept anything dateutil
# would parse, so "03/04/2024" silently became March 4 (month-first).
# Only ISO dates and named-month dates are accepted; anything else is
# rejected with a clear error naming the accepted formats.
CSV_DATE_FORMATS = (
    '%Y-%m-%d',   # 2024-03-15
    '%d %b %Y',   # 15 Mar 2024
    '%d %B %Y',   # 15 March 2024
    '%b %d, %Y',  # Mar 15, 2024
    '%B %d, %Y',  # March 15, 2024
    '%d %b, %Y',  # 15 Mar, 2024
    '%d %B, %Y',  # 15 March, 2024
    '%b %d %Y',   # Mar 15 2024
    '%B %d %Y',   # March 15 2024
)


def parse_unambiguous_date(value):
    """Parse a date from the explicit allow-list (CSV-04).

    Accepts ISO YYYY-MM-DD and the named-month forms in
    CSV_DATE_FORMATS. A date object or datetime passes through
    unchanged (as a date). Anything else, including ambiguous numeric
    dates such as 03/04/2024, raises ValueError with a message naming
    the accepted formats.
    """
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not value.strip():
        raise ValueError(
            "Use YYYY-MM-DD or a named month, such as 15 Mar 2024 or "
            "March 15, 2024.")
    text = value.strip()
    # Fast path for standard ISO YYYY-MM-DD (avoids strptime overhead on bulk CSV imports)
    if len(text) == 10 and text[4] == '-' and text[7] == '-':
        try:
            return date.fromisoformat(text)
        except ValueError:
            pass
    for fmt in CSV_DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ValueError(
        f"Date '{text}' is ambiguous or unsupported. Use YYYY-MM-DD or "
        "a named month, such as 15 Mar 2024 or March 15, 2024.")
import mimetypes
from flask import Response
import uuid
import socket
import threading
import time
import ipaddress
import urllib.parse
import requests
from psycopg2.extras import execute_values
from werkzeug.exceptions import RequestEntityTooLarge

from zoneinfo import available_timezones

# Use relative imports for project modules
try:
    from .db_handler import get_db_connection, release_db_connection, check_global_view_access
    from .auth_utils import token_required, admin_required
    from .paperless_handler import get_paperless_handler
    from .paperless_access import user_can_link_paperless_document, record_paperless_document_owner
    from .utils import allowed_file
    from .invoice_ocr import parse_invoice_text
    from .rate_limit import _AttemptTracker
    from .warranty_single_export import (
        build_qr_png,
        build_single_csv,
        build_single_pdf,
        build_single_xlsx,
        write_single_zip,
        warranty_deep_link,
    )
    from .import_merge import (
        build_merged_fields,
        compute_differing_fields,
        match_existing_warranty,
        normalize_warranty_snapshot,
        parse_default_duplicate_action,
        parse_resolutions_payload,
    )
except ImportError:
    # Fallback for development environment
    from db_handler import get_db_connection, release_db_connection, check_global_view_access
    from auth_utils import token_required, admin_required
    from paperless_handler import get_paperless_handler
    from paperless_access import user_can_link_paperless_document, record_paperless_document_owner
    from utils import allowed_file
    from invoice_ocr import parse_invoice_text
    from rate_limit import _AttemptTracker
    from warranty_single_export import (
        build_qr_png,
        build_single_csv,
        build_single_pdf,
        build_single_xlsx,
        write_single_zip,
        warranty_deep_link,
    )
    from import_merge import (
        build_merged_fields,
        compute_differing_fields,
        match_existing_warranty,
        normalize_warranty_snapshot,
        parse_default_duplicate_action,
        parse_resolutions_payload,
    )

import logging
logger = logging.getLogger(__name__)

warranties_bp = Blueprint('warranties_bp', __name__)

# Precomputed currency lookup maps (avoid rebuilding on every CSV row / warranty write)
symbol_to_currency_map = {
    '$': 'USD', '€': 'EUR', '£': 'GBP', '¥': 'JPY',
    '₹': 'INR', '₩': 'KRW', 'CHF': 'CHF', 'C$': 'CAD',
    'A$': 'AUD', 'kr': 'SEK', 'zł': 'PLN', 'Kč': 'CZK',
    'Ft': 'HUF', '₽': 'RUB', 'R$': 'BRL', '₦': 'NGN',
    '₪': 'ILS', '₺': 'TRY', '₨': 'PKR', '৳': 'BDT',
    '฿': 'THB', '₫': 'VND', 'RM': 'MYR', 'S$': 'SGD',
    'Rp': 'IDR', '₱': 'PHP', 'NT$': 'TWD', 'HK$': 'HKD',
    '₮': 'MNT', '₸': 'KZT', '₼': 'AZN', '₾': 'GEL',
    '₴': 'UAH', 'NZ$': 'NZD', 'лв': 'BGN', 'lei': 'RON',
    'kn': 'HRK', 'S/': 'PEN', 'Bs': 'VES', 'R': 'ZAR',
    'KSh': 'KES', '₵': 'GHS', 'DH': 'MAD', 'DT': 'TND',
    'AED': 'AED', 'SR': 'SAR', 'QR': 'QAR', 'KD': 'KWD',
    'BD': 'BHD', 'OR': 'OMR', 'JD': 'JOD', 'LL': 'LBP',
    '﷼': 'IRR', 'Nu': 'BTN', '₭': 'LAK', '៛': 'KHR',
    'MOP': 'MOP', 'soʻm': 'UZS', 'SM': 'TJS', 'с': 'KGS',
    'T': 'TMT', '؋': 'AFN', '֏': 'AMD', 'Br': 'BYN',
    'дин': 'RSD', 'ден': 'MKD', 'KM': 'BAM', 'FJ$': 'FJD',
    'SI$': 'SBD', 'T$': 'TOP', 'VT': 'VUV', 'WS$': 'WST',
    '₣': 'XPF',
}

_VALID_CURRENCIES = frozenset((
    'USD','EUR','GBP','JPY','CNY','INR','KRW','CHF','CAD','AUD',
    'SEK','NOK','DKK','PLN','CZK','HUF','BGN','RON','HRK','RUB',
    'BRL','MXN','ARS','CLP','COP','PEN','VES','ZAR','EGP','NGN',
    'KES','GHS','MAD','TND','AED','SAR','QAR','KWD','BHD','OMR',
    'JOD','LBP','ILS','TRY','IRR','PKR','BDT','LKR','NPR','BTN',
    'MMK','THB','VND','LAK','KHR','MYR','SGD','IDR','PHP','TWD',
    'HKD','MOP','KPW','MNT','KZT','UZS','KGS','TMT','AFN','AMD',
    'AZN','GEL','MDL','UAH','BYN','RSD','MKD','ALL','BAM','ISK',
    'FJD','PGK','SBD','TOP','VUV','WST','XPF','NZD',
))

# Cached static JSON responses (populated lazily on first request)
_TIMEZONES_JSON_CACHE = None
_CURRENCIES_JSON_CACHE = None
_LOCALES_JSON_CACHE = None

# Columns that can reference a locally stored file, for the FILE-06
# shared-path check. Every stored value is a relative 'uploads/<name>'
# path. Table and column names come only from this constant, never
# from input, so interpolating them into the check queries is safe.
_FILE_REFERENCE_COLUMNS = (
    ('warranties', 'invoice_path'),
    ('warranties', 'manual_path'),
    ('warranties', 'other_document_path'),
    ('warranties', 'product_photo_path'),
    ('claim_documents', 'file_path'),
)


def _stored_file_disk_path(stored_path):
    """Disk location of a DB-stored file path, or None if it is not a
    local relative path. FILE-05: derived from the configured
    UPLOAD_FOLDER, never the hard-coded /data prefix the delete sites
    used to join, so non-default deployments actually delete bytes."""
    if not stored_path or os.path.isabs(stored_path):
        return None
    name = stored_path[8:] if stored_path.startswith('uploads/') else stored_path
    if not name or '..' in name.split('/'):
        return None
    return os.path.join(current_app.config['UPLOAD_FOLDER'], name)


def _delete_stored_file(cur, stored_path, exclude=None):
    """Remove a stored file's bytes unless another row still needs them.

    FILE-06: two rows can share one stored path (legacy or restored
    data), and deleting the bytes for one orphaned the other. `exclude`
    names the single (table, column, row id) being cleared, which does
    not count as a live reference; when the owning row was already
    deleted, pass no exclusion and the check runs against what remains.
    Best effort, matching the existing delete behavior: a failed
    reference check keeps the file, and removal failures are logged,
    never raised.
    """
    disk_path = _stored_file_disk_path(stored_path)
    if disk_path is None:
        logger.warning(f"Not deleting unresolvable stored file path: {stored_path!r}")
        return
    try:
        # Consolidate all 5 reference column checks into a single short-circuiting EXISTS query
        exists_clauses = []
        params = []
        for table, column in _FILE_REFERENCE_COLUMNS:
            if exclude and (table, column) == (exclude[0], exclude[1]):
                exists_clauses.append(f"EXISTS (SELECT 1 FROM {table} WHERE {column} = %s AND id != %s)")
                params.extend((stored_path, exclude[2]))
            else:
                exists_clauses.append(f"EXISTS (SELECT 1 FROM {table} WHERE {column} = %s)")
                params.append(stored_path)
        cur.execute("SELECT " + " OR ".join(exists_clauses), params)
        row = cur.fetchone()
        if row and row[0]:
            logger.info(f"Keeping shared stored file: {stored_path} (still referenced)")
            return
    except Exception as e:
        logger.error(f"Reference check failed for stored file {stored_path}: {e}")
        return
    try:
        if os.path.exists(disk_path):
            os.remove(disk_path)
            logger.info(f"Deleted stored file: {disk_path}")
    except OSError as e:
        logger.error(f"Error deleting stored file {disk_path}: {e}")


def _delete_stored_files(cur, stored_paths):
    """Batch-delete multiple stored files after checking references in 1 single query.

    Used when deleting warranties, claims, or user accounts so N files execute
    1 UNION query across indexed columns instead of 5*N separate queries.
    """
    if not stored_paths:
        return
    candidates = {}
    for stored_path in stored_paths:
        if not stored_path or stored_path in candidates:
            continue
        disk_path = _stored_file_disk_path(stored_path)
        if disk_path is None:
            logger.warning(f"Not deleting unresolvable stored file path: {stored_path!r}")
            continue
        candidates[stored_path] = disk_path

    if not candidates:
        return

    path_list = list(candidates.keys())
    try:
        union_sql = " UNION ".join(
            f"SELECT {column} FROM {table} WHERE {column} = ANY(%s)"
            for table, column in _FILE_REFERENCE_COLUMNS
        )
        cur.execute(union_sql, [path_list] * len(_FILE_REFERENCE_COLUMNS))
        still_referenced = {row[0] for row in cur.fetchall()}
    except Exception as e:
        logger.error(f"Batched reference check failed for {len(path_list)} stored files: {e}")
        return

    for stored_path, disk_path in candidates.items():
        if stored_path in still_referenced:
            logger.info(f"Keeping shared stored file: {stored_path} (still referenced)")
            continue
        try:
            if os.path.exists(disk_path):
                os.remove(disk_path)
                logger.info(f"Deleted stored file: {disk_path}")
        except OSError as e:
            logger.error(f"Error deleting stored file {disk_path}: {e}")


def unique_upload_filename(original_name, infix=""):
    """Build a collision-proof stored filename.

    The old scheme used a second-resolution timestamp only, so two uploads of
    the same filename within one second overwrote each other. A random suffix
    closes that window.
    """
    safe = secure_filename(original_name)
    stamp = datetime.now().strftime('%Y%m%d%H%M%S')
    return f"{stamp}_{uuid.uuid4().hex[:8]}_{infix}{safe}"

# NAT64 well-known prefix (RFC 6052), NAT64 local-use prefix (RFC 8215),
# and SIIT IPv4-translated prefix (RFC 2765): the low 32 bits embed an IPv4
# address and Python's ipaddress.is_global reports True for them.
_NAT64_WELL_KNOWN_PREFIX = ipaddress.ip_network('64:ff9b::/96')
_NAT64_LOCAL_USE_PREFIX = ipaddress.ip_network('64:ff9b:1::/48')
_IPV4_TRANSLATED_PREFIX = ipaddress.ip_network('::ffff:0:0:0/96')


def _is_strictly_public_unicast(addr):
    """True only for globally routable unicast addresses (never private,
    loopback, link-local, multicast, reserved, or unspecified)."""
    return (
        addr.is_global
        and not addr.is_private
        and not addr.is_loopback
        and not addr.is_link_local
        and not addr.is_multicast
        and not addr.is_reserved
        and not addr.is_unspecified
    )


def _ip_address_is_public(addr):
    """True when an address is a genuine public unicast destination (SSRF-02).

    ipaddress.is_global alone is not enough: it reports True for the NAT64
    prefix (64:ff9b::/96), SIIT IPv4-translated addresses (::ffff:0:0:0/96),
    and multicast ranges (224.0.0.0/4, ff00::/8). Translation prefixes are
    rejected wholesale, and IPv4-mapped / 6to4 / Teredo wrappers must pass
    the strict public-unicast check on both the wrapper and embedded IPv4.
    """
    if addr.version == 6:
        if (
            addr in _NAT64_WELL_KNOWN_PREFIX
            or addr in _NAT64_LOCAL_USE_PREFIX
            or addr in _IPV4_TRANSLATED_PREFIX
        ):
            return False
        mapped = addr.ipv4_mapped
        if mapped is not None:
            return _is_strictly_public_unicast(mapped)
        sixtofour = addr.sixtofour
        if sixtofour is not None:
            return _is_strictly_public_unicast(addr) and _is_strictly_public_unicast(sixtofour)
        teredo = addr.teredo
        if teredo is not None:
            return (
                _is_strictly_public_unicast(addr)
                and _is_strictly_public_unicast(teredo[0])
                and _is_strictly_public_unicast(teredo[1])
            )
    return _is_strictly_public_unicast(addr)


def _validate_http_url(raw_url, field_label="URL"):
    """Validate and normalize an optional user-supplied web URL (M-01).

    Empty/None values pass through unchanged. Control characters and
    non-HTTP(S) schemes (javascript:, data:, vbscript:, file:, ftp:, etc.)
    are rejected with ValueError. Bare hostnames without a scheme (e.g.
    'example.com/item') are normalized to 'https://...' so existing user
    entry habits continue to work without surprises.
    """
    if raw_url is None:
        return None
    if not isinstance(raw_url, str):
        raise ValueError(f"{field_label} must be a valid http:// or https:// URL")
    trimmed = raw_url.strip()
    if not trimmed:
        return ''
    if any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in trimmed):
        raise ValueError(f"{field_label} contains invalid control characters")
    parsed = urllib.parse.urlparse(trimmed)
    if parsed.scheme:
        if parsed.scheme.lower() not in ('http', 'https') or not parsed.netloc:
            raise ValueError(f"{field_label} must use an http:// or https:// URL")
        return trimmed
    # Reject protocol-relative or ambiguous colon-before-slash strings
    # (e.g. '//evil.com' or 'javascript:alert(1)' obfuscations).
    first_part = trimmed.split('/', 1)[0]
    if trimmed.startswith('//') or ':' in first_part:
        raise ValueError(f"{field_label} must use an http:// or https:// URL")
    candidate = f"https://{trimmed}"
    parsed_candidate = urllib.parse.urlparse(candidate)
    host = parsed_candidate.hostname or ''
    if not parsed_candidate.netloc or ('.' not in host and host.lower() != 'localhost'):
        raise ValueError(f"{field_label} must use an http:// or https:// URL")
    return candidate


class _PhotoHostRejectedError(Exception):
    """A photo URL host failed SSRF validation inside the transport
    adapter. Deliberately not a ValueError: requests converts a
    ValueError raised while building pool keys into InvalidURL,
    which would change the user-facing error message, so the fetch
    loop catches this type and raises the usual ValueError itself."""


class _PinnedPhotoAdapter(requests.adapters.HTTPAdapter):
    """Transport adapter for the product-photo fetch (SSRF-01).

    The old guard resolved the hostname, checked the addresses, and
    then let requests resolve the hostname again at connect time, so
    a DNS answer that changed between the two lookups could steer
    the connection to an address the guard never saw. This adapter
    resolves each hop hostname exactly once with socket.getaddrinfo,
    requires every returned address to be public (unless the
    deployment sets ALLOW_PRIVATE_PHOTO_URLS), and connects to the
    first public address. The validated address is the connected
    address. There is no failover: a failed connect is a fetch
    failure, never a fresh lookup.
    """

    def __init__(self, allow_private=False, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._allow_private = allow_private

    def _resolve_and_pin(self, hostname):
        """One resolve-validate-pin cycle for a hop hostname.
        Returns the IP string to connect to.

        Every returned address is validated against the public-address
        guard so a mixed public/private answer is always rejected. When
        a dual-stack host returns both IPv6 and IPv4 addresses, prefer
        IPv4 so standard IPv4-only Docker containers do not fail with
        ENETUNREACH on an unreachable AAAA record, while IPv6-only hosts
        still connect via their validated IPv6 address.
        """
        try:
            infos = socket.getaddrinfo(hostname, None)
        except Exception:
            raise _PhotoHostRejectedError(hostname)
        if not infos:
            raise _PhotoHostRejectedError(hostname)
        first_any = None
        first_ipv4 = None
        for info in infos:
            try:
                addr = ipaddress.ip_address(info[4][0])
            except ValueError:
                raise _PhotoHostRejectedError(hostname)
            if not self._allow_private and not _ip_address_is_public(addr):
                raise _PhotoHostRejectedError(hostname)
            if first_any is None:
                first_any = info[4][0]
            if first_ipv4 is None and addr.version == 4:
                first_ipv4 = info[4][0]
        return first_ipv4 or first_any

    def build_connection_pool_key_attributes(self, request, verify,
                                             cert=None):
        parsed = urllib.parse.urlparse(request.url)
        hostname = parsed.hostname
        if not hostname:
            raise _PhotoHostRejectedError(hostname)
        pinned = self._resolve_and_pin(hostname)
        host_params, pool_kwargs = super().build_connection_pool_key_attributes(
            request, verify, cert)
        host_params["host"] = pinned
        if parsed.scheme == "https":
            # The pool is keyed by the pinned IP, so without these the
            # connection would present the IP as SNI and verify the
            # certificate against it. The pool key also carries both
            # values, so two hostnames pinned to one IP never share a
            # pool.
            pool_kwargs["server_hostname"] = hostname
            pool_kwargs["assert_hostname"] = hostname
        return host_params, pool_kwargs

    def add_headers(self, request, **kwargs):
        parsed = urllib.parse.urlparse(request.url)
        hostname = parsed.hostname
        if hostname:
            host = hostname
            if ":" in host and not host.startswith("["):
                host = f"[{host}]"
            port = parsed.port
            default = {"http": 80, "https": 443}.get(parsed.scheme)
            if port is not None and port != default:
                host = f"{host}:{port}"
            request.headers["Host"] = host


def _detect_image_extension(data):
    """Magic-byte image sniffing (the upload path checks extensions only;
    a fetched file has no trustworthy name, so check the content)."""
    if data[:8] == b'\x89PNG\r\n\x1a\n':
        return '.png'
    if data[:3] == b'\xff\xd8\xff':
        return '.jpg'
    if data[:6] in (b'GIF87a', b'GIF89a'):
        return '.gif'
    if len(data) >= 12 and data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return '.webp'
    return None

def _interrupt_photo_fetch(resp):
    """Interrupt a blocked streamed read (SSRF-03). Closing the response
    does not wake a thread blocked in recv, and the pooled connection's
    sock is already detached by the time the response streams, so the
    socket is reached through the response's read buffer
    (raw._fp.fp.raw._sock). Shutting it down makes the blocked read
    return, so the deadline check fires. Best effort: any failure
    leaves the per-chunk deadline check and the per-read timeout as
    the backstop."""
    try:
        sock = resp.raw._fp.fp.raw._sock
        if sock is not None:
            sock.shutdown(socket.SHUT_RDWR)
    except Exception:
        pass
    try:
        resp.close()
    except Exception:
        pass


def download_product_photo(url):
    """Fetch an image from a user-supplied URL for use as a product photo.
    Returns (bytes, extension). Raises ValueError with a user-facing message."""
    current = (url or '').strip()
    if not current:
        raise ValueError("Photo URL is empty.")
    max_bytes = current_app.config.get('MAX_CONTENT_LENGTH') or 32 * 1024 * 1024
    # SSRF-03: one total deadline for the whole fetch, redirects and body
    # reads included. The per-read timeout alone let a server dripping
    # one chunk every few seconds hold a fetch open indefinitely.
    total_timeout = current_app.config.get('PHOTO_FETCH_TIMEOUT_SECONDS') or 60
    deadline = time.monotonic() + total_timeout
    # One session for the whole fetch (redirect hops included), with the
    # pinning adapter mounted. The session is fresh per fetch, so no
    # pool is ever shared with another fetch or hostname.
    session = requests.Session()
    # Never route the fetch through an environment proxy: a proxy
    # would resolve the hostname itself, which is a second DNS lookup
    # the pinning exists to prevent.
    session.trust_env = False
    adapter = _PinnedPhotoAdapter(
        allow_private=bool(current_app.config.get('ALLOW_PRIVATE_PHOTO_URLS')))
    session.mount('http://', adapter)
    session.mount('https://', adapter)
    try:
        for _ in range(4):
            parsed = urllib.parse.urlparse(current)
            if parsed.scheme not in ('http', 'https') or not parsed.hostname:
                raise ValueError("Photo URL must be a valid http(s) URL.")
            if time.monotonic() >= deadline:
                raise ValueError("Timed out fetching the photo URL.")
            try:
                resp = session.get(current, timeout=min(10, deadline - time.monotonic()),
                                   stream=True, allow_redirects=False,
                                   headers={'User-Agent': 'Warracker photo fetch'})
            except _PhotoHostRejectedError:
                raise ValueError("Photo URL must point to a public address.")
            except requests.RequestException:
                raise ValueError("Could not fetch the photo URL.")
            if resp.status_code in (301, 302, 303, 307, 308):
                location = resp.headers.get('Location')
                resp.close()
                if not location:
                    raise ValueError("Could not fetch the photo URL.")
                current = urllib.parse.urljoin(current, location)
                continue
            if resp.status_code != 200:
                resp.close()
                raise ValueError("Could not fetch the photo URL.")
            buf = bytearray()
            # A per-chunk deadline check alone does not bound a slow drip:
            # a read for a full chunk blocks until the chunk fills or the
            # connection closes, so the check may never run. A timer shuts
            # the socket down at the deadline, which unblocks the read;
            # the post-loop check then turns a shutdown-caused end of
            # stream into the timeout error instead of accepting bytes
            # that arrived after the deadline.
            timer = threading.Timer(
                max(0.0, deadline - time.monotonic()),
                _interrupt_photo_fetch, args=(resp,))
            timer.daemon = True
            timer.start()
            try:
                for chunk in resp.iter_content(chunk_size=65536):
                    if time.monotonic() >= deadline:
                        raise ValueError("Timed out fetching the photo URL.")
                    if len(buf) + len(chunk) > max_bytes:
                        raise ValueError("Photo URL file is too large.")
                    buf.extend(chunk)
            except requests.RequestException:
                if time.monotonic() >= deadline:
                    raise ValueError("Timed out fetching the photo URL.")
                raise ValueError("Could not fetch the photo URL.")
            finally:
                timer.cancel()
                resp.close()
            if time.monotonic() >= deadline:
                raise ValueError("Timed out fetching the photo URL.")
            ext = _detect_image_extension(buf)
            if not ext:
                raise ValueError("Product photo must be an image file (PNG, JPG, JPEG, WEBP, GIF)")
            return bytes(buf), ext
        raise ValueError("Too many redirects fetching the photo URL.")
    finally:
        session.close()

# Map of currency symbols to ISO codes (mirrors frontend js/lib/currency.js).
# Used to resolve a user's preferred currency symbol to a code for new warranties.
SYMBOL_TO_CURRENCY_CODE = {
    '$': 'USD', '€': 'EUR', '£': 'GBP', '¥': 'JPY',
    '₹': 'INR', '₩': 'KRW', 'CHF': 'CHF', 'C$': 'CAD',
    'A$': 'AUD', 'kr': 'SEK', 'zł': 'PLN', 'Kč': 'CZK',
    'Ft': 'HUF', '₽': 'RUB', 'R$': 'BRL', '₪': 'ILS',
    '₺': 'TRY', 'NZ$': 'NZD', 'лв': 'BGN', 'lei': 'RON',
    'kn': 'HRK', 'S/': 'PEN', 'Bs': 'VES', 'R': 'ZAR',
    '₦': 'NGN', 'KSh': 'KES', '₵': 'GHS', 'DH': 'MAD',
    'DT': 'TND', 'AED': 'AED', 'SR': 'SAR', 'QR': 'QAR',
    'KD': 'KWD', 'BD': 'BHD', 'OR': 'OMR', 'JD': 'JOD',
    'LL': 'LBP', '﷼': 'IRR', '₨': 'PKR', '৳': 'BDT',
    'Nu': 'BTN', '฿': 'THB', '₫': 'VND', '₭': 'LAK',
    '៛': 'KHR', 'RM': 'MYR', 'S$': 'SGD', 'Rp': 'IDR',
    '₱': 'PHP', 'NT$': 'TWD', 'HK$': 'HKD', 'MOP': 'MOP',
    '₮': 'MNT', '₸': 'KZT', 'soʻm': 'UZS', 'SM': 'TJS',
    'с': 'KGS', 'T': 'TMT', '؋': 'AFN', '֏': 'AMD',
    '₼': 'AZN', '₾': 'GEL', '₴': 'UAH', 'Br': 'BYN',
    'дин': 'RSD', 'ден': 'MKD', 'KM': 'BAM', 'FJ$': 'FJD',
    'SI$': 'SBD', 'T$': 'TOP', 'VT': 'VUV', 'WS$': 'WST',
    '₣': 'XPF'
}

def get_user_currency_code(user_id):
    """Return the user's preferred currency code, falling back to 'USD'."""
    try:
        conn = get_db_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT currency_symbol FROM user_preferences WHERE user_id = %s", (user_id,))
                row = cur.fetchone()
                if row and row[0]:
                    return SYMBOL_TO_CURRENCY_CODE.get(row[0], 'USD')
        finally:
            release_db_connection(conn)
    except Exception as e:
        logger.warning(f"Could not load preferred currency for user {user_id}: {e}")
    return 'USD'



def convert_decimals(obj):
    """Recursively convert Decimal objects to float in dicts/lists for JSON serialization."""
    if isinstance(obj, dict):
        return {k: convert_decimals(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [convert_decimals(i) for i in obj]
    elif isinstance(obj, Decimal):
        num = float(obj)
        return num if math.isfinite(num) else None
    else:
        return obj

def _parse_purchase_price(raw_value):
    """Parse an optional purchase price into a finite float in [0, 1e8), or raise ValueError."""
    if raw_value is None:
        return None
    text = str(raw_value).strip()
    if not text:
        return None
    try:
        price = float(text)
    except ValueError as exc:
        raise ValueError("Purchase price must be a valid number") from exc
    if not math.isfinite(price):
        raise ValueError("Purchase price must be a finite number")
    if price < 0:
        raise ValueError("Purchase price cannot be negative")
    if price >= 1e8:
        raise ValueError("Purchase price must be less than 100,000,000")
    return price


def _hydrate_warranty_rows(
    cur,
    rows,
    columns,
    *,
    viewer_user_id=None,
    viewer_is_admin=False,
    include_user_display_name=False,
    redact_non_owner_private=False,
):
    """Hydrate warranty rows with batched O(1) child queries instead of N+1 loops."""
    if not rows:
        return []

    # Only inspect columns that can actually hold date/datetime/Decimal values
    # instead of scanning all 30+ keys per row with isinstance().
    convertible_keys = tuple(
        k for k in columns
        if 'date' in k or k.endswith('_at') or 'price' in k
    )
    warranties_list = []
    warranty_ids = []
    for row in rows:
        warranty_dict = dict(zip(columns, row))
        for key in convertible_keys:
            value = warranty_dict[key]
            if value is not None:
                if isinstance(value, (datetime, date)):
                    warranty_dict[key] = value.isoformat()
                elif isinstance(value, (Decimal, float)):
                    num = float(value)
                    warranty_dict[key] = num if (num == num and abs(num) != float('inf')) else None
        warranties_list.append(warranty_dict)
        warranty_ids.append(warranty_dict['id'])

    # Batch-fetch all child records in 5 indexed queries total instead of
    # running 2N+1 queries plus per-row correlated subqueries.
    cur.execute(
        'SELECT warranty_id, serial_number FROM serial_numbers WHERE warranty_id = ANY(%s)',
        (warranty_ids,),
    )
    serials_by_wid = {}
    for wid, sn in cur.fetchall():
        serials_by_wid.setdefault(wid, []).append(sn)

    cur.execute('''
        SELECT wt.warranty_id, t.id, t.name, t.color
        FROM tags t
        JOIN warranty_tags wt ON t.id = wt.tag_id
        WHERE wt.warranty_id = ANY(%s)
        ORDER BY wt.warranty_id, t.name
    ''', (warranty_ids,))
    tags_by_wid = {}
    for wid, tid, tname, tcolor in cur.fetchall():
        tags_by_wid.setdefault(wid, []).append({'id': tid, 'name': tname, 'color': tcolor})

    cur.execute('''
        SELECT
            warranty_id,
            CASE
                WHEN BOOL_OR(status IN ('Submitted', 'In Progress')) THEN 'OPEN'
                ELSE 'FINISHED'
            END AS claim_status_summary
        FROM warranty_claims
        WHERE warranty_id = ANY(%s)
        GROUP BY warranty_id
    ''', (warranty_ids,))
    claims_by_wid = dict(cur.fetchall())

    cur.execute(
        'SELECT warranty_id, COUNT(*) FROM warranty_expiry_history WHERE warranty_id = ANY(%s) GROUP BY warranty_id',
        (warranty_ids,),
    )
    expiry_counts_by_wid = dict(cur.fetchall())

    cur.execute(
        'SELECT warranty_id, COUNT(*) FROM warranty_note_entries WHERE warranty_id = ANY(%s) GROUP BY warranty_id',
        (warranty_ids,),
    )
    note_counts_by_wid = dict(cur.fetchall())

    should_redact = redact_non_owner_private and not viewer_is_admin
    for warranty_dict in warranties_list:
        wid = warranty_dict['id']
        warranty_dict['serial_numbers'] = serials_by_wid.get(wid, [])
        warranty_dict['tags'] = tags_by_wid.get(wid, [])
        warranty_dict['claim_status_summary'] = claims_by_wid.get(wid, 'NO_CLAIMS')
        warranty_dict['expiry_change_count'] = expiry_counts_by_wid.get(wid, 0)
        warranty_dict['note_entry_count'] = note_counts_by_wid.get(wid, 0)

        if include_user_display_name:
            first_name = (warranty_dict.get('first_name') or '').strip()
            last_name = (warranty_dict.get('last_name') or '').strip()
            username = (warranty_dict.get('username') or '').strip()

            if first_name and last_name:
                warranty_dict['user_display_name'] = f"{first_name} {last_name}"
            elif first_name:
                warranty_dict['user_display_name'] = first_name
            elif username:
                warranty_dict['user_display_name'] = username
            else:
                warranty_dict['user_display_name'] = 'Unknown User'

        if should_redact and warranty_dict.get('user_id') != viewer_user_id:
            warranty_dict.pop('email', None)
            warranty_dict['other_document_path'] = None
            warranty_dict['other_document_url'] = None
            warranty_dict['paperless_other_id'] = None
            warranty_dict['claim_status_summary'] = 'NO_CLAIMS'

    return warranties_list


BACKUP_CSV_HEADERS = [
    'ProductName', 'PurchaseDate', 'IsLifetime', 'WarrantyDurationYears',
    'WarrantyDurationMonths', 'WarrantyDurationDays', 'ExpirationDate',
    'Status', 'PurchasePrice', 'SerialNumber', 'ProductURL', 'Tags',
    'Vendor', 'Notes', 'Currency', 'ModelNumber', 'WarrantyType',
]

_BACKUP_MAX_MEMBERS = 10000
_BACKUP_MAX_TOTAL_BYTES = 512 * 1024 * 1024
_BACKUP_MAX_MANIFEST_BYTES = 5 * 1024 * 1024
_BACKUP_MAX_CSV_BYTES = 10 * 1024 * 1024
_BACKUP_MAX_ROWS = 10000
_BACKUP_MAX_MANIFEST_DOCUMENTS = 20000
_BACKUP_MAX_MANIFEST_CLAIMS = 20000
_BACKUP_MAX_PG_INT = 2147483647
_BACKUP_VALID_CLAIM_STATUSES = ('Submitted', 'In Progress', 'Approved', 'Denied', 'Resolved', 'Cancelled')
_BACKUP_PHOTO_EXTENSIONS = ('.png', '.jpg', '.jpeg', '.webp', '.gif')


def _neutralize_csv_formula(value):
    text = str(value)
    first_non_space = text.lstrip(' ')[:1]
    first_non_whitespace = text.lstrip()[:1]
    if first_non_space in ('\t', '\r') or first_non_whitespace in ('=', '+', '-', '@'):
        return '\t' + text
    return text


def _format_backup_price(value):
    if value is None or value == '':
        return ''
    if isinstance(value, Decimal):
        if not value.is_finite():
            return ''
        normalized = format(value.normalize(), 'f')
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        if not math.isfinite(value):
            return ''
        normalized = format(Decimal(str(value)).normalize(), 'f')
    else:
        return str(value)
    if '.' in normalized:
        normalized = normalized.rstrip('0').rstrip('.')
    return '0' if normalized in ('', '-0') else normalized


def _safe_backup_filename(name, fallback_stem='document', max_stem_len=100):
    """Sanitize a backup document filename while preserving its extension and
    stripping repeated upload/backup prefixes so round-trips never exceed NAME_MAX."""
    base = os.path.basename(str(name or ''))
    stem, ext = os.path.splitext(base)
    safe_ext = re.sub(r'[^a-z0-9]', '', ext.lower().lstrip('.'))
    safe_stem = secure_filename(stem)
    prev = None
    while safe_stem and safe_stem != prev:
        prev = safe_stem
        safe_stem = re.sub(
            r'^(?:\d{14}_[0-9a-f]{8}_(?:(?:invoice|manual|other|photo|claim)_)?|claim-\d+-document-\d+-|(?:invoice|manual|other|photo|claim)-)',
            '',
            safe_stem,
            flags=re.IGNORECASE,
        )
    safe_stem = safe_stem.strip('._-')[:max_stem_len] or fallback_stem
    return f'{safe_stem}.{safe_ext}' if safe_ext else safe_stem


def _backup_warranty_status(warranty, expiring_soon_days):
    if warranty.get('voided_at'):
        return 'void'
    if warranty.get('is_lifetime'):
        return 'active'
    expiration = warranty.get('expiration_date')
    if not expiration:
        return 'unknown'
    try:
        expiration_date = date.fromisoformat(str(expiration)[:10])
    except ValueError:
        return 'unknown'
    days_remaining = (expiration_date - date.today()).days
    if days_remaining < 0:
        return 'expired'
    return 'expiring' if days_remaining < expiring_soon_days else 'active'


def _backup_csv_text(warranties, expiring_soon_days):
    output = io.StringIO()
    writer = csv.writer(output, quoting=csv.QUOTE_ALL, lineterminator='\n')
    writer.writerow(BACKUP_CSV_HEADERS)
    for warranty in warranties:
        purchase_price = _format_backup_price(warranty.get('purchase_price'))
        row = [
            warranty.get('product_name') or '',
            str(warranty.get('purchase_date') or '')[:10],
            'TRUE' if warranty.get('is_lifetime') else 'FALSE',
            warranty.get('warranty_duration_years') or 0,
            warranty.get('warranty_duration_months') or 0,
            warranty.get('warranty_duration_days') or 0,
            str(warranty.get('expiration_date') or '')[:10],
            _backup_warranty_status(warranty, expiring_soon_days),
            purchase_price,
            json.dumps([sn for sn in warranty.get('serial_numbers', []) if sn], separators=(',', ':')),
            warranty.get('product_url') or '',
            json.dumps([tag.get('name') for tag in warranty.get('tags', []) if tag.get('name')], separators=(',', ':')),
            warranty.get('vendor') or '',
            warranty.get('notes') or '',
            warranty.get('currency') or '',
            warranty.get('model_number') or '',
            warranty.get('warranty_type') or '',
        ]
        writer.writerow([_neutralize_csv_formula(field) for field in row])
    return output.getvalue()


def _resolve_backup_file_path(stored_path):
    disk_path = _stored_file_disk_path(stored_path)
    if disk_path is None or os.path.islink(disk_path):
        return None
    upload_root = os.path.realpath(current_app.config['UPLOAD_FOLDER'])
    real_target = os.path.realpath(disk_path)
    try:
        if os.path.commonpath([upload_root, real_target]) != upload_root or real_target == upload_root:
            return None
    except ValueError:
        return None
    return real_target if os.path.isfile(real_target) else None


@warranties_bp.route('/warranties/export/backup', methods=['POST'])
@token_required
def export_backup_zip():
    """Download a ZIP backup with the warranty CSV and local documents.

    The ZIP can be imported with the backup importer: warranties, local
    documents, and claims are restored for the requester, while Paperless
    documents are relinked only when the requester may link them. Only
    warranties owned by the requester are exported.
    """
    conn = None
    zip_buffer = None
    try:
        data = request.get_json(silent=True)
        if data is None:
            data = {}
        elif not isinstance(data, dict):
            return jsonify({'error': 'Invalid request payload'}), 400
        raw_ids = data.get('warranty_ids')
        warranty_ids = None
        if raw_ids is not None:
            if not isinstance(raw_ids, list) or len(raw_ids) > _BACKUP_MAX_ROWS or any(isinstance(wid, bool) for wid in raw_ids):
                return jsonify({'error': 'Invalid warranty_ids'}), 400
            try:
                warranty_ids = [int(wid) for wid in raw_ids]
            except (TypeError, ValueError):
                return jsonify({'error': 'Invalid warranty_ids'}), 400

        user_id = request.user['id']
        conn = get_db_connection()
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(
                'SELECT COALESCE(expiring_soon_days, 30) FROM user_preferences WHERE user_id = %s',
                (user_id,),
            )
            pref_row = cur.fetchone()
            expiring_soon_days = pref_row[0] if pref_row else 30

            query = '''
                SELECT
                    w.id, w.product_name, w.purchase_date, w.expiration_date, w.invoice_path, w.manual_path, w.other_document_path, w.product_url, w.notes,
                    w.purchase_price, w.user_id, w.created_at, w.updated_at, w.is_lifetime, w.vendor, w.warranty_type,
                    w.warranty_duration_years, w.warranty_duration_months, w.warranty_duration_days, w.product_photo_path, w.currency,
                    w.paperless_invoice_id, w.paperless_manual_id, w.paperless_photo_id, w.paperless_other_id,
                    w.invoice_url, w.manual_url, w.other_document_url, w.model_number, w.voided_at, w.archived_at,
                    (w.archived_at IS NOT NULL) AS is_archived
                FROM warranties w
                WHERE w.user_id = %s
            '''
            params = [user_id]
            if warranty_ids is not None:
                if not warranty_ids:
                    return jsonify({'error': 'No warranties to export'}), 400
                query += ' AND w.id = ANY(%s)'
                params.append(warranty_ids)
            query += ' ORDER BY w.id'
            cur.execute(query, params)
            rows = cur.fetchall()
            if not rows:
                return jsonify({'error': 'No warranties to export'}), 400
            columns = [desc[0] for desc in cur.description]
            warranties = _hydrate_warranty_rows(cur, rows, columns, viewer_user_id=user_id)
            exported_ids = [w['id'] for w in warranties]

            cur.execute('''
                SELECT c.warranty_id, d.id, d.claim_id, d.original_filename, d.file_path, d.paperless_document_id
                FROM claim_documents d
                JOIN warranty_claims c ON d.claim_id = c.id
                WHERE c.warranty_id = ANY(%s)
                ORDER BY c.warranty_id, d.claim_id, d.id
            ''', (exported_ids,))
            claim_documents = cur.fetchall()

            cur.execute('''
                SELECT id, warranty_id, claim_date, status, claim_number, description, resolution, resolution_date
                FROM warranty_claims
                WHERE warranty_id = ANY(%s)
                ORDER BY warranty_id, id
            ''', (exported_ids,))
            claims = cur.fetchall()

        # Release the DB connection before reading and compressing local files.
        release_db_connection(conn)
        conn = None

        csv_text = _backup_csv_text(warranties, expiring_soon_days)
        manifest = {
            'format': 'warracker-backup-zip',
            'version': 2,
            'exported_at': datetime.now(UTC).isoformat(),
            'warranty_count': len(warranties),
            'csv_file': 'warranties.csv',
            'import_note': 'Import this ZIP with the backup importer to restore warranties, local documents, and claims. Paperless documents are relinked only when the importing user may link them.',
            'warranties': [
                {
                    'source_warranty_id': warranty['id'],
                    'csv_row_number': index + 2,
                    'product_name': warranty.get('product_name'),
                    'purchase_date': str(warranty.get('purchase_date') or '')[:10],
                    'is_archived': bool(warranty.get('is_archived')),
                    'archived_at': warranty.get('archived_at'),
                    'voided_at': warranty.get('voided_at'),
                    'invoice_url': warranty.get('invoice_url'),
                    'manual_url': warranty.get('manual_url'),
                    'other_document_url': warranty.get('other_document_url'),
                    'paperless_invoice_id': warranty.get('paperless_invoice_id'),
                    'paperless_manual_id': warranty.get('paperless_manual_id'),
                    'paperless_photo_id': warranty.get('paperless_photo_id'),
                    'paperless_other_id': warranty.get('paperless_other_id'),
                }
                for index, warranty in enumerate(warranties)
            ],
            'claims': [
                {
                    'source_claim_id': claim_id,
                    'source_warranty_id': warranty_id,
                    'claim_date': claim_date.isoformat() if claim_date else None,
                    'status': status,
                    'claim_number': claim_number,
                    'description': description,
                    'resolution': resolution,
                    'resolution_date': resolution_date.isoformat() if resolution_date else None,
                }
                for claim_id, warranty_id, claim_date, status, claim_number, description, resolution, resolution_date in claims
            ],
            'documents': [],
            'missing_documents': [],
            'external_documents': [],
        }

        zip_buffer = tempfile.TemporaryFile()
        document_count = 0
        with zipfile.ZipFile(zip_buffer, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('warranties.csv', csv_text)

            def add_document(warranty_id, document_type, stored_path, original_filename=None, claim_id=None, document_id=None):
                nonlocal document_count
                if not stored_path:
                    return
                disk_path = _resolve_backup_file_path(stored_path)
                base_name = _safe_backup_filename(original_filename or os.path.basename(stored_path))
                if claim_id is not None:
                    member = f'documents/warranty-{warranty_id}/claims/claim-{claim_id}-document-{document_id}-{base_name}'
                else:
                    member = f'documents/warranty-{warranty_id}/{document_type}-{base_name}'
                entry = {
                    'warranty_id': warranty_id,
                    'document_type': document_type,
                    'stored_path': stored_path,
                    'zip_path': member,
                }
                if claim_id is not None:
                    entry['claim_id'] = claim_id
                    entry['document_id'] = document_id
                    entry['original_filename'] = original_filename
                if disk_path is None:
                    manifest['missing_documents'].append(entry)
                    return
                archive.write(disk_path, member)
                manifest['documents'].append(entry)
                document_count += 1

            for warranty in warranties:
                wid = warranty['id']
                add_document(wid, 'invoice', warranty.get('invoice_path'))
                add_document(wid, 'manual', warranty.get('manual_path'))
                add_document(wid, 'other', warranty.get('other_document_path'))
                add_document(wid, 'photo', warranty.get('product_photo_path'))
                for doc_type, key in (
                    ('invoice', 'paperless_invoice_id'),
                    ('manual', 'paperless_manual_id'),
                    ('photo', 'paperless_photo_id'),
                    ('other', 'paperless_other_id'),
                ):
                    if warranty.get(key):
                        manifest['external_documents'].append({
                            'warranty_id': wid,
                            'document_type': doc_type,
                            'source': 'paperless',
                            'paperless_document_id': warranty[key],
                        })

            for warranty_id, document_id, claim_id, original_filename, file_path, paperless_document_id in claim_documents:
                if file_path:
                    add_document(warranty_id, 'claim', file_path, original_filename, claim_id, document_id)
                elif paperless_document_id:
                    manifest['external_documents'].append({
                        'warranty_id': warranty_id,
                        'document_type': 'claim',
                        'source': 'paperless',
                        'claim_id': claim_id,
                        'document_id': document_id,
                        'paperless_document_id': paperless_document_id,
                        'original_filename': original_filename,
                    })

            manifest['document_count'] = document_count
            archive.writestr('manifest.json', json.dumps(manifest, indent=2, sort_keys=True) + '\n')
            archive.writestr(
                'README.txt',
                'Warracker backup ZIP\n\n'
                'Import this ZIP in Warracker to restore warranties, local documents, and claims.\n'
                'Paperless documents are listed in manifest.json and are relinked only when the importing user may link them.\n',
            )

        zip_buffer.seek(0)
        response = send_file(
            zip_buffer,
            mimetype='application/zip',
            as_attachment=True,
            download_name=f"warracker_backup_{date.today().isoformat()}.zip",
        )
        response.headers['X-Warracker-Exported-Warranties'] = str(len(warranties))
        response.headers['X-Warracker-Exported-Documents'] = str(document_count)
        zip_buffer = None  # Ownership transferred to Flask/Werkzeug response stream
        return response
    except Exception as e:
        if zip_buffer is not None:
            try:
                zip_buffer.close()
            except OSError:
                pass
        current_app.logger.error(f'Error exporting backup ZIP: {e}')
        return jsonify({'error': 'Failed to export backup'}), 500
    finally:
        if conn:
            release_db_connection(conn)


_OCR_ALLOWED_EXTENSIONS = frozenset({'.pdf', '.png', '.jpg', '.jpeg', '.webp', '.gif'})
_OCR_ALLOWED_IMAGE_FORMATS = ('PNG', 'JPEG', 'WEBP', 'GIF')
_OCR_MAX_DIMENSION = 3200
_OCR_MIN_DIMENSION = 1200
# Reject decompression bombs from the image header before any bitmap is
# allocated (GHSA-cch8-fx37-qrr3). 50M pixels covers 48 MP JPEG phone
# photos (which libjpeg DCT-drafts in grayscale to ~50-90 MB); non-JPEG
# formats (PNG, WebP, GIF) cannot use DCT draft scaling and decode full
# bitmaps in RAM, so they are capped tighter at 25M pixels.
_OCR_MAX_PIXELS = 50_000_000
_OCR_MAX_NON_JPEG_PIXELS = 25_000_000
_OCR_MAX_SIDE_PIXELS = 20_000
# Pillow raises DecompressionBombError strictly above 2 * MAX_IMAGE_PIXELS.
# A 25M ceiling ensures Image.open() itself rejects >50M-pixel inputs before
# format plugins such as WebPAnimDecoder allocate canvas buffers.
_PILLOW_MAX_IMAGE_PIXELS = 25_000_000
_OCR_MAX_PDF_PAGES = 5
_OCR_MAX_LANGUAGES = 4
_OCR_TOTAL_TIMEOUT_SECONDS = 90
_OCR_LANG_TOKEN_RE = re.compile(r'^[a-z]{3}(?:_[a-zA-Z0-9]+)*$')
_OCR_RATE_LIMIT = 20
_OCR_RATE_WINDOW_SECONDS = 300
_ocr_tracker = _AttemptTracker(default_window=_OCR_RATE_WINDOW_SECONDS)
_LOCALHOST_HOSTS = frozenset({'localhost', '127.0.0.1', '::1'})


class _OcrInvalidImageError(Exception):
    pass


class _OcrTimeoutError(Exception):
    pass


class _OcrUnavailableError(Exception):
    pass


def _get_installed_ocr_languages():
    """Return installed Tesseract language packs (excluding osd), or None if probing fails."""
    try:
        import pytesseract
        langs = pytesseract.get_languages(config='')
        return {lang for lang in langs if lang and lang != 'osd' and _OCR_LANG_TOKEN_RE.match(lang)}
    except Exception:
        return None


def _parse_ocr_lang_list(raw, installed=None):
    """Validate and normalize a Tesseract language list, filtering to installed packs when known."""
    if not raw or not isinstance(raw, str):
        return None
    parts = [part.strip() for part in re.split(r'[,+\s]+', raw) if part.strip()]
    if not parts:
        return None
    deduped = []
    for part in parts:
        if not _OCR_LANG_TOKEN_RE.match(part):
            return None
        if part not in deduped:
            deduped.append(part)
    if installed:
        deduped = [lang for lang in deduped if lang in installed]
    if not deduped:
        return None
    return '+'.join(deduped[:_OCR_MAX_LANGUAGES])


def _resolve_ocr_languages(requested_lang=None, installed=None):
    """Resolve Tesseract language string from request, OCR_LANGUAGES env, or default eng."""
    if installed is None:
        installed = _get_installed_ocr_languages()
    for raw in (requested_lang, os.environ.get('OCR_LANGUAGES')):
        parsed = _parse_ocr_lang_list(raw, installed=installed)
        if parsed:
            return parsed
    if installed:
        if 'eng' in installed:
            return 'eng'
        return sorted(installed)[0]
    return 'eng'


def _pdf_page_sort_key(path):
    """Sort pdftoppm page-N.png outputs numerically rather than lexicographically."""
    match = re.search(r'-(\d+)\.png$', os.path.basename(path))
    return (int(match.group(1)), path) if match else (0, path)


def _ensure_pillow_pixel_limit():
    """Bound Pillow's global decompression-bomb cutoff before Image.open()."""
    from PIL import Image

    if Image.MAX_IMAGE_PIXELS is None or Image.MAX_IMAGE_PIXELS > _PILLOW_MAX_IMAGE_PIXELS:
        Image.MAX_IMAGE_PIXELS = _PILLOW_MAX_IMAGE_PIXELS


def _prepare_ocr_image(image_path):
    """Open, validate header dimensions, downscale, EXIF-transpose, and grayscale an image.

    Keeping Image.open() scoped to this helper releases raw_image (including
    libwebp's WebPAnimDecoder canvas buffers, which Image.close() does not free
    until the image object is collected) before Tesseract runs.
    """
    from PIL import Image, ImageOps

    _ensure_pillow_pixel_limit()
    with Image.open(image_path, formats=_OCR_ALLOWED_IMAGE_FORMATS) as raw_image:
        # Header-only check: raw_image.size is known before decoding, so
        # an oversized image is rejected without allocating its bitmap.
        width, height = raw_image.size
        if width <= 0 or height <= 0:
            raise _OcrInvalidImageError('Empty image dimensions')
        is_jpeg = raw_image.format in ('JPEG', 'MPO')
        max_pixels = (
            _OCR_MAX_PIXELS
            if is_jpeg
            else min(_OCR_MAX_PIXELS, _OCR_MAX_NON_JPEG_PIXELS)
        )
        if width * height > max_pixels or max(width, height) > _OCR_MAX_SIDE_PIXELS:
            raise _OcrInvalidImageError('Image dimensions are too large to scan')
        if is_jpeg:
            # Let libjpeg decode directly to grayscale at a reduced DCT scale
            # so large phone JPEGs do not allocate full RGB bitmaps.
            raw_image.draft('L', (_OCR_MAX_DIMENSION, _OCR_MAX_DIMENSION))
        # Downscale before the EXIF transpose and grayscale conversion so
        # those transforms never run at full photo dimensions. The square
        # target box makes this orientation-safe: EXIF rotation swaps the
        # sides, and both sides are bounded by the same limit.
        if max(raw_image.size) > _OCR_MAX_DIMENSION:
            raw_image.thumbnail(
                (_OCR_MAX_DIMENSION, _OCR_MAX_DIMENSION), Image.Resampling.LANCZOS
            )
        image = ImageOps.exif_transpose(raw_image)
        if image.mode not in ('L', 'RGB'):
            image = image.convert('RGB')
        gray = image.convert('L')
        width, height = gray.size
        max_side = max(width, height)
        if max_side < _OCR_MIN_DIMENSION:
            scale = _OCR_MIN_DIMENSION / max_side
            gray = gray.resize((round(width * scale), round(height * scale)), Image.Resampling.LANCZOS)
        gray.load()
        return gray


def _ocr_image_to_text(image_path, lang=None, timeout=60):
    """Run Tesseract on a prepared image file with EXIF correction and bounded size."""
    import pytesseract
    from PIL import Image, UnidentifiedImageError

    ocr_lang = _resolve_ocr_languages(lang)
    try:
        gray = _prepare_ocr_image(image_path)
        try:
            return pytesseract.image_to_string(gray, lang=ocr_lang, config='--psm 6', timeout=timeout)
        except pytesseract.TesseractNotFoundError as exc:
            raise _OcrUnavailableError('Tesseract executable not found') from exc
        except RuntimeError as exc:
            if 'timeout' in str(exc).lower():
                raise _OcrTimeoutError('Tesseract timed out') from exc
            raise
    except (_OcrInvalidImageError, _OcrTimeoutError, _OcrUnavailableError):
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise _OcrInvalidImageError('Invalid or unsupported image file') from exc


@warranties_bp.route('/warranties/ocr/status', methods=['GET'])
@token_required
def ocr_invoice_status():
    """Report whether server-side invoice OCR (and PDF rasterization) is available."""
    has_tesseract = shutil.which('tesseract') is not None
    has_pdftoppm = shutil.which('pdftoppm') is not None
    if has_tesseract:
        installed = _get_installed_ocr_languages()
        languages = _resolve_ocr_languages(installed=installed).split('+')
        installed_languages = sorted(installed) if installed else []
    else:
        languages = []
        installed_languages = []
    return jsonify({
        'available': has_tesseract,
        'pdf_supported': has_tesseract and has_pdftoppm,
        'languages': languages,
        'installed_languages': installed_languages,
        'max_pdf_pages': _OCR_MAX_PDF_PAGES,
    }), 200


@warranties_bp.route('/warranties/ocr/invoice', methods=['POST'])
@token_required
def ocr_invoice():
    """OCR an invoice image or multi-page PDF and suggest warranty fields.

    The scanned file is returned to the caller as the invoice document;
    this endpoint never creates a warranty. If Tesseract is not
    installed, the endpoint reports unavailable and the UI falls back
    to plain invoice upload.
    """
    if shutil.which('tesseract') is None:
        return jsonify({'error': 'ocr_unavailable'}), 503

    user_id = request.user['id']
    if _ocr_tracker.is_limited(user_id, _OCR_RATE_LIMIT, _OCR_RATE_WINDOW_SECONDS):
        return jsonify({'error': 'Too many invoice scan requests. Please wait a few minutes and try again.'}), 429

    upload = request.files.get('invoice')
    if upload is None or not upload.filename:
        return jsonify({'error': 'No invoice file provided'}), 400
    ext = os.path.splitext(upload.filename.strip())[1].lower()
    if ext not in _OCR_ALLOWED_EXTENSIONS:
        return jsonify({'error': 'Invalid file type. Please upload an image or PDF.'}), 400

    max_bytes = current_app.config.get('MAX_CONTENT_LENGTH') or 32 * 1024 * 1024
    data = upload.read(max_bytes + 1)
    if len(data) > max_bytes:
        return jsonify({'error': 'File is too large'}), 413
    if not data:
        return jsonify({'error': 'Empty file'}), 400

    is_pdf = ext == '.pdf'
    if is_pdf and shutil.which('pdftoppm') is None:
        return jsonify({'error': 'ocr_unavailable'}), 503

    requested_lang = request.form.get('lang') or request.args.get('lang')
    ocr_lang = _resolve_ocr_languages(requested_lang)
    _ocr_tracker.record(user_id, _OCR_RATE_WINDOW_SECONDS)
    deadline = time.monotonic() + _OCR_TOTAL_TIMEOUT_SECONDS
    try:
        with tempfile.TemporaryDirectory(prefix='warracker-ocr-') as tmpdir:
            source_path = os.path.join(tmpdir, f'input{ext}')
            with open(source_path, 'wb') as handle:
                handle.write(data)
            if is_pdf:
                try:
                    rendered = subprocess.run(
                        [
                            'pdftoppm', '-png', '-r', '250', '-scale-to', str(_OCR_MAX_DIMENSION),
                            '-f', '1', '-l', str(_OCR_MAX_PDF_PAGES),
                            source_path, os.path.join(tmpdir, 'page'),
                        ],
                        capture_output=True, timeout=60, check=False,
                    )
                except subprocess.TimeoutExpired:
                    return jsonify({'error': 'ocr_timeout'}), 504
                image_paths = sorted(glob.glob(os.path.join(tmpdir, 'page*.png')), key=_pdf_page_sort_key)
                if rendered.returncode != 0 or not image_paths:
                    return jsonify({'error': 'Failed to read PDF'}), 400
            else:
                image_paths = [source_path]
            try:
                ocr_params = inspect.signature(_ocr_image_to_text).parameters
                accepts_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in ocr_params.values())
                accepts_lang = accepts_varkw or 'lang' in ocr_params
                accepts_timeout = accepts_varkw or 'timeout' in ocr_params
                page_texts = []
                for img_path in image_paths:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise _OcrTimeoutError('Invoice OCR exceeded total time limit')
                    call_kwargs = {}
                    if accepts_lang:
                        call_kwargs['lang'] = ocr_lang
                    if accepts_timeout:
                        call_kwargs['timeout'] = min(60, max(1, int(remaining)))
                    page_texts.append(_ocr_image_to_text(img_path, **call_kwargs))
                text = '\n\n'.join(part for part in page_texts if part and part.strip())
            except _OcrUnavailableError:
                return jsonify({'error': 'ocr_unavailable'}), 503
            except _OcrInvalidImageError:
                return jsonify({'error': 'Invalid or unreadable image file'}), 400
            except _OcrTimeoutError:
                return jsonify({'error': 'ocr_timeout'}), 504
            except Exception as exc:
                current_app.logger.error(f'Invoice OCR failed: {exc}')
                return jsonify({'error': 'ocr_failed'}), 500
        result = parse_invoice_text(text)
        result['pages_scanned'] = len(image_paths)
        return jsonify(result), 200
    except Exception as exc:
        current_app.logger.error(f'Invoice OCR error: {exc}')
        return jsonify({'error': 'ocr_failed'}), 500


def _single_export_base_url():
    """Resolve the public base URL, preferring a non-localhost FRONTEND_URL/APP_BASE_URL."""
    candidates = []
    for raw in (os.environ.get('FRONTEND_URL') or '', os.environ.get('APP_BASE_URL') or ''):
        cleaned = raw.strip().rstrip('/')
        parsed = urllib.parse.urlparse(cleaned)
        if parsed.scheme in ('http', 'https') and parsed.netloc:
            candidates.append((cleaned, (parsed.hostname or '').lower()))
    for url, host in candidates:
        if host not in _LOCALHOST_HOSTS:
            return url
    host_url = (request.host_url or '').strip().rstrip('/')
    parsed_host = urllib.parse.urlparse(host_url)
    host_name = (parsed_host.hostname or '').lower()
    if host_url and parsed_host.scheme in ('http', 'https') and host_name and host_name not in _LOCALHOST_HOSTS:
        return host_url
    if candidates:
        return candidates[0][0]
    if host_url and parsed_host.scheme in ('http', 'https') and host_name:
        return host_url
    return ''


def _load_single_warranty(warranty_id, *, include_claims=True):
    """Load one warranty with the access rules for single exports/QR.

    Returns (warranty, claims, claim_documents, status, error_response).
    Owners and admins always have full access including private documents
    and claims. Other users have access only when global view is enabled
    for non-admins, and never receive private `other_document_*` metadata,
    claims, or claim documents (matching GHSA-w3rm-8qhv-w3f5).
    """
    user_id = request.user['id']
    is_admin = bool(request.user.get('is_admin'))
    conn = None
    try:
        conn = get_db_connection()
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(
                'SELECT COALESCE(expiring_soon_days, 30) FROM user_preferences WHERE user_id = %s',
                (user_id,),
            )
            pref_row = cur.fetchone()
            expiring_soon_days = pref_row[0] if pref_row else 30
            cur.execute(
                '''
                SELECT
                    w.id, w.product_name, w.purchase_date, w.expiration_date, w.invoice_path, w.manual_path, w.other_document_path, w.product_url, w.notes,
                    w.purchase_price, w.user_id, w.created_at, w.updated_at, w.is_lifetime, w.vendor, w.warranty_type,
                    w.warranty_duration_years, w.warranty_duration_months, w.warranty_duration_days, w.product_photo_path, w.currency,
                    w.paperless_invoice_id, w.paperless_manual_id, w.paperless_photo_id, w.paperless_other_id,
                    w.invoice_url, w.manual_url, w.other_document_url, w.model_number, w.voided_at, w.archived_at,
                    (w.archived_at IS NOT NULL) AS is_archived
                FROM warranties w
                WHERE w.id = %s
                ''',
                (warranty_id,),
            )
            row = cur.fetchone()
            if not row:
                return None, None, None, '', (jsonify({'error': 'Warranty not found'}), 404)
            columns = [desc[0] for desc in cur.description]
            warranty = _hydrate_warranty_rows(
                cur,
                [row],
                columns,
                viewer_user_id=user_id,
                viewer_is_admin=is_admin,
                redact_non_owner_private=True,
            )[0]
            is_owner_or_admin = (warranty.get('user_id') == user_id) or is_admin
            if not is_owner_or_admin:
                if check_global_view_access(is_admin, cur=cur) is not None:
                    return None, None, None, '', (jsonify({'error': 'Warranty not found'}), 404)
            claims = []
            claim_documents = []
            if include_claims and is_owner_or_admin:
                cur.execute(
                    '''
                    SELECT id, warranty_id, claim_date, status, claim_number, description, resolution, resolution_date
                    FROM warranty_claims
                    WHERE warranty_id = %s
                    ORDER BY id
                    ''',
                    (warranty_id,),
                )
                claim_rows = cur.fetchall()
                claims = [
                    {
                        'id': claim_id,
                        'warranty_id': claim_warranty_id,
                        'claim_date': claim_date.isoformat() if claim_date else None,
                        'status': status,
                        'claim_number': claim_number,
                        'description': description,
                        'resolution': resolution,
                        'resolution_date': resolution_date.isoformat() if resolution_date else None,
                    }
                    for claim_id, claim_warranty_id, claim_date, status, claim_number, description, resolution, resolution_date in claim_rows
                ]
                cur.execute(
                    '''
                    SELECT c.warranty_id, d.id, d.claim_id, d.original_filename, d.file_path, d.paperless_document_id
                    FROM claim_documents d
                    JOIN warranty_claims c ON d.claim_id = c.id
                    WHERE c.warranty_id = %s
                    ORDER BY c.warranty_id, d.claim_id, d.id
                    ''',
                    (warranty_id,),
                )
                claim_documents = cur.fetchall()
        status = _backup_warranty_status(warranty, expiring_soon_days)
        return warranty, claims, claim_documents, status, None
    finally:
        if conn:
            release_db_connection(conn)


def _single_export_documents(warranty, claim_documents):
    documents = []
    for doc_type, path_key, url_key, paperless_key in (
        ('invoice', 'invoice_path', 'invoice_url', 'paperless_invoice_id'),
        ('manual', 'manual_path', 'manual_url', 'paperless_manual_id'),
        ('photo', 'product_photo_path', None, 'paperless_photo_id'),
        ('other', 'other_document_path', 'other_document_url', 'paperless_other_id'),
    ):
        stored_path = warranty.get(path_key)
        paperless_id = warranty.get(paperless_key)
        doc_url = warranty.get(url_key) if url_key else None
        if stored_path or paperless_id or doc_url:
            documents.append({
                'document_type': doc_type,
                'name': os.path.basename(str(stored_path)) if stored_path else '',
                'stored_path': stored_path,
                'url': doc_url,
                'paperless_document_id': paperless_id,
            })
    for _, document_id, claim_id, original_filename, file_path, paperless_document_id in claim_documents:
        documents.append({
            'document_type': 'claim',
            'name': original_filename,
            'original_filename': original_filename,
            'stored_path': file_path,
            'claim_id': claim_id,
            'document_id': document_id,
            'paperless_document_id': paperless_document_id,
        })
    return documents


def _single_export_local_files(warranty, claim_documents):
    local_files = []
    missing = []
    for doc_type, stored_path in (
        ('invoice', warranty.get('invoice_path')),
        ('manual', warranty.get('manual_path')),
        ('other', warranty.get('other_document_path')),
        ('photo', warranty.get('product_photo_path')),
    ):
        if not stored_path:
            continue
        disk_path = _resolve_backup_file_path(stored_path)
        member = f"documents/warranty-{warranty['id']}/{doc_type}-{_safe_backup_filename(os.path.basename(stored_path))}"
        if disk_path is None:
            missing.append({'document_type': doc_type, 'stored_path': stored_path, 'zip_path': member})
        else:
            local_files.append((member, disk_path))
    for _, document_id, claim_id, original_filename, file_path, _paperless_id in claim_documents:
        if not file_path:
            continue
        disk_path = _resolve_backup_file_path(file_path)
        member = (
            f"documents/warranty-{warranty['id']}/claims/claim-{claim_id}-document-{document_id}-"
            f"{_safe_backup_filename(original_filename or os.path.basename(file_path))}"
        )
        if disk_path is None:
            missing.append({'document_type': 'claim', 'stored_path': file_path, 'zip_path': member, 'claim_id': claim_id})
        else:
            local_files.append((member, disk_path))
    return local_files, missing


@warranties_bp.route('/warranties/<int:warranty_id>', methods=['GET'])
@token_required
def get_single_warranty(warranty_id):
    """Fetch one warranty by ID (used for QR deep links, including archived/global)."""
    warranty, _, _, _, error = _load_single_warranty(warranty_id, include_claims=False)
    if error:
        return error
    return jsonify(warranty), 200


@warranties_bp.route('/warranties/<int:warranty_id>/qr', methods=['GET'])
@token_required
def warranty_qr_code(warranty_id):
    warranty, _, _, _, error = _load_single_warranty(warranty_id, include_claims=False)
    if error:
        return error
    url = warranty_deep_link(_single_export_base_url(), warranty_id)
    response = send_file(io.BytesIO(build_qr_png(url)), mimetype='image/png', as_attachment=False, download_name=f'warranty-{warranty_id}-qr.png')
    response.headers['X-Warracker-Deep-Link'] = url
    response.headers['Cache-Control'] = 'no-store'
    return response


@warranties_bp.route('/warranties/<int:warranty_id>/export', methods=['GET'])
@token_required
def export_single_warranty(warranty_id):
    export_format = (request.args.get('format') or 'pdf').lower()
    if export_format not in ('pdf', 'xlsx', 'csv', 'zip'):
        return jsonify({'error': 'Invalid format. Use pdf, xlsx, csv, or zip.'}), 400
    warranty, claims, claim_documents, status, error = _load_single_warranty(
        warranty_id,
        include_claims=(export_format != 'csv'),
    )
    if error:
        return error
    safe_name = re.sub(r'[^A-Za-z0-9._-]+', '_', (warranty.get('product_name') or 'warranty').strip()).strip('._-')[:80] or 'warranty'
    zip_buffer = None
    try:
        if export_format == 'csv':
            return Response(
                build_single_csv(warranty, status),
                mimetype='text/csv; charset=utf-8',
                headers={'Content-Disposition': f'attachment; filename="{safe_name}-{warranty_id}.csv"'},
            )
        documents = _single_export_documents(warranty, claim_documents)
        if export_format == 'xlsx':
            return send_file(
                io.BytesIO(build_single_xlsx(warranty, claims, documents, status)),
                mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                as_attachment=True,
                download_name=f'{safe_name}-{warranty_id}.xlsx',
            )
        deep_link = warranty_deep_link(_single_export_base_url(), warranty_id)
        qr_png = build_qr_png(deep_link)
        photo_path = _resolve_backup_file_path(warranty.get('product_photo_path')) if warranty.get('product_photo_path') else None
        if export_format == 'zip':
            local_files, missing = _single_export_local_files(warranty, claim_documents)
            manifest = {
                'format': 'warracker-single-warranty-export',
                'version': 1,
                'exported_at': datetime.now(UTC).isoformat(),
                'warranty_id': warranty_id,
                'product_name': warranty.get('product_name'),
                'deep_link': deep_link,
                'csv_file': 'warranties.csv',
                'documents': [
                    {'document_type': doc.get('document_type'), 'name': doc.get('name'), 'paperless_document_id': doc.get('paperless_document_id'), 'url': doc.get('url')}
                    for doc in documents
                ],
                'missing_documents': missing,
                'external_documents': [
                    {'document_type': doc.get('document_type'), 'source': 'paperless', 'paperless_document_id': doc.get('paperless_document_id')}
                    for doc in documents if doc.get('paperless_document_id')
                ],
            }
            zip_buffer = tempfile.TemporaryFile()
            write_single_zip(
                zip_buffer,
                csv_text=build_single_csv(warranty, status),
                manifest=manifest,
                local_files=local_files,
                qr_png=qr_png,
                pdf_bytes=build_single_pdf(warranty, claims, documents, qr_png, status, photo_path),
                xlsx_bytes=build_single_xlsx(warranty, claims, documents, status),
            )
            zip_buffer.seek(0)
            response = send_file(zip_buffer, mimetype='application/zip', as_attachment=True, download_name=f'{safe_name}-{warranty_id}.zip')
            zip_buffer = None  # Ownership transferred to Flask/Werkzeug response stream
            return response
        return send_file(
            io.BytesIO(build_single_pdf(warranty, claims, documents, qr_png, status, photo_path)),
            mimetype='application/pdf',
            as_attachment=True,
            download_name=f'{safe_name}-{warranty_id}.pdf',
        )
    except Exception as exc:
        if zip_buffer is not None:
            try:
                zip_buffer.close()
            except OSError:
                pass
        current_app.logger.error(f'Error exporting warranty {warranty_id}: {exc}')
        return jsonify({'error': 'Failed to export warranty'}), 500


def _parse_csv_list_field(raw):
    raw = (raw or '').strip()
    if not raw:
        return []
    if raw[0] == '[':
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except (ValueError, TypeError):
            pass
    return [x.strip() for x in raw.split(',') if x.strip()]


def _backup_member_is_safe(name):
    if not name or name.startswith('/') or '\\' in name or '\x00' in name:
        return False
    parts = name.split('/')
    return all(part not in ('', '.', '..') and not part.startswith('.') for part in parts)


class _BackupZipTooLargeError(Exception):
    pass


class _BackupZipCorruptError(Exception):
    pass


class _BackupMemberTooLargeError(Exception):
    pass


def _parse_positive_pg_int(value):
    if value is None or isinstance(value, (bool, float)):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if parsed <= 0 or parsed > _BACKUP_MAX_PG_INT:
        return None
    return parsed


def _cleanup_files(paths):
    for path in paths:
        try:
            os.remove(path)
        except OSError:
            pass


def _hashable_manifest_id(value):
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    return value


def _coerce_optional_text(value, max_len=None):
    if value is None:
        return None
    if isinstance(value, (dict, list)):
        return None
    text = str(value)
    return text[:max_len] if max_len is not None else text


def _read_backup_member(archive, info, max_bytes, total_budget=None):
    if total_budget is not None and info.file_size > total_budget[0]:
        raise _BackupZipTooLargeError('Backup ZIP is too large')
    if info.file_size > max_bytes:
        raise _BackupMemberTooLargeError('Backup file is too large')
    chunks = []
    total = 0
    try:
        with archive.open(info) as member:
            while True:
                read_limit = min(1024 * 1024, max_bytes - total + 1)
                if total_budget is not None:
                    read_limit = min(read_limit, total_budget[0] + 1)
                chunk = member.read(read_limit)
                if not chunk:
                    break
                total += len(chunk)
                if total_budget is not None:
                    total_budget[0] -= len(chunk)
                    if total_budget[0] < 0:
                        raise _BackupZipTooLargeError('Backup ZIP is too large')
                if total > max_bytes:
                    raise _BackupMemberTooLargeError('Backup file is too large')
                chunks.append(chunk)
    except (_BackupZipTooLargeError, _BackupMemberTooLargeError):
        raise
    except (zipfile.BadZipFile, zipfile.LargeZipFile, RuntimeError, NotImplementedError, zlib.error, EOFError) as exc:
        raise _BackupZipCorruptError('Backup ZIP is corrupted or encrypted') from exc
    return b''.join(chunks)


def _parse_backup_datetime(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return None


def _fetch_user_warranties_for_merge(cur, user_id, *, include_backup_extras=False):
    """Pre-fetch all existing warranties for user_id as merge snapshots (3-4 bulk queries)."""
    cur.execute('''
        SELECT
            id, product_name, purchase_date, expiration_date, is_lifetime,
            warranty_duration_years, warranty_duration_months, warranty_duration_days,
            purchase_price, currency, vendor, warranty_type, model_number, product_url, notes,
            archived_at, voided_at,
            invoice_path, manual_path, other_document_path, product_photo_path,
            invoice_url, manual_url, other_document_url,
            paperless_invoice_id, paperless_manual_id, paperless_photo_id, paperless_other_id
        FROM warranties
        WHERE user_id = %s
        ORDER BY (archived_at IS NOT NULL) ASC, id ASC
    ''', (user_id,))
    rows = cur.fetchall()
    if not rows:
        return {}, {}, {}

    serials_by_wid = {}
    cur.execute('''
        SELECT sn.warranty_id, sn.serial_number
        FROM serial_numbers sn
        JOIN warranties w ON w.id = sn.warranty_id
        WHERE w.user_id = %s
        ORDER BY sn.id ASC
    ''', (user_id,))
    for wid, sn in cur.fetchall():
        if sn and str(sn).strip():
            serials_by_wid.setdefault(wid, []).append(str(sn).strip())

    tags_by_wid = {}
    cur.execute('''
        SELECT wt.warranty_id, t.name
        FROM warranty_tags wt
        JOIN tags t ON t.id = wt.tag_id
        JOIN warranties w ON w.id = wt.warranty_id
        WHERE w.user_id = %s
        ORDER BY t.name ASC
    ''', (user_id,))
    for wid, tag_name in cur.fetchall():
        if tag_name and str(tag_name).strip():
            tags_by_wid.setdefault(wid, []).append(str(tag_name).strip())

    claims_count_by_wid = {}
    if include_backup_extras:
        cur.execute('''
            SELECT wc.warranty_id, COUNT(*)
            FROM warranty_claims wc
            JOIN warranties w ON w.id = wc.warranty_id
            WHERE w.user_id = %s
            GROUP BY wc.warranty_id
        ''', (user_id,))
        for wid, cnt in cur.fetchall():
            claims_count_by_wid[wid] = int(cnt or 0)

    by_id = {}
    by_exact = {}
    by_lower = {}
    for row in rows:
        wid = row[0]
        raw_data = {
            'id': wid,
            'product_name': row[1],
            'purchase_date': row[2],
            'expiration_date': row[3],
            'is_lifetime': row[4],
            'warranty_duration_years': row[5],
            'warranty_duration_months': row[6],
            'warranty_duration_days': row[7],
            'purchase_price': row[8],
            'currency': row[9],
            'vendor': row[10],
            'warranty_type': row[11],
            'model_number': row[12],
            'product_url': row[13],
            'notes': row[14],
            'serial_numbers': serials_by_wid.get(wid, []),
            'tags': tags_by_wid.get(wid, []),
        }
        if include_backup_extras:
            local_docs = sum(1 for col in row[17:21] if col)
            doc_urls = sum(1 for col in row[21:24] if col)
            paperless_links = sum(1 for col in row[24:28] if col)
            raw_data['archived_at'] = row[15]
            raw_data['voided_at'] = row[16]
            raw_data['attachments'] = {
                'documents': local_docs,
                'claims': claims_count_by_wid.get(wid, 0),
                'document_urls': doc_urls,
                'paperless_links': paperless_links,
            }
        snap = normalize_warranty_snapshot(raw_data, include_backup_extras=include_backup_extras)
        by_id[wid] = snap
        exact_key = (snap['product_name'], snap['purchase_date'])
        lower_key = (snap['product_name'].lower(), snap['purchase_date'])
        by_exact.setdefault(exact_key, snap)
        by_lower.setdefault(lower_key, snap)

    return by_id, by_exact, by_lower


def _apply_warranty_merge_update(
    cur,
    user_id,
    target_id,
    existing_snapshot,
    incoming_snapshot,
    action,
    selected_fields,
    resolve_tag_id_fn,
    *,
    include_backup_extras=False,
    reason='Updated via CSV import merge',
):
    """Apply an overwrite or field-level merge update onto an existing user-owned warranty."""
    merged = build_merged_fields(
        existing_snapshot,
        incoming_snapshot,
        action,
        selected_fields,
        include_backup_extras=include_backup_extras,
    )
    cur.execute('''
        UPDATE warranties
        SET product_name = %s,
            expiration_date = %s,
            is_lifetime = %s,
            warranty_duration_years = %s,
            warranty_duration_months = %s,
            warranty_duration_days = %s,
            purchase_price = %s,
            currency = %s,
            vendor = %s,
            warranty_type = %s,
            model_number = %s,
            product_url = %s,
            notes = %s
        WHERE id = %s AND user_id = %s
        RETURNING id
    ''', (
        merged['product_name'],
        merged['expiration_date'],
        merged['is_lifetime'],
        merged['warranty_duration_years'],
        merged['warranty_duration_months'],
        merged['warranty_duration_days'],
        merged['purchase_price'],
        merged['currency'],
        merged['vendor'],
        merged['warranty_type'],
        merged['model_number'],
        merged['product_url'],
        merged['notes'],
        target_id,
        user_id,
    ))
    updated_row = cur.fetchone()
    if not updated_row:
        return None

    if merged['expiry_changed']:
        old_cov = existing_snapshot['warranty_coverage']
        old_life = bool(old_cov.get('is_lifetime'))
        old_exp_str = old_cov.get('expiration_date') or ''
        old_exp = date.fromisoformat(old_exp_str) if (old_exp_str and not old_life) else None
        cur.execute('''
            INSERT INTO warranty_expiry_history (
                warranty_id,
                previous_expiration_date,
                new_expiration_date,
                previous_is_lifetime,
                new_is_lifetime,
                reason,
                changed_by_user_id
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s)
        ''', (
            target_id,
            old_exp,
            merged['expiration_date'],
            old_life,
            merged['is_lifetime'],
            reason,
            user_id,
        ))

    if merged['replace_serial_numbers']:
        cur.execute('DELETE FROM serial_numbers WHERE warranty_id = %s', (target_id,))
        if merged['serial_numbers']:
            execute_values(
                cur,
                'INSERT INTO serial_numbers (warranty_id, serial_number) VALUES %s',
                [(target_id, sn) for sn in merged['serial_numbers']],
            )

    if merged['replace_tags']:
        cur.execute('DELETE FROM warranty_tags WHERE warranty_id = %s', (target_id,))
        tag_ids = []
        seen_tids = set()
        for name in merged['tags']:
            tid = resolve_tag_id_fn(name)
            if tid is not None and tid not in seen_tids:
                seen_tids.add(tid)
                tag_ids.append(tid)
        if tag_ids:
            execute_values(
                cur,
                'INSERT INTO warranty_tags (warranty_id, tag_id) VALUES %s ON CONFLICT (warranty_id, tag_id) DO NOTHING',
                [(target_id, tid) for tid in tag_ids],
            )

    return merged


@warranties_bp.route('/warranties/import/preview', methods=['POST'])
@token_required
def preview_import():
    """Analyze a CSV or Backup ZIP upload for duplicate conflicts without modifying data."""
    conn = None
    try:
        upload = request.files.get('backup_file') or request.files.get('csv_file') or request.files.get('file')
        if upload is None or not upload.filename:
            return jsonify({'error': 'No file provided'}), 400
        filename_lower = upload.filename.lower()
        is_zip = filename_lower.endswith('.zip')
        if not is_zip and not filename_lower.endswith('.csv'):
            return jsonify({'error': 'Invalid file type. Please upload a .csv or .zip file'}), 400

        warranty_by_row = {}
        documents_by_warranty = {}
        claims_by_warranty = {}
        external_by_warranty = {}

        if is_zip:
            try:
                archive = zipfile.ZipFile(upload.stream)
            except (zipfile.BadZipFile, zipfile.LargeZipFile, ValueError, OSError):
                return jsonify({'error': 'Backup file is not a valid ZIP file'}), 400

            max_total_bytes = int(current_app.config.get('BACKUP_MAX_TOTAL_BYTES') or _BACKUP_MAX_TOTAL_BYTES)
            remaining_bytes = [max_total_bytes]
            with archive:
                infos = [info for info in archive.infolist() if not info.is_dir()]
                if len(infos) > _BACKUP_MAX_MEMBERS:
                    return jsonify({'error': 'Backup ZIP contains too many files'}), 400
                total_header_size = 0
                members = {}
                for info in infos:
                    if not _backup_member_is_safe(info.filename):
                        return jsonify({'error': 'Backup ZIP contains an unsafe file path'}), 400
                    if info.filename in members:
                        return jsonify({'error': 'Backup ZIP contains duplicate file paths'}), 400
                    total_header_size += info.file_size
                    if total_header_size > max_total_bytes:
                        return jsonify({'error': 'Backup ZIP is too large'}), 400
                    members[info.filename] = info

                if 'warranties.csv' not in members or 'manifest.json' not in members:
                    return jsonify({'error': 'Backup ZIP must contain warranties.csv and manifest.json'}), 400

                try:
                    manifest = json.loads(
                        _read_backup_member(archive, members['manifest.json'], _BACKUP_MAX_MANIFEST_BYTES, total_budget=remaining_bytes).decode('utf-8')
                    )
                    csv_text = _read_backup_member(archive, members['warranties.csv'], _BACKUP_MAX_CSV_BYTES, total_budget=remaining_bytes).decode('utf-8-sig')
                except _BackupZipTooLargeError:
                    return jsonify({'error': 'Backup ZIP is too large'}), 400
                except _BackupMemberTooLargeError:
                    return jsonify({'error': 'Backup ZIP manifest or CSV is too large'}), 400
                except _BackupZipCorruptError:
                    return jsonify({'error': 'Backup ZIP is corrupted or encrypted'}), 400
                except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
                    return jsonify({'error': 'Backup ZIP manifest or CSV could not be read'}), 400

                if not isinstance(manifest, dict) or manifest.get('format') != 'warracker-backup-zip':
                    return jsonify({'error': 'Backup ZIP format is not supported'}), 400
                for list_key in ('warranties', 'documents', 'claims', 'external_documents'):
                    val = manifest.get(list_key)
                    if val is not None and not isinstance(val, list):
                        return jsonify({'error': 'Backup ZIP manifest is malformed'}), 400
                manifest_warranties = manifest.get('warranties') or []
                manifest_documents = manifest.get('documents') or []
                manifest_claims = manifest.get('claims') or []
                manifest_external = manifest.get('external_documents') or []
                if len(manifest_documents) > _BACKUP_MAX_MANIFEST_DOCUMENTS or len(manifest_claims) > _BACKUP_MAX_MANIFEST_CLAIMS:
                    return jsonify({'error': 'Backup ZIP manifest contains too many entries'}), 400

                for item in manifest_warranties:
                    if not isinstance(item, dict) or isinstance(item.get('csv_row_number'), bool):
                        continue
                    try:
                        warranty_by_row[int(item['csv_row_number'])] = item
                    except (KeyError, TypeError, ValueError):
                        continue
                for item in manifest_documents:
                    if isinstance(item, dict):
                        wid_key = _hashable_manifest_id(item.get('warranty_id'))
                        if wid_key is not None:
                            documents_by_warranty.setdefault(wid_key, []).append(item)
                for item in manifest_claims:
                    if isinstance(item, dict):
                        wid_key = _hashable_manifest_id(item.get('source_warranty_id'))
                        if wid_key is not None:
                            claims_by_warranty.setdefault(wid_key, []).append(item)
                for item in manifest_external:
                    if isinstance(item, dict):
                        wid_key = _hashable_manifest_id(item.get('warranty_id'))
                        if wid_key is not None:
                            external_by_warranty.setdefault(wid_key, []).append(item)
        else:
            try:
                csv_text = upload.stream.read().decode('utf-8-sig')
            except UnicodeDecodeError:
                return jsonify({'error': 'CSV file must be UTF-8 encoded'}), 400

        csv_reader = csv.DictReader(io.StringIO(csv_text, newline=None))
        canonical = {h.lower(): h for h in BACKUP_CSV_HEADERS}
        csv_reader.fieldnames = [canonical.get((h or '').strip().lower(), (h or '').strip()) for h in (csv_reader.fieldnames or [])]
        missing_required = [h for h in ('ProductName', 'PurchaseDate') if h not in (csv_reader.fieldnames or [])]
        if missing_required:
            return jsonify({'error': f"Missing required CSV columns: {', '.join(missing_required)}"}), 400

        user_id = request.user['id']
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute('SELECT currency_symbol FROM user_preferences WHERE user_id = %s', (user_id,))
            currency_result = cur.fetchone()
            user_currency_code = symbol_to_currency_map.get(currency_result[0], 'USD') if (currency_result and currency_result[0]) else 'USD'

            cur.execute('SELECT id, LOWER(name) FROM tags WHERE user_id = %s', (user_id,))
            existing_tags = {name_lower: tag_id for tag_id, name_lower in cur.fetchall()}

            _, existing_by_exact, existing_by_lower = _fetch_user_warranties_for_merge(
                cur, user_id, include_backup_extras=is_zip
            )

        max_rows = _BACKUP_MAX_ROWS if is_zip else 10000
        row_number = 1
        total_rows = 0
        new_count = 0
        existing_duplicate_count = 0
        intra_file_duplicate_count = 0
        failed_rows = []
        conflicts = []
        seen_in_file = {}
        matched_existing_ids = set()

        for row in csv_reader:
            row_number += 1
            total_rows += 1
            if total_rows > max_rows:
                return jsonify({'error': f'CSV import exceeds maximum of {max_rows} rows.'}), 400

            errors = []
            product_name = (row.get('ProductName') or '').strip()
            purchase_date_str = (row.get('PurchaseDate') or '').strip()
            is_lifetime = (row.get('IsLifetime') or 'false').strip().lower() == 'true'
            vendor = (row.get('Vendor') or '').strip()
            warranty_type = (row.get('WarrantyType') or '').strip()
            model_number = (row.get('ModelNumber') or '').strip() or None
            notes = (row.get('Notes') or '').strip() or None
            product_url = (row.get('ProductURL') or '').strip()
            expiration_date_str = (row.get('ExpirationDate') or '').strip()
            currency_str = (row.get('Currency') or '').strip().upper()

            if not product_name:
                errors.append('ProductName is required.')
            if len(product_name) > 255:
                errors.append('ProductName must be 255 characters or less.')
            if len(vendor) > 255:
                errors.append('Vendor must be 255 characters or less.')
            if len(warranty_type) > 255:
                errors.append('WarrantyType must be 255 characters or less.')
            if model_number and len(model_number) > 255:
                errors.append('ModelNumber must be 255 characters or less.')
            if not purchase_date_str:
                errors.append('PurchaseDate is required.')
            if product_url:
                try:
                    product_url = _validate_http_url(product_url, 'ProductURL')
                except ValueError as url_err:
                    errors.append(str(url_err))

            purchase_date = None
            if purchase_date_str:
                try:
                    purchase_date = parse_unambiguous_date(purchase_date_str)
                except ValueError as date_err:
                    errors.append(f'Invalid PurchaseDate format. {date_err}')

            warranty_duration_years = warranty_duration_months = warranty_duration_days = 0
            expiration_date = None
            if not is_lifetime:
                try:
                    warranty_duration_years = int((row.get('WarrantyDurationYears') or '0').strip() or 0)
                    warranty_duration_months = int((row.get('WarrantyDurationMonths') or '0').strip() or 0)
                    warranty_duration_days = int((row.get('WarrantyDurationDays') or '0').strip() or 0)
                    if min(warranty_duration_years, warranty_duration_months, warranty_duration_days) < 0:
                        errors.append('Warranty duration components cannot be negative.')
                    if warranty_duration_years > 999:
                        errors.append('WarrantyDurationYears must be 999 or less.')
                except ValueError:
                    errors.append('WarrantyDurationYears, WarrantyDurationMonths, WarrantyDurationDays must be valid numbers.')
                if not errors and purchase_date:
                    if warranty_duration_years or warranty_duration_months or warranty_duration_days:
                        try:
                            expiration_date = _add_warranty_duration(
                                purchase_date,
                                warranty_duration_years,
                                warranty_duration_months,
                                warranty_duration_days,
                            )
                        except (ValueError, OverflowError):
                            errors.append('Failed to calculate expiration date from duration components.')
                    elif expiration_date_str:
                        try:
                            expiration_date = parse_unambiguous_date(expiration_date_str)
                            if expiration_date < purchase_date:
                                errors.append('ExpirationDate cannot be before PurchaseDate.')
                        except ValueError as date_err:
                            errors.append(f'Invalid ExpirationDate format. {date_err}')
                    else:
                        errors.append('Either duration (Years, Months, Days) or an ExpirationDate is required unless IsLifetime is TRUE.')

            purchase_price = None
            purchase_price_str = (row.get('PurchasePrice') or '').strip()
            if purchase_price_str:
                try:
                    purchase_price = float(purchase_price_str)
                    if not math.isfinite(purchase_price) or purchase_price < 0:
                        errors.append('PurchasePrice cannot be negative.')
                    elif purchase_price >= 1e8:
                        errors.append('PurchasePrice exceeds maximum supported amount.')
                except ValueError:
                    errors.append('PurchasePrice must be a valid number.')

            serial_numbers = _parse_csv_list_field(row.get('SerialNumber'))
            if any(len(sn) > 255 for sn in serial_numbers):
                errors.append('SerialNumber entries must be 255 characters or less.')
            tag_names = _parse_csv_list_field(row.get('Tags'))
            if any(name.lower() not in existing_tags and len(name) > 50 for name in tag_names):
                errors.append('A tag name exceeds 50 characters.')

            if errors:
                failed_rows.append({'row': row_number, 'errors': errors})
                continue

            row_currency = currency_str if currency_str in _VALID_CURRENCIES else user_currency_code
            raw_incoming = {
                'id': None,
                'product_name': product_name,
                'purchase_date': purchase_date,
                'expiration_date': expiration_date,
                'is_lifetime': is_lifetime,
                'warranty_duration_years': warranty_duration_years,
                'warranty_duration_months': warranty_duration_months,
                'warranty_duration_days': warranty_duration_days,
                'purchase_price': purchase_price,
                'currency': row_currency,
                'vendor': vendor,
                'warranty_type': warranty_type,
                'model_number': model_number,
                'serial_numbers': serial_numbers,
                'tags': tag_names,
                'product_url': product_url,
                'notes': notes,
            }
            if is_zip:
                manifest_warranty = warranty_by_row.get(row_number) or {}
                source_wid = _hashable_manifest_id(manifest_warranty.get('source_warranty_id'))
                row_docs = documents_by_warranty.get(source_wid, []) if source_wid is not None else []
                row_claims = claims_by_warranty.get(source_wid, []) if source_wid is not None else []
                row_external = external_by_warranty.get(source_wid, []) if source_wid is not None else []
                doc_urls = sum(1 for k in ('invoice_url', 'manual_url', 'other_document_url') if manifest_warranty.get(k))
                paperless_links = sum(
                    1 for k in ('paperless_invoice_id', 'paperless_manual_id', 'paperless_photo_id', 'paperless_other_id')
                    if _parse_positive_pg_int(manifest_warranty.get(k)) is not None
                ) + sum(
                    1 for entry in row_external
                    if entry.get('document_type') == 'claim' and _parse_positive_pg_int(entry.get('paperless_document_id')) is not None
                )
                raw_incoming['is_archived'] = bool(manifest_warranty.get('is_archived') and _parse_backup_datetime(manifest_warranty.get('archived_at')))
                raw_incoming['is_voided'] = bool(_parse_backup_datetime(manifest_warranty.get('voided_at')))
                raw_incoming['attachments'] = {
                    'documents': len(row_docs),
                    'claims': len(row_claims),
                    'document_urls': doc_urls,
                    'paperless_links': paperless_links,
                }

            incoming_snap = normalize_warranty_snapshot(raw_incoming, include_backup_extras=is_zip)
            lower_key = (incoming_snap['product_name'].lower(), incoming_snap['purchase_date'])

            if lower_key in seen_in_file:
                earlier_row, earlier_snap = seen_in_file[lower_key]
                diff_fields = compute_differing_fields(earlier_snap, incoming_snap, include_backup_extras=is_zip)
                intra_file_duplicate_count += 1
                conflicts.append({
                    'row': row_number,
                    'conflict_type': 'intra_file',
                    'earlier_row': earlier_row,
                    'existing_warranty_id': None,
                    'product_name': incoming_snap['product_name'],
                    'purchase_date': incoming_snap['purchase_date'],
                    'identical': len(diff_fields) == 0,
                    'differing_fields': diff_fields,
                    'existing': earlier_snap,
                    'incoming': incoming_snap,
                })
            else:
                seen_in_file[lower_key] = (row_number, incoming_snap)
                existing_match = match_existing_warranty(
                    incoming_snap['product_name'],
                    purchase_date,
                    existing_by_exact,
                    existing_by_lower,
                )
                if existing_match is not None and existing_match['id'] not in matched_existing_ids:
                    matched_existing_ids.add(existing_match['id'])
                    diff_fields = compute_differing_fields(existing_match, incoming_snap, include_backup_extras=is_zip)
                    existing_duplicate_count += 1
                    conflicts.append({
                        'row': row_number,
                        'conflict_type': 'existing',
                        'earlier_row': None,
                        'existing_warranty_id': existing_match['id'],
                        'product_name': incoming_snap['product_name'],
                        'purchase_date': incoming_snap['purchase_date'],
                        'identical': len(diff_fields) == 0,
                        'differing_fields': diff_fields,
                        'existing': existing_match,
                        'incoming': incoming_snap,
                    })
                else:
                    new_count += 1

        return jsonify({
            'file_type': 'zip' if is_zip else 'csv',
            'total_rows': total_rows,
            'new_count': new_count,
            'conflict_count': len(conflicts),
            'existing_duplicate_count': existing_duplicate_count,
            'intra_file_duplicate_count': intra_file_duplicate_count,
            'error_count': len(failed_rows),
            'errors': failed_rows[:200],
            'conflicts': conflicts,
        }), 200
    except csv.Error as e:
        logger.error(f'CSV parsing error during import preview: {e}')
        return jsonify({
            'error': 'CSV file could not be parsed: a field exceeds the maximum allowed size.',
            'code': 'csv_field_too_large',
        }), 400
    except Exception as e:
        logger.error(f'Error previewing import: {e}')
        return jsonify({'error': 'Failed to analyze import file'}), 500
    finally:
        if conn:
            release_db_connection(conn)


@warranties_bp.route('/warranties/import/backup', methods=['POST'])
@token_required
def import_backup_zip():
    """Restore a Backup ZIP created by export_backup_zip."""
    conn = None
    saved_files = []
    try:
        upload = request.files.get('backup_file') or request.files.get('csv_file')
        if upload is None or not upload.filename:
            return jsonify({'error': 'No backup file provided'}), 400
        if not upload.filename.lower().endswith('.zip'):
            return jsonify({'error': 'Backup file must be a ZIP file'}), 400

        try:
            resolutions = parse_resolutions_payload(request.form.get('resolutions'), allow_backup_fields=True)
            default_duplicate_action = parse_default_duplicate_action(request.form.get('default_duplicate_action'))
        except ValueError as res_err:
            return jsonify({'error': str(res_err)}), 400

        try:
            archive = zipfile.ZipFile(upload.stream)
        except (zipfile.BadZipFile, zipfile.LargeZipFile, ValueError, OSError):
            return jsonify({'error': 'Backup file is not a valid ZIP file'}), 400

        max_total_bytes = int(current_app.config.get('BACKUP_MAX_TOTAL_BYTES') or _BACKUP_MAX_TOTAL_BYTES)
        remaining_bytes = [max_total_bytes]

        with archive:
            infos = [info for info in archive.infolist() if not info.is_dir()]
            if len(infos) > _BACKUP_MAX_MEMBERS:
                return jsonify({'error': 'Backup ZIP contains too many files'}), 400
            total_header_size = 0
            members = {}
            for info in infos:
                if not _backup_member_is_safe(info.filename):
                    return jsonify({'error': 'Backup ZIP contains an unsafe file path'}), 400
                if info.filename in members:
                    return jsonify({'error': 'Backup ZIP contains duplicate file paths'}), 400
                total_header_size += info.file_size
                if total_header_size > max_total_bytes:
                    return jsonify({'error': 'Backup ZIP is too large'}), 400
                members[info.filename] = info

            if 'warranties.csv' not in members or 'manifest.json' not in members:
                return jsonify({'error': 'Backup ZIP must contain warranties.csv and manifest.json'}), 400

            try:
                manifest = json.loads(
                    _read_backup_member(archive, members['manifest.json'], _BACKUP_MAX_MANIFEST_BYTES, total_budget=remaining_bytes).decode('utf-8')
                )
                csv_text = _read_backup_member(archive, members['warranties.csv'], _BACKUP_MAX_CSV_BYTES, total_budget=remaining_bytes).decode('utf-8-sig')
            except _BackupZipTooLargeError:
                return jsonify({'error': 'Backup ZIP is too large'}), 400
            except _BackupMemberTooLargeError:
                return jsonify({'error': 'Backup ZIP manifest or CSV is too large'}), 400
            except _BackupZipCorruptError:
                return jsonify({'error': 'Backup ZIP is corrupted or encrypted'}), 400
            except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
                return jsonify({'error': 'Backup ZIP manifest or CSV could not be read'}), 400

            if not isinstance(manifest, dict) or manifest.get('format') != 'warracker-backup-zip':
                return jsonify({'error': 'Backup ZIP format is not supported'}), 400

            for list_key in ('warranties', 'documents', 'claims', 'external_documents'):
                val = manifest.get(list_key)
                if val is not None and not isinstance(val, list):
                    return jsonify({'error': 'Backup ZIP manifest is malformed'}), 400

            manifest_warranties = manifest.get('warranties') or []
            manifest_documents = manifest.get('documents') or []
            manifest_claims = manifest.get('claims') or []
            manifest_external = manifest.get('external_documents') or []

            if len(manifest_documents) > _BACKUP_MAX_MANIFEST_DOCUMENTS or len(manifest_claims) > _BACKUP_MAX_MANIFEST_CLAIMS:
                return jsonify({'error': 'Backup ZIP manifest contains too many entries'}), 400

            csv_reader = csv.DictReader(io.StringIO(csv_text, newline=None))
            canonical = {h.lower(): h for h in BACKUP_CSV_HEADERS}
            csv_reader.fieldnames = [canonical.get((h or '').strip().lower(), (h or '').strip()) for h in (csv_reader.fieldnames or [])]
            if 'ProductName' not in csv_reader.fieldnames or 'PurchaseDate' not in csv_reader.fieldnames:
                return jsonify({'error': 'Backup CSV is missing required columns'}), 400

            warranty_by_row = {}
            for item in manifest_warranties:
                if not isinstance(item, dict):
                    continue
                row_num = item.get('csv_row_number')
                if isinstance(row_num, bool):
                    continue
                try:
                    warranty_by_row[int(row_num)] = item
                except (TypeError, ValueError):
                    continue
            documents_by_warranty = {}
            for item in manifest_documents:
                if not isinstance(item, dict):
                    continue
                wid_key = _hashable_manifest_id(item.get('warranty_id'))
                if wid_key is not None:
                    documents_by_warranty.setdefault(wid_key, []).append(item)
            claims_by_warranty = {}
            for item in manifest_claims:
                if not isinstance(item, dict):
                    continue
                wid_key = _hashable_manifest_id(item.get('source_warranty_id'))
                if wid_key is not None:
                    claims_by_warranty.setdefault(wid_key, []).append(item)
            external_by_warranty = {}
            for item in manifest_external:
                if not isinstance(item, dict):
                    continue
                wid_key = _hashable_manifest_id(item.get('warranty_id'))
                if wid_key is not None:
                    external_by_warranty.setdefault(wid_key, []).append(item)

            user_id = request.user['id']
            is_admin = request.user.get('is_admin', False)
            max_file_bytes = current_app.config.get('MAX_CONTENT_LENGTH') or 32 * 1024 * 1024
            conn = get_db_connection()
            conn.autocommit = False
            imported_count = 0
            updated_count = 0
            skipped_count = 0
            document_count = 0
            claim_count = 0
            skipped_documents = 0
            failed_rows = []
            deferred_old_files = []

            with conn.cursor() as cur:
                cur.execute('SELECT currency_symbol FROM user_preferences WHERE user_id = %s', (user_id,))
                currency_result = cur.fetchone()
                user_currency_code = symbol_to_currency_map.get(currency_result[0], 'USD') if currency_result else 'USD'
                cur.execute('SELECT id, LOWER(name) FROM tags WHERE user_id = %s', (user_id,))
                existing_tags = {name_lower: tag_id for tag_id, name_lower in cur.fetchall()}
                cur.execute('SELECT product_name, purchase_date FROM warranties WHERE user_id = %s', (user_id,))
                taken_name_date_pairs = set(cur.fetchall())
                next_suffix = {}
                seen_in_file_lower = set()
                if resolutions or default_duplicate_action != 'keep_both':
                    existing_by_id, existing_by_exact, existing_by_lower = _fetch_user_warranties_for_merge(
                        cur, user_id, include_backup_extras=True
                    )
                else:
                    existing_by_id = existing_by_exact = existing_by_lower = {}

                def get_or_create_tag(name, row_new_tags):
                    name_lower = name.lower()
                    if name_lower in existing_tags:
                        return existing_tags[name_lower]
                    if name_lower in row_new_tags:
                        return row_new_tags[name_lower]
                    cur.execute(
                        'INSERT INTO tags (name, color, user_id) VALUES (%s, %s, %s) RETURNING id',
                        (name, '#808080', user_id),
                    )
                    tag_id = cur.fetchone()[0]
                    row_new_tags[name_lower] = tag_id
                    return tag_id

                def copy_document(entry, infix, row_saved_files):
                    zip_path = entry.get('zip_path')
                    if not isinstance(zip_path, str):
                        return None
                    info = members.get(zip_path)
                    if info is None:
                        return None
                    raw_orig = entry.get('original_filename')
                    original_name = raw_orig.strip() if isinstance(raw_orig, str) and raw_orig.strip() else os.path.basename(zip_path)
                    if entry.get('document_type') == 'photo':
                        if not original_name.lower().endswith(_BACKUP_PHOTO_EXTENSIONS):
                            return None
                    elif not allowed_file(original_name):
                        return None
                    try:
                        data = _read_backup_member(archive, info, max_file_bytes, total_budget=remaining_bytes)
                    except _BackupMemberTooLargeError:
                        return None
                    safe_name = _safe_backup_filename(original_name)
                    filename = unique_upload_filename(safe_name, infix)
                    disk_path = os.path.join(current_app.config['UPLOAD_FOLDER'], filename)
                    with open(disk_path, 'wb') as out:
                        out.write(data)
                    row_saved_files.append(disk_path)
                    return os.path.join('uploads', filename)

                row_number = 1
                for row in csv_reader:
                    row_number += 1
                    if row_number - 1 > _BACKUP_MAX_ROWS:
                        failed_rows.append({'row': row_number, 'errors': [f'Backup CSV exceeds maximum of {_BACKUP_MAX_ROWS} rows.']})
                        break
                    errors = []
                    try:
                        product_name = (row.get('ProductName') or '').strip()
                        purchase_date_str = (row.get('PurchaseDate') or '').strip()
                        is_lifetime = (row.get('IsLifetime') or 'false').strip().lower() == 'true'
                        vendor = (row.get('Vendor') or '').strip()
                        warranty_type = (row.get('WarrantyType') or '').strip()
                        model_number = (row.get('ModelNumber') or '').strip() or None
                        notes = (row.get('Notes') or '').strip() or None
                        product_url = (row.get('ProductURL') or '').strip()
                        expiration_date_str = (row.get('ExpirationDate') or '').strip()
                        currency_str = (row.get('Currency') or '').strip().upper()

                        if not product_name:
                            errors.append('ProductName is required.')
                        if len(product_name) > 255 or len(vendor) > 255 or len(warranty_type) > 255 or (model_number and len(model_number) > 255):
                            errors.append('A text field exceeds 255 characters.')
                        if product_url:
                            try:
                                product_url = _validate_http_url(product_url, 'ProductURL')
                            except ValueError as url_err:
                                errors.append(str(url_err))
                        try:
                            purchase_date = parse_unambiguous_date(purchase_date_str)
                        except ValueError as date_err:
                            errors.append(f'Invalid PurchaseDate format. {date_err}')
                            purchase_date = None

                        warranty_duration_years = warranty_duration_months = warranty_duration_days = 0
                        expiration_date = None
                        if not is_lifetime:
                            try:
                                warranty_duration_years = int(row.get('WarrantyDurationYears') or 0)
                                warranty_duration_months = int(row.get('WarrantyDurationMonths') or 0)
                                warranty_duration_days = int(row.get('WarrantyDurationDays') or 0)
                                if min(warranty_duration_years, warranty_duration_months, warranty_duration_days) < 0:
                                    errors.append('Warranty duration components cannot be negative.')
                                if warranty_duration_years > 999:
                                    errors.append('WarrantyDurationYears must be 999 or less.')
                            except ValueError:
                                errors.append('WarrantyDurationYears, WarrantyDurationMonths, WarrantyDurationDays must be valid numbers.')
                            if not errors and purchase_date:
                                if warranty_duration_years or warranty_duration_months or warranty_duration_days:
                                    try:
                                        expiration_date = _add_warranty_duration(purchase_date, warranty_duration_years, warranty_duration_months, warranty_duration_days)
                                    except (ValueError, OverflowError):
                                        errors.append('Failed to calculate expiration date from duration components.')
                                elif expiration_date_str:
                                    try:
                                        expiration_date = parse_unambiguous_date(expiration_date_str)
                                        if expiration_date < purchase_date:
                                            errors.append('ExpirationDate cannot be before PurchaseDate.')
                                    except ValueError as date_err:
                                        errors.append(f'Invalid ExpirationDate format. {date_err}')
                                else:
                                    errors.append('Either duration or an ExpirationDate is required unless IsLifetime is TRUE.')

                        purchase_price = None
                        purchase_price_str = (row.get('PurchasePrice') or '').strip()
                        if purchase_price_str:
                            try:
                                purchase_price = float(purchase_price_str)
                                if not math.isfinite(purchase_price) or purchase_price < 0:
                                    errors.append('PurchasePrice must be a non-negative finite number.')
                                elif purchase_price >= 1e8:
                                    errors.append('PurchasePrice exceeds maximum supported amount.')
                            except ValueError:
                                errors.append('PurchasePrice must be a valid number.')

                        serial_numbers = _parse_csv_list_field(row.get('SerialNumber'))
                        if any(len(sn) > 255 for sn in serial_numbers):
                            errors.append('SerialNumber entries must be 255 characters or less.')
                        tag_names = _parse_csv_list_field(row.get('Tags'))
                        if any(name.lower() not in existing_tags and len(name) > 50 for name in tag_names):
                            errors.append('A tag name exceeds 50 characters.')

                        if errors:
                            failed_rows.append({'row': row_number, 'errors': errors})
                            continue

                        lower_key = (product_name.lower(), purchase_date.isoformat())
                        row_res = resolutions.get(row_number)
                        if row_res is None:
                            if lower_key in seen_in_file_lower:
                                row_res = {'action': 'keep_existing' if default_duplicate_action == 'keep_existing' else 'keep_both'}
                            elif default_duplicate_action != 'keep_both':
                                existing_match = match_existing_warranty(
                                    product_name, purchase_date, existing_by_exact, existing_by_lower
                                )
                                if existing_match is not None:
                                    if default_duplicate_action == 'keep_existing':
                                        row_res = {'action': 'keep_existing'}
                                    elif default_duplicate_action == 'overwrite':
                                        row_res = {'action': 'overwrite', 'target_id': existing_match['id']}

                        action = (row_res or {}).get('action', 'keep_both')
                        if action == 'keep_existing':
                            seen_in_file_lower.add(lower_key)
                            skipped_count += 1
                            continue

                        manifest_warranty = warranty_by_row.get(row_number) or {}
                        source_warranty_id = _hashable_manifest_id(manifest_warranty.get('source_warranty_id'))
                        row_currency = currency_str if currency_str in _VALID_CURRENCIES else user_currency_code

                        def validated_manifest_url(key):
                            value = manifest_warranty.get(key)
                            if not value or isinstance(value, (dict, list)):
                                return None
                            try:
                                return _validate_http_url(str(value), key)
                            except ValueError:
                                return None

                        row_new_tags = {}
                        row_saved_files = []
                        row_replaced_files = []
                        row_document_count = 0
                        row_claim_count = 0
                        row_skipped_documents = 0

                        document_columns = {
                            'invoice': 'invoice_path',
                            'manual': 'manual_path',
                            'other': 'other_document_path',
                            'photo': 'product_photo_path',
                        }
                        row_claims = claims_by_warranty.get(source_warranty_id, []) if source_warranty_id is not None else []
                        row_documents = documents_by_warranty.get(source_warranty_id, []) if source_warranty_id is not None else []
                        row_external = external_by_warranty.get(source_warranty_id, []) if source_warranty_id is not None else []

                        def attach_claims_and_docs(target_wid, *, dedupe_existing_claims=False, replaced_files=None):
                            nonlocal row_claim_count, row_document_count, row_skipped_documents
                            existing_claim_sigs = set()
                            if dedupe_existing_claims and row_claims:
                                cur.execute('''
                                    SELECT claim_date, status, COALESCE(claim_number, ''), COALESCE(description, ''), COALESCE(resolution, '')
                                    FROM warranty_claims
                                    WHERE warranty_id = %s
                                ''', (target_wid,))
                                existing_claim_sigs = set(cur.fetchall())

                            existing_doc_paths = {}
                            if replaced_files is not None and any(
                                entry.get('document_type') in document_columns for entry in row_documents
                            ):
                                cur.execute(
                                    'SELECT invoice_path, manual_path, other_document_path, product_photo_path '
                                    'FROM warranties WHERE id = %s AND user_id = %s',
                                    (target_wid, user_id),
                                )
                                existing_doc_row = cur.fetchone()
                                if existing_doc_row:
                                    existing_doc_paths = {
                                        'invoice': existing_doc_row[0],
                                        'manual': existing_doc_row[1],
                                        'other': existing_doc_row[2],
                                        'photo': existing_doc_row[3],
                                    }

                            claim_id_map = {}
                            for claim in row_claims:
                                status = claim.get('status') or 'Submitted'
                                if status not in _BACKUP_VALID_CLAIM_STATUSES:
                                    row_skipped_documents += 1
                                    continue
                                try:
                                    claim_date = parse_unambiguous_date(claim.get('claim_date')) if claim.get('claim_date') else date.today()
                                    resolution_date = parse_unambiguous_date(claim.get('resolution_date')) if claim.get('resolution_date') else None
                                except ValueError:
                                    row_skipped_documents += 1
                                    continue
                                claim_number = _coerce_optional_text(claim.get('claim_number'), max_len=255)
                                description = _coerce_optional_text(claim.get('description'))
                                resolution = _coerce_optional_text(claim.get('resolution'))
                                sig = (claim_date, status, claim_number or '', description or '', resolution or '')
                                if dedupe_existing_claims and sig in existing_claim_sigs:
                                    continue
                                cur.execute('''
                                    INSERT INTO warranty_claims (warranty_id, claim_date, status, claim_number, description, resolution, resolution_date)
                                    VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id
                                ''', (
                                    target_wid,
                                    claim_date,
                                    status,
                                    claim_number,
                                    description,
                                    resolution,
                                    resolution_date,
                                ))
                                inserted_claim_id = cur.fetchone()[0]
                                source_claim_key = _hashable_manifest_id(claim.get('source_claim_id'))
                                if source_claim_key is not None:
                                    claim_id_map[source_claim_key] = inserted_claim_id
                                existing_claim_sigs.add(sig)
                                row_claim_count += 1

                            attached_doc_types = set()
                            for entry in row_documents:
                                document_type = entry.get('document_type')
                                if document_type in document_columns:
                                    if document_type in attached_doc_types:
                                        row_skipped_documents += 1
                                        continue
                                    stored_path = copy_document(entry, f'{document_type}_', row_saved_files)
                                    if stored_path:
                                        cur.execute(
                                            f'UPDATE warranties SET {document_columns[document_type]} = %s WHERE id = %s AND user_id = %s',
                                            (stored_path, target_wid, user_id),
                                        )
                                        if replaced_files is not None:
                                            old_path = existing_doc_paths.get(document_type)
                                            if old_path and old_path != stored_path:
                                                replaced_files.append(old_path)
                                        attached_doc_types.add(document_type)
                                        row_document_count += 1
                                    else:
                                        row_skipped_documents += 1
                                elif document_type == 'claim':
                                    claim_key = _hashable_manifest_id(entry.get('claim_id'))
                                    new_claim_id = claim_id_map.get(claim_key) if claim_key is not None else None
                                    if not new_claim_id:
                                        row_skipped_documents += 1
                                        continue
                                    stored_path = copy_document(entry, 'claim_', row_saved_files)
                                    if stored_path:
                                        raw_orig = entry.get('original_filename')
                                        zip_path_str = entry.get('zip_path') if isinstance(entry.get('zip_path'), str) else ''
                                        display_name = (raw_orig.strip() if isinstance(raw_orig, str) and raw_orig.strip() else os.path.basename(zip_path_str) or 'document')[:255]
                                        cur.execute('''
                                            INSERT INTO claim_documents (claim_id, original_filename, file_path, paperless_document_id)
                                            VALUES (%s, %s, %s, NULL)
                                        ''', (new_claim_id, display_name, stored_path))
                                        row_document_count += 1
                                    else:
                                        row_skipped_documents += 1

                            for entry in row_external:
                                if entry.get('document_type') != 'claim':
                                    continue
                                claim_key = _hashable_manifest_id(entry.get('claim_id'))
                                new_claim_id = claim_id_map.get(claim_key) if claim_key is not None else None
                                paperless_id = _parse_positive_pg_int(entry.get('paperless_document_id'))
                                if new_claim_id and paperless_id is not None and user_can_link_paperless_document(cur, user_id, is_admin, paperless_id):
                                    raw_orig = entry.get('original_filename')
                                    display_name = (raw_orig.strip() if isinstance(raw_orig, str) and raw_orig.strip() else f'Paperless document {paperless_id}')[:255]
                                    cur.execute('''
                                        INSERT INTO claim_documents (claim_id, original_filename, file_path, paperless_document_id)
                                        VALUES (%s, %s, NULL, %s)
                                    ''', (new_claim_id, display_name, paperless_id))
                                    record_paperless_document_owner(cur, paperless_id, user_id)
                                    row_document_count += 1
                                else:
                                    row_skipped_documents += 1

                        if action in ('overwrite', 'merge'):
                            target_id = row_res['target_id']
                            existing_snap = existing_by_id.get(target_id)
                            if existing_snap is None:
                                failed_rows.append({'row': row_number, 'errors': ['Target warranty not found for merge.']})
                                continue
                            if action == 'merge' and not row_res.get('fields'):
                                seen_in_file_lower.add(lower_key)
                                skipped_count += 1
                                continue

                            incoming_snap = normalize_warranty_snapshot({
                                'id': None,
                                'product_name': product_name,
                                'purchase_date': purchase_date,
                                'expiration_date': expiration_date,
                                'is_lifetime': is_lifetime,
                                'warranty_duration_years': warranty_duration_years,
                                'warranty_duration_months': warranty_duration_months,
                                'warranty_duration_days': warranty_duration_days,
                                'purchase_price': purchase_price,
                                'currency': row_currency,
                                'vendor': vendor,
                                'warranty_type': warranty_type,
                                'model_number': model_number,
                                'serial_numbers': serial_numbers,
                                'tags': tag_names,
                                'product_url': product_url,
                                'notes': notes,
                                'is_archived': bool(manifest_warranty.get('is_archived') and _parse_backup_datetime(manifest_warranty.get('archived_at'))),
                                'is_voided': bool(_parse_backup_datetime(manifest_warranty.get('voided_at'))),
                            }, include_backup_extras=True)

                            cur.execute('SAVEPOINT backup_row')
                            try:
                                merged = _apply_warranty_merge_update(
                                    cur,
                                    user_id,
                                    target_id,
                                    existing_snap,
                                    incoming_snap,
                                    action,
                                    row_res.get('fields'),
                                    lambda name: get_or_create_tag(name, row_new_tags),
                                    include_backup_extras=True,
                                    reason='Updated via Backup ZIP import merge',
                                )
                                if merged is None:
                                    cur.execute('ROLLBACK TO SAVEPOINT backup_row')
                                    cur.execute('RELEASE SAVEPOINT backup_row')
                                    failed_rows.append({'row': row_number, 'errors': ['Target warranty not found for merge.']})
                                    continue

                                if merged['apply_status_flags']:
                                    cur.execute(
                                        'UPDATE warranties SET archived_at = %s, voided_at = %s WHERE id = %s AND user_id = %s',
                                        (
                                            _parse_backup_datetime(manifest_warranty.get('archived_at')) if manifest_warranty.get('is_archived') else None,
                                            _parse_backup_datetime(manifest_warranty.get('voided_at')),
                                            target_id,
                                            user_id,
                                        ),
                                    )

                                if merged['apply_attachments']:
                                    for url_col in ('invoice_url', 'manual_url', 'other_document_url'):
                                        valid_url = validated_manifest_url(url_col)
                                        if valid_url is not None:
                                            cur.execute(f'UPDATE warranties SET {url_col} = %s WHERE id = %s AND user_id = %s', (valid_url, target_id, user_id))
                                    for pl_col in ('paperless_invoice_id', 'paperless_manual_id', 'paperless_photo_id', 'paperless_other_id'):
                                        raw_pl_id = manifest_warranty.get(pl_col)
                                        pl_id = _parse_positive_pg_int(raw_pl_id)
                                        if pl_id is not None and user_can_link_paperless_document(cur, user_id, is_admin, pl_id):
                                            cur.execute(f'UPDATE warranties SET {pl_col} = %s WHERE id = %s AND user_id = %s', (pl_id, target_id, user_id))
                                            record_paperless_document_owner(cur, pl_id, user_id)
                                        elif raw_pl_id not in (None, ''):
                                            row_skipped_documents += 1
                                    attach_claims_and_docs(target_id, dedupe_existing_claims=True, replaced_files=row_replaced_files)

                                cur.execute('RELEASE SAVEPOINT backup_row')
                                existing_tags.update(row_new_tags)
                                saved_files.extend(row_saved_files)
                                deferred_old_files.extend(row_replaced_files)
                                taken_name_date_pairs.add((merged['product_name'], purchase_date))
                                existing_by_id[target_id] = normalize_warranty_snapshot({
                                    'id': target_id,
                                    'product_name': merged['product_name'],
                                    'purchase_date': existing_snap['purchase_date'],
                                    'expiration_date': merged['expiration_date'],
                                    'is_lifetime': merged['is_lifetime'],
                                    'warranty_duration_years': merged['warranty_duration_years'],
                                    'warranty_duration_months': merged['warranty_duration_months'],
                                    'warranty_duration_days': merged['warranty_duration_days'],
                                    'purchase_price': merged['purchase_price'],
                                    'currency': merged['currency'],
                                    'vendor': merged['vendor'],
                                    'warranty_type': merged['warranty_type'],
                                    'model_number': merged['model_number'],
                                    'serial_numbers': merged['serial_numbers'],
                                    'tags': merged['tags'],
                                    'product_url': merged['product_url'],
                                    'notes': merged['notes'],
                                }, include_backup_extras=True)
                                seen_in_file_lower.add(lower_key)
                                document_count += row_document_count
                                claim_count += row_claim_count
                                skipped_documents += row_skipped_documents
                                updated_count += 1
                            except (_BackupZipTooLargeError, _BackupZipCorruptError):
                                _cleanup_files(row_saved_files)
                                raise
                            except Exception as row_err:
                                logger.error(f'Error merging backup row {row_number}: {row_err}')
                                _cleanup_files(row_saved_files)
                                cur.execute('ROLLBACK TO SAVEPOINT backup_row')
                                cur.execute('RELEASE SAVEPOINT backup_row')
                                failed_rows.append({'row': row_number, 'errors': ['Internal processing error while importing row']})
                            continue

                        base_name = product_name
                        final_product_name = product_name
                        used_suffix_next = None
                        if (final_product_name, purchase_date) in taken_name_date_pairs:
                            suffix_index = next_suffix.get((base_name, purchase_date), 1)
                            while (f'{base_name} ({suffix_index})', purchase_date) in taken_name_date_pairs:
                                suffix_index += 1
                            final_product_name = f'{base_name} ({suffix_index})'
                            used_suffix_next = suffix_index + 1
                        if len(final_product_name) > 255:
                            failed_rows.append({'row': row_number, 'errors': ['ProductName must be 255 characters or less.']})
                            continue

                        paperless_values = {}
                        for key in ('paperless_invoice_id', 'paperless_manual_id', 'paperless_photo_id', 'paperless_other_id'):
                            raw_paperless_id = manifest_warranty.get(key)
                            paperless_id = _parse_positive_pg_int(raw_paperless_id)
                            if paperless_id is not None and user_can_link_paperless_document(cur, user_id, is_admin, paperless_id):
                                paperless_values[key] = paperless_id
                            else:
                                paperless_values[key] = None
                                if raw_paperless_id not in (None, ''):
                                    row_skipped_documents += 1

                        cur.execute('SAVEPOINT backup_row')
                        try:
                            cur.execute('''
                                INSERT INTO warranties (
                                    product_name, purchase_date, expiration_date, product_url, purchase_price, user_id,
                                    is_lifetime, vendor, warranty_type, warranty_duration_years, warranty_duration_months,
                                    warranty_duration_days, currency, notes, model_number, invoice_url, manual_url,
                                    other_document_url, paperless_invoice_id, paperless_manual_id, paperless_photo_id,
                                    paperless_other_id, archived_at, voided_at
                                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                                RETURNING id
                            ''', (
                                final_product_name, purchase_date, expiration_date, product_url, purchase_price, user_id,
                                is_lifetime, vendor, warranty_type, warranty_duration_years, warranty_duration_months,
                                warranty_duration_days, row_currency, notes, model_number,
                                validated_manifest_url('invoice_url'), validated_manifest_url('manual_url'),
                                validated_manifest_url('other_document_url'), paperless_values['paperless_invoice_id'],
                                paperless_values['paperless_manual_id'], paperless_values['paperless_photo_id'],
                                paperless_values['paperless_other_id'],
                                _parse_backup_datetime(manifest_warranty.get('archived_at')) if manifest_warranty.get('is_archived') else None,
                                _parse_backup_datetime(manifest_warranty.get('voided_at')),
                            ))
                            new_warranty_id = cur.fetchone()[0]
                            for paperless_id in paperless_values.values():
                                if paperless_id:
                                    record_paperless_document_owner(cur, paperless_id, user_id)
                            if serial_numbers:
                                execute_values(cur, 'INSERT INTO serial_numbers (warranty_id, serial_number) VALUES %s', [(new_warranty_id, sn) for sn in serial_numbers])
                            tag_ids = [get_or_create_tag(name, row_new_tags) for name in tag_names]
                            if tag_ids:
                                execute_values(cur, 'INSERT INTO warranty_tags (warranty_id, tag_id) VALUES %s ON CONFLICT (warranty_id, tag_id) DO NOTHING', [(new_warranty_id, tag_id) for tag_id in tag_ids])

                            attach_claims_and_docs(new_warranty_id, dedupe_existing_claims=False)

                            cur.execute('RELEASE SAVEPOINT backup_row')
                            existing_tags.update(row_new_tags)
                            saved_files.extend(row_saved_files)
                            taken_name_date_pairs.add((final_product_name, purchase_date))
                            seen_in_file_lower.add(lower_key)
                            if used_suffix_next is not None:
                                next_suffix[(base_name, purchase_date)] = used_suffix_next
                            document_count += row_document_count
                            claim_count += row_claim_count
                            skipped_documents += row_skipped_documents
                            imported_count += 1
                        except (_BackupZipTooLargeError, _BackupZipCorruptError):
                            _cleanup_files(row_saved_files)
                            raise
                        except Exception as row_err:
                            logger.error(f'Error importing backup row {row_number}: {row_err}')
                            _cleanup_files(row_saved_files)
                            cur.execute('ROLLBACK TO SAVEPOINT backup_row')
                            cur.execute('RELEASE SAVEPOINT backup_row')
                            failed_rows.append({'row': row_number, 'errors': ['Internal processing error while importing row']})
                    except (_BackupZipTooLargeError, _BackupZipCorruptError):
                        raise
                    except Exception as row_err:
                        logger.error(f'Error processing backup row {row_number}: {row_err}')
                        failed_rows.append({'row': row_number, 'errors': ['Internal processing error while importing row']})

            total_applied = imported_count + updated_count
            if total_applied == 0 and skipped_count == 0 and failed_rows:
                conn.rollback()
                _cleanup_files(saved_files)
                return jsonify({'error': 'Backup import failed. No warranties were imported.', 'success_count': 0, 'imported_count': 0, 'updated_count': 0, 'skipped_count': 0, 'failure_count': len(failed_rows), 'errors': failed_rows}), 400
            conn.commit()
            if deferred_old_files:
                try:
                    with conn.cursor() as cleanup_cur:
                        _delete_stored_files(cleanup_cur, deferred_old_files)
                    conn.rollback()
                except Exception as cleanup_err:
                    logger.error(f'Error cleaning up replaced backup files: {cleanup_err}')
            return jsonify({
                'message': 'Backup imported.',
                'success_count': total_applied,
                'imported_count': imported_count,
                'updated_count': updated_count,
                'skipped_count': skipped_count,
                'failure_count': len(failed_rows),
                'document_count': document_count,
                'claim_count': claim_count,
                'skipped_documents': skipped_documents,
                'errors': failed_rows,
            }), 200
    except _BackupZipTooLargeError:
        if conn:
            conn.rollback()
        _cleanup_files(saved_files)
        return jsonify({'error': 'Backup ZIP is too large'}), 400
    except _BackupZipCorruptError:
        if conn:
            conn.rollback()
        _cleanup_files(saved_files)
        return jsonify({'error': 'Backup ZIP is corrupted or encrypted'}), 400
    except Exception as e:
        if conn:
            conn.rollback()
        _cleanup_files(saved_files)
        logger.error(f'Error importing backup ZIP: {e}')
        return jsonify({'error': 'Failed to import backup'}), 500
    finally:
        if conn:
            release_db_connection(conn)


@warranties_bp.route('/warranties', methods=['GET'])
@token_required
def get_warranties():
    conn = None
    try:
        user_id = request.user['id']
        include_archived = request.args.get('include_archived', '').lower() == 'true'

        conn = get_db_connection()
        conn.autocommit = True
        with conn.cursor() as cur:
            # Always fetch warranties belonging to the logged-in user
            if include_archived:
                cur.execute('''
                    SELECT
                        w.id, w.product_name, w.purchase_date, w.expiration_date, w.invoice_path, w.manual_path, w.other_document_path, w.product_url, w.notes,
                        w.purchase_price, w.user_id, w.created_at, w.updated_at, w.is_lifetime, w.vendor, w.warranty_type,
                        w.warranty_duration_years, w.warranty_duration_months, w.warranty_duration_days, w.product_photo_path, w.currency,
                        w.paperless_invoice_id, w.paperless_manual_id, w.paperless_photo_id, w.paperless_other_id,
                        w.invoice_url, w.manual_url, w.other_document_url, w.model_number, w.voided_at,
                        (w.archived_at IS NOT NULL) AS is_archived
                    FROM warranties w
                    WHERE w.user_id = %s
                    ORDER BY (w.archived_at IS NOT NULL) ASC, w.is_lifetime ASC, w.expiration_date NULLS LAST, w.product_name
                ''', (user_id,))
            else:
                cur.execute('''
                    SELECT
                        w.id, w.product_name, w.purchase_date, w.expiration_date, w.invoice_path, w.manual_path, w.other_document_path, w.product_url, w.notes,
                        w.purchase_price, w.user_id, w.created_at, w.updated_at, w.is_lifetime, w.vendor, w.warranty_type,
                        w.warranty_duration_years, w.warranty_duration_months, w.warranty_duration_days, w.product_photo_path, w.currency,
                        w.paperless_invoice_id, w.paperless_manual_id, w.paperless_photo_id, w.paperless_other_id,
                        w.invoice_url, w.manual_url, w.other_document_url, w.model_number, w.voided_at
                    FROM warranties w
                    WHERE w.user_id = %s AND w.archived_at IS NULL
                    ORDER BY w.is_lifetime ASC, w.expiration_date NULLS LAST, w.product_name
                ''', (user_id,))

            warranties = cur.fetchall()
            columns = [desc[0] for desc in cur.description]
            warranties_list = _hydrate_warranty_rows(cur, warranties, columns)

            return jsonify(warranties_list)
    except Exception as e:
        current_app.logger.error(f"Error retrieving warranties: {e}")
        return jsonify({"error": "Failed to retrieve warranties"}), 500
    finally:
        if conn:
            release_db_connection(conn)

@warranties_bp.route('/warranties/archived', methods=['GET'])
@token_required
def get_archived_warranties():
    conn = None
    try:
        user_id = request.user['id']

        conn = get_db_connection()
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute('''
                SELECT
                    w.id, w.product_name, w.purchase_date, w.expiration_date, w.invoice_path, w.manual_path, w.other_document_path, w.product_url, w.notes,
                    w.purchase_price, w.user_id, w.created_at, w.updated_at, w.is_lifetime, w.vendor, w.warranty_type,
                    w.warranty_duration_years, w.warranty_duration_months, w.warranty_duration_days, w.product_photo_path, w.currency,
                    w.paperless_invoice_id, w.paperless_manual_id, w.paperless_photo_id, w.paperless_other_id,
                    w.invoice_url, w.manual_url, w.other_document_url, w.model_number, w.voided_at
                FROM warranties w
                WHERE w.user_id = %s AND w.archived_at IS NOT NULL
                ORDER BY w.archived_at DESC NULLS LAST, w.updated_at DESC NULLS LAST, w.product_name
            ''', (user_id,))

            warranties = cur.fetchall()
            columns = [desc[0] for desc in cur.description]
            warranties_list = _hydrate_warranty_rows(cur, warranties, columns)

            return jsonify(warranties_list)
    except Exception as e:
        current_app.logger.error(f"Error retrieving archived warranties: {e}")
        return jsonify({"error": "Failed to retrieve archived warranties"}), 500
    finally:
        if conn:
            release_db_connection(conn)

@warranties_bp.route('/warranties', methods=['POST'])
@token_required
def add_warranty():
    conn = None
    try:
        # Validate input data
        if not request.form.get('product_name', '').strip():
            return jsonify({"error": "Product name is required"}), 400

        if len(request.form.get('product_name')) > 255:
            return jsonify({"error": "Product name must be 255 characters or less",
                            "code": "product_name_too_long"}), 400

        for serial_number in request.form.getlist('serial_numbers[]'):
            if len(serial_number) > 255:
                return jsonify({"error": "Serial number must be 255 characters or less",
                                "code": "serial_number_too_long"}), 400
            
        if not request.form.get('purchase_date'):
            return jsonify({"error": "Purchase date is required"}), 400

        # Handle lifetime warranty
        is_lifetime = request.form.get('is_lifetime', 'false').lower() == 'true'
        expiration_date = None
        warranty_duration_years = 0
        warranty_duration_months = 0
        warranty_duration_days = 0

        if not is_lifetime:
            # Check if exact expiration date is provided
            exact_expiration_date = request.form.get('exact_expiration_date')
            
            if exact_expiration_date:
                # Use exact expiration date provided by user
                try:
                    expiration_date = datetime.strptime(exact_expiration_date, '%Y-%m-%d').date()
                    logger.info(f"Using exact expiration date: {expiration_date}")
                    # Set duration fields to 0 when using exact date
                    warranty_duration_years = 0
                    warranty_duration_months = 0
                    warranty_duration_days = 0
                except ValueError:
                    return jsonify({"error": "Invalid exact expiration date format. Use YYYY-MM-DD"}), 400
            else:
                # Use duration-based calculation (existing logic)
                try:
                    # Handle empty strings explicitly, default to 0
                    years_str = request.form.get('warranty_duration_years', '0')
                    months_str = request.form.get('warranty_duration_months', '0')
                    days_str = request.form.get('warranty_duration_days', '0')
                    
                    warranty_duration_years = int(years_str) if years_str else 0
                    warranty_duration_months = int(months_str) if months_str else 0
                    warranty_duration_days = int(days_str) if days_str else 0

                    if warranty_duration_years < 0 or warranty_duration_months < 0 or warranty_duration_days < 0:
                        return jsonify({"error": "Warranty duration components cannot be negative."}), 400
                    if warranty_duration_years == 0 and warranty_duration_months == 0 and warranty_duration_days == 0:
                        return jsonify({"error": "Warranty duration must be specified for non-lifetime warranties."}), 400
                    if warranty_duration_years > 999:
                         return jsonify({"error": "Warranty years must be 999 or less"}), 400

                except ValueError:
                    return jsonify({"error": "Warranty duration components must be valid numbers."}), 400
        
        # Process the data
        product_name = request.form['product_name']
        purchase_date_str = request.form['purchase_date']
        serial_numbers = request.form.getlist('serial_numbers[]')
        product_url = request.form.get('product_url', '')
        user_id = request.user['id']
        notes = request.form.get('notes', '')
        vendor = request.form.get('vendor', None)
        warranty_type = request.form.get('warranty_type', None)
        model_number = request.form.get('model_number', None)
        
        # Get URL fields for documents and validate HTTP(S) schemes (M-01)
        invoice_url = request.form.get('invoice_url', None)
        manual_url = request.form.get('manual_url', None)
        other_document_url = request.form.get('other_document_url', None)
        try:
            product_url = _validate_http_url(product_url, "Product URL")
            invoice_url = _validate_http_url(invoice_url, "Invoice URL")
            manual_url = _validate_http_url(manual_url, "Manual URL")
            other_document_url = _validate_http_url(other_document_url, "Other document URL")
        except ValueError as url_err:
            return jsonify({"error": str(url_err)}), 400
        
        # Get tag IDs if provided
        tag_ids = []
        if request.form.get('tag_ids'):
            try:
                tag_ids = json.loads(request.form.get('tag_ids'))
                if not isinstance(tag_ids, list):
                    return jsonify({"error": "tag_ids must be a JSON array"}), 400
            except json.JSONDecodeError:
                return jsonify({"error": "tag_ids must be a valid JSON array"}), 400
        
        # Handle purchase price (optional; reject NaN/Infinity/negative/overflow)
        purchase_price = None
        if request.form.get('purchase_price'):
            try:
                purchase_price = _parse_purchase_price(request.form.get('purchase_price'))
            except ValueError as price_err:
                return jsonify({"error": str(price_err)}), 400
        
        # Handle currency (optional, defaults to the user's preferred currency)
        currency = request.form.get('currency') or get_user_currency_code(user_id)
        # Validate currency code
        valid_currencies = [
            'USD', 'EUR', 'GBP', 'JPY', 'CNY', 'INR', 'KRW', 'CHF', 'CAD', 'AUD',
            'SEK', 'NOK', 'DKK', 'PLN', 'CZK', 'HUF', 'BGN', 'RON', 'HRK', 'RUB',
            'BRL', 'MXN', 'ARS', 'CLP', 'COP', 'PEN', 'VES', 'ZAR', 'EGP', 'NGN',
            'KES', 'GHS', 'MAD', 'TND', 'AED', 'SAR', 'QAR', 'KWD', 'BHD', 'OMR',
            'JOD', 'LBP', 'ILS', 'TRY', 'IRR', 'PKR', 'BDT', 'LKR', 'NPR', 'BTN',
            'MMK', 'THB', 'VND', 'LAK', 'KHR', 'MYR', 'SGD', 'IDR', 'PHP', 'TWD',
            'HKD', 'MOP', 'KPW', 'MNT', 'KZT', 'UZS', 'TJS', 'KGS', 'TMT', 'AFN',
            'AMD', 'AZN', 'GEL', 'MDL', 'UAH', 'BYN', 'RSD', 'MKD', 'ALL', 'BAM',
            'ISK', 'FJD', 'PGK', 'SBD', 'TOP', 'VUV', 'WST', 'XPF', 'NZD'
        ]
        if currency not in valid_currencies:
            return jsonify({"error": f"Invalid currency code: {currency}"}), 400
        
        try:
            purchase_date = datetime.strptime(purchase_date_str, '%Y-%m-%d').date()
        except ValueError:
            return jsonify({"error": "Invalid date format. Use YYYY-MM-DD"}), 400
            
        # Calculate expiration date only if not lifetime
        if not is_lifetime:
            # Check if exact expiration date is provided
            exact_expiration_date = request.form.get('exact_expiration_date')
            
            if exact_expiration_date:
                # Use exact expiration date provided by user
                try:
                    expiration_date = datetime.strptime(exact_expiration_date, '%Y-%m-%d').date()
                    logger.info(f"Using exact expiration date: {expiration_date}")
                except ValueError:
                    return jsonify({"error": "Invalid exact expiration date format. Use YYYY-MM-DD"}), 400
            elif warranty_duration_years > 0 or warranty_duration_months > 0 or warranty_duration_days > 0:
                # Use duration-based calculation
                try:
                    expiration_date = purchase_date + relativedelta(
                        years=warranty_duration_years,
                        months=warranty_duration_months,
                        days=warranty_duration_days
                    )
                    logger.info(f"Calculated expiration date: {expiration_date} from years={warranty_duration_years}, months={warranty_duration_months}, days={warranty_duration_days}")
                except Exception as calc_err:
                    logger.error(f"Error calculating expiration date: {calc_err}")
                    return jsonify({"error": "Failed to calculate expiration date from duration components"}), 500
            else:
                # Neither exact date nor duration provided
                return jsonify({"error": "Either exact expiration date or warranty duration must be specified for non-lifetime warranties."}), 400

        # Expiration date cannot precede the purchase date
        if expiration_date is not None and expiration_date < purchase_date:
            return jsonify({"error": "Expiration date cannot be before purchase date",
                            "code": "expiration_before_purchase"}), 400

        # Handle Paperless-ngx document IDs if provided (check before file uploads)
        paperless_invoice_id = request.form.get('paperless_invoice_id')
        paperless_manual_id = request.form.get('paperless_manual_id')
        paperless_photo_id = request.form.get('paperless_photo_id')
        paperless_other_id = request.form.get('paperless_other_id')

        # Convert empty strings to None for database insertion
        paperless_invoice_id = int(paperless_invoice_id) if paperless_invoice_id and paperless_invoice_id.strip() else None
        paperless_manual_id = int(paperless_manual_id) if paperless_manual_id and paperless_manual_id.strip() else None
        paperless_photo_id = int(paperless_photo_id) if paperless_photo_id and paperless_photo_id.strip() else None
        paperless_other_id = int(paperless_other_id) if paperless_other_id and paperless_other_id.strip() else None

        # A Paperless document may only be linked by the user who owns it in
        # Warracker; naming another user's document id used to be enough to
        # download it afterwards (GHSA-fv62-3hrm-gf83). Unclaimed documents
        # are claimed by the first user who links them.
        _paperless_ids = [pid for pid in (paperless_invoice_id, paperless_manual_id,
                                          paperless_photo_id, paperless_other_id) if pid is not None]
        if _paperless_ids:
            _vconn = get_db_connection()
            try:
                with _vconn.cursor() as _vcur:
                    for _pid in _paperless_ids:
                        if not user_can_link_paperless_document(
                                _vcur, user_id, request.user.get('is_admin', False), _pid):
                            return jsonify({"error": "You are not authorized to link one of the specified Paperless documents",
                                            "code": "paperless_document_not_owned"}), 403
            finally:
                release_db_connection(_vconn)

        # Track every file written to UPLOAD_FOLDER so any later validation or
        # DB failure cleans them up instead of leaving orphaned files on disk.
        newly_saved_files = []

        def _cleanup_new_files():
            for saved_path in newly_saved_files:
                try:
                    if os.path.exists(saved_path):
                        os.remove(saved_path)
                except OSError as cleanup_err:
                    logger.error(f"Error cleaning up newly saved file {saved_path}: {cleanup_err}")

        # Handle invoice file upload (only if not stored in Paperless-ngx)
        db_invoice_path = None
        if not paperless_invoice_id and 'invoice' in request.files:
            invoice = request.files['invoice']
            if invoice.filename != '':
                if not allowed_file(invoice.filename):
                    _cleanup_new_files()
                    return jsonify({"error": "File type not allowed. Use PDF, PNG, JPG, or JPEG"}), 400
                    
                filename = unique_upload_filename(invoice.filename)
                invoice_path = os.path.join(current_app.config['UPLOAD_FOLDER'], filename)
                
                logger.info(f"Attempting to save invoice to: {invoice_path}")
                try:
                    invoice.save(invoice_path)
                    newly_saved_files.append(invoice_path)
                    db_invoice_path = os.path.join('uploads', filename)
                    logger.info(f"Successfully saved invoice: {db_invoice_path}")
                except Exception as e:
                    logger.error(f"Error saving invoice {filename} to {invoice_path}: {e}")
                    _cleanup_new_files()
                    return jsonify({"error": "Failed to save invoice."}), 500
        elif paperless_invoice_id:
            logger.info(f"Invoice stored in Paperless-ngx with ID: {paperless_invoice_id}")
        
        # Handle manual file upload (only if not stored in Paperless-ngx)
        db_manual_path = None
        if not paperless_manual_id and 'manual' in request.files:
            manual = request.files['manual']
            if manual.filename != '':
                if not allowed_file(manual.filename):
                    _cleanup_new_files()
                    return jsonify({"error": "File type not allowed. Use PDF, PNG, JPG, or JPEG"}), 400
                    
                filename = unique_upload_filename(manual.filename, "manual_")
                manual_path = os.path.join(current_app.config['UPLOAD_FOLDER'], filename)
                logger.info(f"Attempting to save manual to: {manual_path}")
                try:
                    manual.save(manual_path)
                    newly_saved_files.append(manual_path)
                    db_manual_path = os.path.join('uploads', filename)
                    logger.info(f"Successfully saved manual: {db_manual_path}")
                except Exception as e:
                    logger.error(f"Error saving manual {filename} to {manual_path}: {e}")
                    _cleanup_new_files()
                    return jsonify({"error": "Failed to save manual."}), 500
        elif paperless_manual_id:
            logger.info(f"Manual stored in Paperless-ngx with ID: {paperless_manual_id}")
        
        # Handle other_document file upload (only if not stored in Paperless-ngx)
        db_other_document_path = None
        if not paperless_other_id and 'other_document' in request.files:
            other_document = request.files['other_document']
            if other_document.filename != '':
                if not allowed_file(other_document.filename):
                    _cleanup_new_files()
                    return jsonify({"error": "File type not allowed for other document. Use PDF, PNG, JPG, JPEG, ZIP, or RAR"}), 400
                    
                filename = unique_upload_filename(other_document.filename, "other_")
                other_document_path_on_disk = os.path.join(current_app.config['UPLOAD_FOLDER'], filename)
                logger.info(f"Attempting to save other_document to: {other_document_path_on_disk}")
                try:
                    other_document.save(other_document_path_on_disk)
                    newly_saved_files.append(other_document_path_on_disk)
                    db_other_document_path = os.path.join('uploads', filename)
                    logger.info(f"Successfully saved other_document: {db_other_document_path}")
                except Exception as e:
                    logger.error(f"Error saving other_document {filename} to {other_document_path_on_disk}: {e}")
                    _cleanup_new_files()
                    return jsonify({"error": "Failed to save other_document."}), 500
        elif paperless_other_id:
            logger.info(f"Other document stored in Paperless-ngx with ID: {paperless_other_id}")

        # Handle product photo file upload (only if not stored in Paperless-ngx)
        db_product_photo_path = None
        if not paperless_photo_id and 'product_photo' in request.files:
            product_photo = request.files['product_photo']
            if product_photo.filename != '':
                # Check if it's an image file
                if not (product_photo.filename.lower().endswith(('.png', '.jpg', '.jpeg', '.webp', '.gif'))):
                    _cleanup_new_files()
                    return jsonify({"error": "Product photo must be an image file (PNG, JPG, JPEG, WEBP, GIF)"}), 400
                    
                filename = unique_upload_filename(product_photo.filename, "photo_")
                product_photo_path_on_disk = os.path.join(current_app.config['UPLOAD_FOLDER'], filename)
                logger.info(f"Attempting to save product_photo to: {product_photo_path_on_disk}")
                try:
                    product_photo.save(product_photo_path_on_disk)
                    newly_saved_files.append(product_photo_path_on_disk)
                    db_product_photo_path = os.path.join('uploads', filename)
                    logger.info(f"Successfully saved product_photo: {db_product_photo_path}")
                except Exception as e:
                    logger.error(f"Error saving product_photo {filename} to {product_photo_path_on_disk}: {e}")
                    _cleanup_new_files()
                    return jsonify({"error": "Failed to save product_photo."}), 500
        elif paperless_photo_id:
            logger.info(f"Product photo stored in Paperless-ngx with ID: {paperless_photo_id}")

        # Product photo by URL (#207): only when no file was uploaded and the
        # photo is not coming from Paperless. The image is downloaded once and
        # stored like an upload, so every later view uses the normal path.
        product_photo_url = (request.form.get('product_photo_url') or '').strip()
        if not db_product_photo_path and not paperless_photo_id and product_photo_url:
            try:
                photo_bytes, photo_ext = download_product_photo(product_photo_url)
            except ValueError as e:
                _cleanup_new_files()
                return jsonify({"error": str(e)}), 400
            filename = unique_upload_filename(f"downloaded{photo_ext}", "photo_")
            product_photo_path_on_disk = os.path.join(current_app.config['UPLOAD_FOLDER'], filename)
            try:
                with open(product_photo_path_on_disk, 'wb') as fh:
                    fh.write(photo_bytes)
                newly_saved_files.append(product_photo_path_on_disk)
                db_product_photo_path = os.path.join('uploads', filename)
                logger.info(f"Successfully saved product_photo from URL: {db_product_photo_path}")
            except Exception as e:
                logger.error(f"Error saving product_photo from URL {filename}: {e}")
                _cleanup_new_files()
                return jsonify({"error": "Failed to save product_photo."}), 500



        # Save to database
        try:
            conn = get_db_connection()
            with conn.cursor() as cur:
                # Insert warranty
                cur.execute('''
                    INSERT INTO warranties (
                        product_name, purchase_date, expiration_date, 
                        invoice_path, manual_path, other_document_path, product_url, purchase_price, user_id, is_lifetime, notes, vendor, warranty_type,
                        warranty_duration_years, warranty_duration_months, warranty_duration_days, product_photo_path, currency,
                        paperless_invoice_id, paperless_manual_id, paperless_photo_id, paperless_other_id,
                        invoice_url, manual_url, other_document_url, model_number
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING id
                ''', (
                    product_name, purchase_date, expiration_date,
                    db_invoice_path, db_manual_path, db_other_document_path, product_url, purchase_price, user_id, is_lifetime, notes, vendor, warranty_type,
                    warranty_duration_years, warranty_duration_months, warranty_duration_days, db_product_photo_path, currency,
                    paperless_invoice_id, paperless_manual_id, paperless_photo_id, paperless_other_id,
                    invoice_url, manual_url, other_document_url, model_number
                ))
                warranty_id = cur.fetchone()[0]

                # Claim ownership of any Paperless documents linked above
                for _pid in (paperless_invoice_id, paperless_manual_id,
                             paperless_photo_id, paperless_other_id):
                    if _pid is not None:
                        record_paperless_document_owner(cur, _pid, user_id)

                # Insert serial numbers
                if serial_numbers:
                    for serial_number in serial_numbers:
                        if serial_number.strip():  # Only insert non-empty serial numbers
                            cur.execute('''
                                INSERT INTO serial_numbers (warranty_id, serial_number)
                                VALUES (%s, %s)
                            ''', (warranty_id, serial_number.strip()))
                
                # Insert tags if provided
                if tag_ids:
                    for tag_id in tag_ids:
                        # Verify tag exists and belongs to this user (FILE-03):
                        # linking another user's tag by ID disclosed its name
                        # and color. The tag picker only ever shows own tags.
                        cur.execute('SELECT id FROM tags WHERE id = %s AND user_id = %s', (tag_id, user_id))
                        if cur.fetchone():
                            cur.execute('''
                                INSERT INTO warranty_tags (warranty_id, tag_id)
                                VALUES (%s, %s)
                            ''', (warranty_id, tag_id))
                        else:
                            logger.warning(f"Skipping non-existent or foreign tag ID: {tag_id}")
                
                conn.commit()
        except Exception:
            _cleanup_new_files()
            raise
            
        return jsonify({
            'message': 'Warranty added successfully',
            'id': warranty_id
        }), 201
        
    except RequestEntityTooLarge:
        # Let the app-wide 413 handler produce the JSON response
        raise
    except Exception as e:
        logger.error(f"Error adding warranty: {e}")
        if conn:
            conn.rollback()
        return jsonify({"error": "Failed to add warranty"}), 500
    finally:
        if conn:
            release_db_connection(conn) 

@warranties_bp.route('/warranties/<int:warranty_id>/archive', methods=['PATCH'])
@token_required
def toggle_archive_warranty(warranty_id):
    conn = None
    try:
        user_id = request.user['id']
        is_admin = request.user.get('is_admin', False)

        if not request.is_json:
            return jsonify({"error": "Request must be JSON"}), 400
        data = request.get_json(silent=True)
        if not data:
            return jsonify({"error": "Request body must be valid JSON"}), 400
        archived_flag = data.get('archived')
        if archived_flag is None:
            return jsonify({"error": "Missing 'archived' boolean in request body"}), 400

        conn = get_db_connection()
        with conn.cursor() as cur:
            # Ensure warranty exists and belongs to user unless admin
            if is_admin:
                cur.execute('SELECT id FROM warranties WHERE id = %s', (warranty_id,))
            else:
                cur.execute('SELECT id FROM warranties WHERE id = %s AND user_id = %s', (warranty_id, user_id))
            row = cur.fetchone()
            if not row:
                return jsonify({"error": "Warranty not found or permission denied"}), 404

            if archived_flag is True:
                cur.execute('UPDATE warranties SET archived_at = NOW(), updated_at = NOW() WHERE id = %s', (warranty_id,))
            else:
                cur.execute('UPDATE warranties SET archived_at = NULL, updated_at = NOW() WHERE id = %s', (warranty_id,))

            conn.commit()

        return jsonify({"message": "Archive status updated", "archived": bool(archived_flag)})
    except Exception as e:
        current_app.logger.error(f"Error toggling archive status: {e}")
        if conn:
            conn.rollback()
        return jsonify({"error": "Failed to update archive status"}), 500
    finally:
        if conn:
            release_db_connection(conn)

@warranties_bp.route('/warranties/<int:warranty_id>/void', methods=['PATCH'])
@token_required
def toggle_void_warranty(warranty_id):
    """Manually terminate (void) or restore a warranty (issue #250).

    Voiding marks the warranty inactive without deleting it or changing its
    expiration date. Voided warranties stay in the list with a Void status,
    and are excluded from totals, active counts, and expiry notifications.
    """
    conn = None
    try:
        user_id = request.user['id']
        is_admin = request.user.get('is_admin', False)

        if not request.is_json:
            return jsonify({"error": "Request must be JSON"}), 400
        data = request.get_json(silent=True)
        if not data:
            return jsonify({"error": "Request body must be valid JSON"}), 400
        voided_flag = data.get('voided')
        if voided_flag is None:
            return jsonify({"error": "Missing 'voided' boolean in request body"}), 400

        conn = get_db_connection()
        with conn.cursor() as cur:
            # Ensure warranty exists and belongs to user unless admin
            if is_admin:
                cur.execute('SELECT id FROM warranties WHERE id = %s', (warranty_id,))
            else:
                cur.execute('SELECT id FROM warranties WHERE id = %s AND user_id = %s', (warranty_id, user_id))
            row = cur.fetchone()
            if not row:
                return jsonify({"error": "Warranty not found or permission denied"}), 404

            if voided_flag is True:
                cur.execute('UPDATE warranties SET voided_at = NOW(), updated_at = NOW() WHERE id = %s', (warranty_id,))
            else:
                cur.execute('UPDATE warranties SET voided_at = NULL, updated_at = NOW() WHERE id = %s', (warranty_id,))

            conn.commit()

        return jsonify({"message": "Void status updated", "voided": bool(voided_flag)})
    except Exception as e:
        current_app.logger.error(f"Error toggling void status: {e}")
        if conn:
            conn.rollback()
        return jsonify({"error": "Failed to update void status"}), 500
    finally:
        if conn:
            release_db_connection(conn)

@warranties_bp.route('/warranties/<int:warranty_id>', methods=['DELETE'])
@token_required
def delete_warranty(warranty_id):
    conn = None
    try:
        user_id = request.user['id']
        is_admin = request.user['is_admin']
        
        conn = get_db_connection()
        with conn.cursor() as cur:
            # Verify ownership and collect file paths in a single query
            if is_admin:
                cur.execute(
                    'SELECT invoice_path, manual_path, other_document_path, product_photo_path '
                    'FROM warranties WHERE id = %s',
                    (warranty_id,),
                )
            else:
                cur.execute(
                    'SELECT invoice_path, manual_path, other_document_path, product_photo_path '
                    'FROM warranties WHERE id = %s AND user_id = %s',
                    (warranty_id, user_id),
                )
                
            result = cur.fetchone()
            
            if not result:
                return jsonify({"error": "Warranty not found or you don't have permission to delete it"}), 404
            
            file_paths = [p for p in result if p]

            # Claim document files (issue #148) — the rows cascade on delete,
            # so collect their paths first
            cur.execute('''
                SELECT d.file_path FROM claim_documents d
                JOIN warranty_claims c ON d.claim_id = c.id
                WHERE c.warranty_id = %s AND d.file_path IS NOT NULL
            ''', (warranty_id,))
            file_paths.extend(row[0] for row in cur.fetchall())

            # Delete the warranty from database
            cur.execute('DELETE FROM warranties WHERE id = %s', (warranty_id,))
            conn.commit()
            
            if file_paths:
                _delete_stored_files(cur, file_paths)

            return jsonify({"message": "Warranty deleted successfully"}), 200
            
    except Exception as e:
        logger.error(f"Error deleting warranty: {e}")
        if conn:
            conn.rollback()
        return jsonify({"error": "Failed to delete warranty"}), 500
    finally:
        if conn:
            release_db_connection(conn) 

@warranties_bp.route('/warranties/<int:warranty_id>', methods=['PUT'])
@token_required
def update_warranty(warranty_id):
    # --- Log function entry ---
    logger.info(f"Entering update_warranty function for ID: {warranty_id}") 
    conn = None
    try:
        user_id = request.user['id']
        is_admin = request.user['is_admin']
        conn = get_db_connection()
        with conn.cursor() as cur:
            # Check if warranty exists and belongs to the user
            if is_admin:
                cur.execute('SELECT id, currency, expiration_date, is_lifetime FROM warranties WHERE id = %s', (warranty_id,))
            else:
                cur.execute('SELECT id, currency, expiration_date, is_lifetime FROM warranties WHERE id = %s AND user_id = %s', (warranty_id, user_id))
            warranty = cur.fetchone()
            if not warranty:
                return jsonify({"error": "Warranty not found or you don't have permission to update it"}), 404
            existing_currency = warranty[1] if len(warranty) > 1 else None
            existing_expiration_date = warranty[2] if len(warranty) > 2 else None
            existing_is_lifetime = bool(warranty[3]) if len(warranty) > 3 else False

            # --- PATCH: Support JSON-only notes update ---
            if request.is_json and 'notes' in request.json and len(request.json) == 1:
                notes = request.json.get('notes', None)
                cur.execute("UPDATE warranties SET notes = %s, updated_at = NOW() WHERE id = %s", (notes, warranty_id))
                conn.commit()
                return jsonify({"message": "Notes updated successfully"}), 200

            # --- Otherwise, continue with the original (form-based) update logic ---
            # Validate input data similar to the add_warranty route
            if not request.form.get('product_name', '').strip():
                return jsonify({"error": "Product name is required"}), 400
            if len(request.form.get('product_name')) > 255:
                return jsonify({"error": "Product name must be 255 characters or less",
                                "code": "product_name_too_long"}), 400
            for serial_number in request.form.getlist('serial_numbers[]'):
                if len(serial_number) > 255:
                    return jsonify({"error": "Serial number must be 255 characters or less",
                                    "code": "serial_number_too_long"}), 400
            raw_expiry_reason = request.form.get('expiry_change_reason')
            expiry_change_reason = raw_expiry_reason.strip() if raw_expiry_reason else None
            if expiry_change_reason and len(expiry_change_reason) > 255:
                return jsonify({"error": "Expiry change reason must be 255 characters or less",
                                "code": "expiry_change_reason_too_long"}), 400
            if not request.form.get('purchase_date'):
                return jsonify({"error": "Purchase date is required"}), 400
            logger.info(f"Received update request for warranty {warranty_id}")
            logger.info(f"Received update request for warranty {warranty_id}")
            is_lifetime = request.form.get('is_lifetime', 'false').lower() == 'true'
            logger.info(f"Parsed is_lifetime as: {is_lifetime}")
            purchase_date_str = request.form['purchase_date']
            try:
                purchase_date = datetime.strptime(purchase_date_str, '%Y-%m-%d').date() # Use .date()
            except ValueError:
                return jsonify({"error": "Invalid date format for purchase date. Use YYYY-MM-DD"}), 400

            expiration_date = None
            warranty_duration_years = 0
            warranty_duration_months = 0
            warranty_duration_days = 0

            if not is_lifetime:
                # Check if exact expiration date is provided
                exact_expiration_date = request.form.get('exact_expiration_date')
                
                if exact_expiration_date:
                    # Use exact expiration date provided by user
                    try:
                        expiration_date = datetime.strptime(exact_expiration_date, '%Y-%m-%d').date()
                        logger.info(f"Using exact expiration date: {expiration_date}")
                        # Set duration fields to 0 when using exact date
                        warranty_duration_years = 0
                        warranty_duration_months = 0
                        warranty_duration_days = 0
                    except ValueError:
                        return jsonify({"error": "Invalid exact expiration date format. Use YYYY-MM-DD"}), 400
                else:
                    # Use duration-based calculation (existing logic)
                    try:
                        # Handle empty strings explicitly, default to 0
                        years_str = request.form.get('warranty_duration_years', '0')
                        months_str = request.form.get('warranty_duration_months', '0')
                        days_str = request.form.get('warranty_duration_days', '0')
                        
                        warranty_duration_years = int(years_str) if years_str else 0
                        warranty_duration_months = int(months_str) if months_str else 0
                        warranty_duration_days = int(days_str) if days_str else 0

                        if warranty_duration_years < 0 or warranty_duration_months < 0 or warranty_duration_days < 0:
                            return jsonify({"error": "Warranty duration components cannot be negative."}), 400
                        if warranty_duration_years == 0 and warranty_duration_months == 0 and warranty_duration_days == 0:
                            return jsonify({"error": "Warranty duration must be specified for non-lifetime warranties."}), 400
                        if warranty_duration_years > 999:
                             return jsonify({"error": "Warranty years must be 999 or less"}), 400

                    except ValueError:
                        return jsonify({"error": "Warranty duration components must be valid numbers."}), 400
                
                # Calculate expiration date based on duration only if exact date wasn't provided
                if not exact_expiration_date:
                    if warranty_duration_years > 0 or warranty_duration_months > 0 or warranty_duration_days > 0:
                        try:
                            expiration_date = purchase_date + relativedelta(
                                years=warranty_duration_years,
                                months=warranty_duration_months,
                                days=warranty_duration_days
                            )
                            logger.info(f"Calculated expiration date: {expiration_date} from years={warranty_duration_years}, months={warranty_duration_months}, days={warranty_duration_days}")
                        except Exception as calc_err:
                            logger.error(f"Error calculating expiration date: {calc_err}")
                            return jsonify({"error": "Failed to calculate expiration date from duration components"}), 500
                    else:
                        return jsonify({"error": "Either exact expiration date or warranty duration must be specified for non-lifetime warranties."}), 400

            # Expiration date cannot precede the purchase date
            if expiration_date is not None and expiration_date < purchase_date:
                return jsonify({"error": "Expiration date cannot be before purchase date",
                                "code": "expiration_before_purchase"}), 400

            logger.info(f"Calculated values: Y={warranty_duration_years}, M={warranty_duration_months}, D={warranty_duration_days}, expiration_date={expiration_date}")
            product_name = request.form['product_name']
            serial_numbers = request.form.getlist('serial_numbers[]') # Ensure correct parsing for lists
            product_url = request.form.get('product_url', '')
            notes = request.form.get('notes', None)
            vendor = request.form.get('vendor', None)
            warranty_type = request.form.get('warranty_type', None)
            model_number = request.form.get('model_number', None)
            
            # Get URL fields for documents and validate HTTP(S) schemes (M-01)
            invoice_url = request.form.get('invoice_url', None)
            manual_url = request.form.get('manual_url', None)
            other_document_url = request.form.get('other_document_url', None)
            try:
                product_url = _validate_http_url(product_url, "Product URL")
                invoice_url = _validate_http_url(invoice_url, "Invoice URL")
                manual_url = _validate_http_url(manual_url, "Manual URL")
                other_document_url = _validate_http_url(other_document_url, "Other document URL")
            except ValueError as url_err:
                return jsonify({"error": str(url_err)}), 400
            tag_ids = []
            if request.form.get('tag_ids'):
                try:
                    tag_ids = json.loads(request.form.get('tag_ids'))
                    if not isinstance(tag_ids, list):
                        return jsonify({"error": "tag_ids must be a JSON array"}), 400
                except json.JSONDecodeError:
                    return jsonify({"error": "tag_ids must be a valid JSON array"}), 400
            try:
                purchase_price = _parse_purchase_price(request.form.get('purchase_price'))
            except ValueError as price_err:
                return jsonify({"error": str(price_err)}), 400
            
            # Handle currency (optional, keep existing, else user's preferred currency)
            currency = request.form.get('currency') or existing_currency or get_user_currency_code(user_id)
            # Validate currency code
            valid_currencies = [
                'USD', 'EUR', 'GBP', 'JPY', 'CNY', 'INR', 'KRW', 'CHF', 'CAD', 'AUD',
                'SEK', 'NOK', 'DKK', 'PLN', 'CZK', 'HUF', 'BGN', 'RON', 'HRK', 'RUB',
                'BRL', 'MXN', 'ARS', 'CLP', 'COP', 'PEN', 'VES', 'ZAR', 'EGP', 'NGN',
                'KES', 'GHS', 'MAD', 'TND', 'AED', 'SAR', 'QAR', 'KWD', 'BHD', 'OMR',
                'JOD', 'LBP', 'ILS', 'TRY', 'IRR', 'PKR', 'BDT', 'LKR', 'NPR', 'BTN',
                'MMK', 'THB', 'VND', 'LAK', 'KHR', 'MYR', 'SGD', 'IDR', 'PHP', 'TWD',
                'HKD', 'MOP', 'KPW', 'MNT', 'KZT', 'UZS', 'TJS', 'KGS', 'TMT', 'AFN',
                'AMD', 'AZN', 'GEL', 'MDL', 'UAH', 'BYN', 'RSD', 'MKD', 'ALL', 'BAM',
                'ISK', 'FJD', 'PGK', 'SBD', 'TOP', 'VUV', 'WST', 'XPF', 'NZD'
            ]
            if currency not in valid_currencies:
                return jsonify({"error": f"Invalid currency code: {currency}"}), 400

            # Handle Paperless-ngx document IDs
            paperless_invoice_id = request.form.get('paperless_invoice_id')
            paperless_manual_id = request.form.get('paperless_manual_id')
            paperless_photo_id = request.form.get('paperless_photo_id')
            paperless_other_id = request.form.get('paperless_other_id')

            logger.info(f"[UPDATE] Received Paperless IDs: invoice={paperless_invoice_id}, manual={paperless_manual_id}, photo={paperless_photo_id}, other={paperless_other_id}")

            # Convert to integers if provided, otherwise None
            paperless_invoice_id = int(paperless_invoice_id) if paperless_invoice_id and paperless_invoice_id.strip() else None
            paperless_manual_id = int(paperless_manual_id) if paperless_manual_id and paperless_manual_id.strip() else None
            paperless_photo_id = int(paperless_photo_id) if paperless_photo_id and paperless_photo_id.strip() else None
            paperless_other_id = int(paperless_other_id) if paperless_other_id and paperless_other_id.strip() else None

            logger.info(f"[UPDATE] Converted Paperless IDs: invoice={paperless_invoice_id}, manual={paperless_manual_id}, photo={paperless_photo_id}, other={paperless_other_id}")

            # Validate uploaded file extensions up front before touching disk or
            # running outbound photo URL downloads.
            if not paperless_invoice_id and 'invoice' in request.files and request.files['invoice'].filename != '':
                if not allowed_file(request.files['invoice'].filename):
                    return jsonify({"error": "File type not allowed. Use PDF, PNG, JPG, or JPEG"}), 400
            if not paperless_manual_id and 'manual' in request.files and request.files['manual'].filename != '':
                if not allowed_file(request.files['manual'].filename):
                    return jsonify({"error": "File type not allowed. Use PDF, PNG, JPG, or JPEG"}), 400
            if not paperless_other_id and 'other_document' in request.files and request.files['other_document'].filename != '':
                if not allowed_file(request.files['other_document'].filename):
                    return jsonify({"error": "File type not allowed for other document. Use PDF, PNG, JPG, JPEG, ZIP, or RAR"}), 400
            has_uploaded_photo = (
                not paperless_photo_id
                and 'product_photo' in request.files
                and request.files['product_photo'].filename != ''
            )
            if has_uploaded_photo:
                if not (request.files['product_photo'].filename.lower().endswith(('.png', '.jpg', '.jpeg', '.webp', '.gif'))):
                    return jsonify({"error": "Product photo must be an image file (PNG, JPG, JPEG, WEBP, GIF)"}), 400

            # Same linking rule as warranty creation: a Paperless document
            # owned by another user cannot be linked (GHSA-fv62-3hrm-gf83).
            # Ownership of newly linked documents is recorded just before
            # the final commit below.
            for _pid in (paperless_invoice_id, paperless_manual_id,
                         paperless_photo_id, paperless_other_id):
                if _pid is not None and not user_can_link_paperless_document(cur, user_id, is_admin, _pid):
                    return jsonify({"error": "You are not authorized to link one of the specified Paperless documents",
                                    "code": "paperless_document_not_owned"}), 403

            # Fetch existing file paths while holding the initial connection.
            cur.execute(
                'SELECT invoice_path, manual_path, other_document_path, product_photo_path '
                'FROM warranties WHERE id = %s',
                (warranty_id,),
            )
            old_paths_row = cur.fetchone() or (None, None, None, None)
            old_invoice_path, old_manual_path, old_other_document_path, old_product_photo_path = old_paths_row

        # Product photo by URL (#207): download BEFORE holding a pooled DB
        # connection open for the update transaction so slow hosts cannot
        # starve the connection pool.
        product_photo_url = (request.form.get('product_photo_url') or '').strip()
        downloaded_photo = None
        if (not has_uploaded_photo and not paperless_photo_id and product_photo_url
                and request.form.get('delete_product_photo', 'false').lower() != 'true'):
            release_db_connection(conn)
            conn = None
            try:
                downloaded_photo = download_product_photo(product_photo_url)
            except ValueError as e:
                return jsonify({"error": str(e)}), 400
            conn = get_db_connection()

        newly_saved_files = []
        deferred_deletes = []

        def _cleanup_new_files():
            for saved_path in newly_saved_files:
                try:
                    if os.path.exists(saved_path):
                        os.remove(saved_path)
                except OSError as cleanup_err:
                    logger.error(f"Error cleaning up newly saved file {saved_path}: {cleanup_err}")

        try:
            with conn.cursor() as cur:
                # File handling for invoice
                db_invoice_path = None
                if not paperless_invoice_id and 'invoice' in request.files:
                    invoice = request.files['invoice']
                    if invoice.filename != '':
                        if old_invoice_path:
                            deferred_deletes.append((old_invoice_path, ('warranties', 'invoice_path', warranty_id)))
                        filename = unique_upload_filename(invoice.filename)
                        invoice_path = os.path.join(current_app.config['UPLOAD_FOLDER'], filename)
                        logger.info(f"Attempting to save updated invoice to: {invoice_path}")
                        try:
                            invoice.save(invoice_path)
                            newly_saved_files.append(invoice_path)
                            db_invoice_path = os.path.join('uploads', filename)
                            logger.info(f"Successfully saved updated invoice: {db_invoice_path}")
                        except Exception as e:
                            logger.error(f"Error saving updated invoice {filename} to {invoice_path}: {e}")
                            _cleanup_new_files()
                            return jsonify({"error": "Failed to save updated invoice"}), 500
                elif paperless_invoice_id:
                    logger.info(f"Invoice updated to Paperless-ngx with ID: {paperless_invoice_id}")
                    if old_invoice_path:
                        deferred_deletes.append((old_invoice_path, ('warranties', 'invoice_path', warranty_id)))
                    db_invoice_path = None
                elif request.form.get('delete_invoice', 'false').lower() == 'true':
                    if old_invoice_path:
                        deferred_deletes.append((old_invoice_path, ('warranties', 'invoice_path', warranty_id)))
                    db_invoice_path = None

                # File handling for manual
                db_manual_path = None
                if not paperless_manual_id and 'manual' in request.files:
                    manual = request.files['manual']
                    if manual.filename != '':
                        if old_manual_path:
                            deferred_deletes.append((old_manual_path, ('warranties', 'manual_path', warranty_id)))
                        filename = unique_upload_filename(manual.filename, "manual_")
                        manual_path = os.path.join(current_app.config['UPLOAD_FOLDER'], filename)
                        logger.info(f"Attempting to save updated manual to: {manual_path}")
                        try:
                            manual.save(manual_path)
                            newly_saved_files.append(manual_path)
                            db_manual_path = os.path.join('uploads', filename)
                            logger.info(f"Successfully saved updated manual: {db_manual_path}")
                        except Exception as e:
                            logger.error(f"Error saving updated manual {filename} to {manual_path}: {e}")
                            _cleanup_new_files()
                            return jsonify({"error": "Failed to save updated manual"}), 500
                elif paperless_manual_id:
                    logger.info(f"Manual updated to Paperless-ngx with ID: {paperless_manual_id}")
                    if old_manual_path:
                        deferred_deletes.append((old_manual_path, ('warranties', 'manual_path', warranty_id)))
                    db_manual_path = None
                elif request.form.get('delete_manual', 'false').lower() == 'true':
                    if old_manual_path:
                        deferred_deletes.append((old_manual_path, ('warranties', 'manual_path', warranty_id)))
                    db_manual_path = None

                # File handling for other document
                db_other_document_path = None
                if not paperless_other_id and 'other_document' in request.files:
                    other_document = request.files['other_document']
                    if other_document.filename != '':
                        if old_other_document_path:
                            deferred_deletes.append((old_other_document_path, ('warranties', 'other_document_path', warranty_id)))
                        filename = unique_upload_filename(other_document.filename, "other_")
                        other_document_path_on_disk = os.path.join(current_app.config['UPLOAD_FOLDER'], filename)
                        logger.info(f"Attempting to save updated other_document to: {other_document_path_on_disk}")
                        try:
                            other_document.save(other_document_path_on_disk)
                            newly_saved_files.append(other_document_path_on_disk)
                            db_other_document_path = os.path.join('uploads', filename)
                            logger.info(f"Successfully saved updated other_document: {db_other_document_path}")
                        except Exception as e:
                            logger.error(f"Error saving updated other_document {filename} to {other_document_path_on_disk}: {e}")
                            _cleanup_new_files()
                            return jsonify({"error": "Failed to save updated other document"}), 500
                elif paperless_other_id:
                    logger.info(f"Other document updated to Paperless-ngx with ID: {paperless_other_id}")
                    if old_other_document_path:
                        deferred_deletes.append((old_other_document_path, ('warranties', 'other_document_path', warranty_id)))
                    db_other_document_path = None
                elif request.form.get('delete_other_document', 'false').lower() == 'true':
                    if old_other_document_path:
                        deferred_deletes.append((old_other_document_path, ('warranties', 'other_document_path', warranty_id)))
                    db_other_document_path = None

                # Handle product photo file upload (only if not stored in Paperless-ngx)
                db_product_photo_path = None
                if has_uploaded_photo:
                    product_photo = request.files['product_photo']
                    if old_product_photo_path:
                        deferred_deletes.append((old_product_photo_path, ('warranties', 'product_photo_path', warranty_id)))
                    filename = unique_upload_filename(product_photo.filename, "photo_")
                    product_photo_path_on_disk = os.path.join(current_app.config['UPLOAD_FOLDER'], filename)
                    logger.info(f"Attempting to save updated product_photo to: {product_photo_path_on_disk}")
                    try:
                        product_photo.save(product_photo_path_on_disk)
                        newly_saved_files.append(product_photo_path_on_disk)
                        db_product_photo_path = os.path.join('uploads', filename)
                        logger.info(f"Successfully saved updated product_photo: {db_product_photo_path}")
                    except Exception as e:
                        logger.error(f"Error saving updated product_photo {filename} to {product_photo_path_on_disk}: {e}")
                        _cleanup_new_files()
                        return jsonify({"error": "Failed to save updated product photo"}), 500
                elif paperless_photo_id:
                    logger.info(f"Product photo updated to Paperless-ngx with ID: {paperless_photo_id}")
                    if old_product_photo_path:
                        deferred_deletes.append((old_product_photo_path, ('warranties', 'product_photo_path', warranty_id)))
                    db_product_photo_path = None
                elif request.form.get('delete_product_photo', 'false').lower() == 'true':
                    if old_product_photo_path:
                        deferred_deletes.append((old_product_photo_path, ('warranties', 'product_photo_path', warranty_id)))
                    db_product_photo_path = None
                elif downloaded_photo is not None:
                    photo_bytes, photo_ext = downloaded_photo
                    if old_product_photo_path:
                        deferred_deletes.append((old_product_photo_path, ('warranties', 'product_photo_path', warranty_id)))
                    filename = unique_upload_filename(f"downloaded{photo_ext}", "photo_")
                    product_photo_path_on_disk = os.path.join(current_app.config['UPLOAD_FOLDER'], filename)
                    try:
                        with open(product_photo_path_on_disk, 'wb') as fh:
                            fh.write(photo_bytes)
                        newly_saved_files.append(product_photo_path_on_disk)
                        db_product_photo_path = os.path.join('uploads', filename)
                        logger.info(f"Successfully saved updated product_photo from URL: {db_product_photo_path}")
                    except Exception as e:
                        logger.error(f"Error saving updated product_photo from URL {filename}: {e}")
                        _cleanup_new_files()
                        return jsonify({"error": "Failed to save product photo"}), 500

                # Prepare update parameters
                update_params = {
                    'product_name': product_name,
                    'purchase_date': purchase_date,
                    'is_lifetime': is_lifetime,
                    'warranty_duration_years': warranty_duration_years,
                    'warranty_duration_months': warranty_duration_months,
                    'warranty_duration_days': warranty_duration_days,
                    'expiration_date': expiration_date, # Will be None if lifetime
                    'product_url': product_url,
                    'purchase_price': purchase_price,
                    'vendor': vendor,
                    'warranty_type': warranty_type,
                    'currency': currency,
                    'model_number': model_number
                }
                sql_fields = []
                sql_values = []
                for key, value in update_params.items():
                    sql_fields.append(f"{key} = %s")
                    sql_values.append(value)
                if notes is not None:
                    sql_fields.append("notes = %s")
                    sql_values.append(notes)
                if db_invoice_path is not None:
                    sql_fields.append("invoice_path = %s")
                    sql_values.append(db_invoice_path)
                elif paperless_invoice_id is not None:
                    sql_fields.append("invoice_path = NULL")
                elif 'delete_invoice' in request.form and request.form.get('delete_invoice', 'false').lower() == 'true':
                    sql_fields.append("invoice_path = NULL")
                    sql_fields.append("paperless_invoice_id = NULL")  # Also clear Paperless ID
                if db_manual_path is not None:
                    sql_fields.append("manual_path = %s")
                    sql_values.append(db_manual_path)
                elif paperless_manual_id is not None:
                    sql_fields.append("manual_path = NULL")
                elif 'delete_manual' in request.form and request.form.get('delete_manual', 'false').lower() == 'true':
                    sql_fields.append("manual_path = NULL")
                    sql_fields.append("paperless_manual_id = NULL")  # Also clear Paperless ID
                if db_other_document_path is not None:
                    sql_fields.append("other_document_path = %s")
                    sql_values.append(db_other_document_path)
                elif paperless_other_id is not None:
                    sql_fields.append("other_document_path = NULL")
                elif 'delete_other_document' in request.form and request.form.get('delete_other_document', 'false').lower() == 'true':
                    sql_fields.append("other_document_path = NULL")
                    sql_fields.append("paperless_other_id = NULL")  # Also clear Paperless ID
                if db_product_photo_path is not None:
                    sql_fields.append("product_photo_path = %s")
                    sql_values.append(db_product_photo_path)
                elif paperless_photo_id is not None:
                    sql_fields.append("product_photo_path = NULL")
                elif 'delete_product_photo' in request.form and request.form.get('delete_product_photo', 'false').lower() == 'true':
                    sql_fields.append("product_photo_path = NULL")
                    sql_fields.append("paperless_photo_id = NULL")  # Also clear Paperless ID

                # Handle Paperless-ngx document IDs
                if paperless_invoice_id is not None:
                    sql_fields.append("paperless_invoice_id = %s")
                    sql_values.append(paperless_invoice_id)
                if paperless_manual_id is not None:
                    sql_fields.append("paperless_manual_id = %s")
                    sql_values.append(paperless_manual_id)
                if paperless_photo_id is not None:
                    sql_fields.append("paperless_photo_id = %s")
                    sql_values.append(paperless_photo_id)
                if paperless_other_id is not None:
                    sql_fields.append("paperless_other_id = %s")
                    sql_values.append(paperless_other_id)

                # Handle URL fields for documents (validated above)
                if 'invoice_url' in request.form:
                    sql_fields.append("invoice_url = %s")
                    sql_values.append(invoice_url)
                if 'manual_url' in request.form:
                    sql_fields.append("manual_url = %s")
                    sql_values.append(manual_url)
                if 'other_document_url' in request.form:
                    sql_fields.append("other_document_url = %s")
                    sql_values.append(other_document_url)

                sql_fields.append("updated_at = NOW()") # Use SQL function, no parameter needed
                sql_values.append(warranty_id)
                update_sql = f"UPDATE warranties SET {', '.join(sql_fields)} WHERE id = %s"
                cur.execute(update_sql, sql_values)
                logger.info(f"Updated warranty {warranty_id} ({len(sql_fields)} fields)")

                # Record expiration date or lifetime transitions (issue #209)
                new_is_lifetime = bool(is_lifetime)
                expiry_changed = (
                    existing_is_lifetime != new_is_lifetime
                    or (not existing_is_lifetime and not new_is_lifetime and existing_expiration_date != expiration_date)
                )
                if expiry_changed:
                    cur.execute('''
                        INSERT INTO warranty_expiry_history (
                            warranty_id,
                            previous_expiration_date,
                            new_expiration_date,
                            previous_is_lifetime,
                            new_is_lifetime,
                            reason,
                            changed_by_user_id
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ''', (
                        warranty_id,
                        existing_expiration_date,
                        expiration_date,
                        existing_is_lifetime,
                        new_is_lifetime,
                        expiry_change_reason,
                        user_id,
                    ))
                
                # Update serial numbers
                cur.execute('DELETE FROM serial_numbers WHERE warranty_id = %s', (warranty_id,))
                if serial_numbers:
                    for serial_number in serial_numbers:
                        if serial_number.strip():  # Only insert non-empty serial numbers
                            cur.execute('''
                                INSERT INTO serial_numbers (warranty_id, serial_number)
                                VALUES (%s, %s)
                            ''', (warranty_id, serial_number.strip()))
                
                # Update tags if provided
                if tag_ids is not None:
                    # Remove existing tags
                    cur.execute('DELETE FROM warranty_tags WHERE warranty_id = %s', (warranty_id,))
                    
                    # Add new tags
                    for tag_id in tag_ids:
                        # Verify tag exists and belongs to this user (FILE-03).
                        cur.execute('SELECT id FROM tags WHERE id = %s AND user_id = %s', (tag_id, user_id))
                        if cur.fetchone():
                            cur.execute('''
                                INSERT INTO warranty_tags (warranty_id, tag_id)
                                VALUES (%s, %s)
                            ''', (warranty_id, tag_id))
                        else:
                            logger.warning(f"Skipping non-existent or foreign tag ID: {tag_id}")

                # Claim ownership of any Paperless documents linked above
                for _pid in (paperless_invoice_id, paperless_manual_id,
                             paperless_photo_id, paperless_other_id):
                    if _pid is not None:
                        record_paperless_document_owner(cur, _pid, user_id)

                conn.commit()

                # Delete replaced/removed old files ONLY after the DB commit
                # succeeds, so a failed update never causes permanent file loss.
                if deferred_deletes:
                    for old_path, _exclude in deferred_deletes:
                        _delete_stored_file(cur, old_path)
                    # Close the read-only reference-check transaction before
                    # returning the connection to the pool.
                    conn.rollback()

                return jsonify({"message": "Warranty updated successfully"}), 200
        except Exception:
            _cleanup_new_files()
            raise
            
    except RequestEntityTooLarge:
        # Let the app-wide 413 handler produce the JSON response
        raise
    except Exception as e:
        logger.error(f"Error updating warranty: {e}")
        if conn:
            conn.rollback()
        return jsonify({"error": "Failed to update warranty"}), 500
    finally:
        if conn:
            release_db_connection(conn) 

@warranties_bp.route('/warranties/import', methods=['POST'])
@token_required
def import_warranties():
    if 'csv_file' not in request.files:
        return jsonify({"error": "No CSV file provided"}), 400

    file = request.files['csv_file']

    if file.filename == '':
        return jsonify({"error": "No selected file"}), 400

    if not file.filename.lower().endswith('.csv'):
        return jsonify({"error": "Invalid file type. Please upload a .csv file"}), 400

    try:
        resolutions = parse_resolutions_payload(request.form.get('resolutions'), allow_backup_fields=False)
        default_duplicate_action = parse_default_duplicate_action(request.form.get('default_duplicate_action'))
    except ValueError as res_err:
        return jsonify({"error": str(res_err)}), 400

    user_id = request.user['id']
    conn = None
    imported_count = 0
    updated_count = 0
    skipped_count = 0
    failed_rows = []
    row_number = 1 # Start from 1 for header

    # Required and optional CSV headers
    REQUIRED_CSV_HEADERS = ['ProductName', 'PurchaseDate']
    OPTIONAL_CSV_HEADERS = [
        'ExpirationDate', 'IsLifetime', 'PurchasePrice', 'SerialNumber', 'ProductURL', 'Tags', 'Vendor', 'WarrantyType',
        'WarrantyDurationYears', 'WarrantyDurationMonths', 'WarrantyDurationDays',
        'Notes', 'Currency', 'ModelNumber',
    ]

    def _parse_list_field(raw):
        """Parse a Tags/SerialNumber cell. New exports JSON-encode the list
        (so values containing commas round-trip); fall back to comma-split
        for hand-written or legacy files."""
        raw = (raw or '').strip()
        if not raw:
            return []
        if raw[0] == '[':
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    return [str(x).strip() for x in parsed if str(x).strip()]
            except (ValueError, TypeError):
                pass
        return [x.strip() for x in raw.split(',') if x.strip()]

    try:
        # Read the file content. utf-8-sig strips a BOM, which Excel and
        # other tools commonly prepend (issue #236: the first header then
        # reads as '\ufeffProductName' and fails validation).
        stream = io.StringIO(file.stream.read().decode("utf-8-sig"), newline=None)
        csv_reader = csv.DictReader(stream)

        # Normalize headers: strip whitespace/BOM remnants and match
        # case-insensitively against the documented header names.
        canonical = {h.lower(): h for h in REQUIRED_CSV_HEADERS + OPTIONAL_CSV_HEADERS}
        normalized_fieldnames = []
        for h in (csv_reader.fieldnames or []):
            key = (h or '').strip().lower()
            normalized_fieldnames.append(canonical.get(key, (h or '').strip()))
        csv_reader.fieldnames = normalized_fieldnames

        # Validate headers
        headers = csv_reader.fieldnames
        # Check required headers first
        missing_required = [h for h in REQUIRED_CSV_HEADERS if h not in headers]
        if missing_required:
            return jsonify({"error": f"Missing required CSV columns: {', '.join(missing_required)}"}), 400
        
        # Check for unknown headers
        known_headers = set(REQUIRED_CSV_HEADERS + OPTIONAL_CSV_HEADERS)
        unknown_headers = [h for h in headers if h not in known_headers]
        if unknown_headers:
            logger.warning(f"CSV file contains unknown headers which will be ignored: {', '.join(unknown_headers)}")

        conn = get_db_connection()
        conn.autocommit = False # Start transaction

        with conn.cursor() as cur:
            # Pre-fetch user currency preference ONCE instead of per CSV row
            user_currency_code = 'USD'
            try:
                cur.execute(
                    "SELECT currency_symbol FROM user_preferences WHERE user_id = %s",
                    (user_id,),
                )
                currency_result = cur.fetchone()
                if currency_result and currency_result[0]:
                    user_symbol = currency_result[0]
                    if user_symbol in symbol_to_currency_map:
                        user_currency_code = symbol_to_currency_map[user_symbol]
            except Exception as currency_err:
                logger.error(f"[Import] Error getting user currency preference: {currency_err}, defaulting to USD")

            # Pre-fetch all existing tags for this user ONCE (O(1) dict lookup per tag)
            cur.execute("SELECT id, LOWER(name) FROM tags WHERE user_id = %s", (user_id,))
            existing_tags = {name_lower: tag_id for tag_id, name_lower in cur.fetchall()}

            # Pre-fetch all existing (product_name, purchase_date) pairs for this user ONCE
            # Eliminates O(N) DB queries during duplicate detection / auto-suffixing.
            cur.execute(
                "SELECT product_name, purchase_date FROM warranties WHERE user_id = %s",
                (user_id,),
            )
            taken_name_date_pairs = set(cur.fetchall())

            if resolutions or default_duplicate_action != 'keep_both':
                existing_by_id, existing_by_exact, existing_by_lower = _fetch_user_warranties_for_merge(
                    cur, user_id, include_backup_extras=False
                )
            else:
                existing_by_id = existing_by_exact = existing_by_lower = {}

            # CSV-03: next suffix to try per (base name, purchase date)
            next_suffix = {}
            seen_in_file_lower = set()
            new_tags_to_create = {}  # name_lower -> original_name (for valid rows only)
            merge_operations = []  # List of overwrite/merge ops to apply in savepoints
            valid_rows = []  # List of dicts ready for batched DB insertion

            MAX_CSV_IMPORT_ROWS = 10000
            for row in csv_reader:
                row_number += 1 # Increment for each data row (header is row 1)
                if row_number > MAX_CSV_IMPORT_ROWS:
                    conn.rollback()
                    return jsonify({
                        "error": f"CSV import exceeds maximum of {MAX_CSV_IMPORT_ROWS} rows."
                    }), 400
                errors = []

                try:
                    # --- Data Extraction and Basic Validation ---
                    product_name = (row.get('ProductName') or '').strip()
                    purchase_date_str = (row.get('PurchaseDate') or '').strip()
                    is_lifetime_str = (row.get('IsLifetime') or 'false').strip().lower()

                    warranty_duration_years_str = (row.get('WarrantyDurationYears') or '0').strip()
                    warranty_duration_months_str = (row.get('WarrantyDurationMonths') or '0').strip()
                    warranty_duration_days_str = (row.get('WarrantyDurationDays') or '0').strip()

                    purchase_price_str = (row.get('PurchasePrice') or '').strip()
                    serial_numbers_str = (row.get('SerialNumber') or '').strip()
                    product_url = (row.get('ProductURL') or '').strip()
                    tags_str = (row.get('Tags') or '').strip()
                    vendor = (row.get('Vendor') or '').strip()
                    warranty_type = (row.get('WarrantyType') or '').strip()
                    expiration_date_str = (row.get('ExpirationDate') or '').strip()
                    notes = (row.get('Notes') or '').strip() or None
                    model_number = (row.get('ModelNumber') or '').strip() or None
                    currency_str = (row.get('Currency') or '').strip().upper()

                    if not product_name:
                        errors.append("ProductName is required.")
                    if len(product_name) > 255:
                        errors.append("ProductName must be 255 characters or less.")
                    if len(vendor) > 255:
                        errors.append("Vendor must be 255 characters or less.")
                    if len(warranty_type) > 255:
                        errors.append("WarrantyType must be 255 characters or less.")
                    if model_number and len(model_number) > 255:
                        errors.append("ModelNumber must be 255 characters or less.")
                    if not purchase_date_str:
                        errors.append("PurchaseDate is required.")
                    if product_url:
                        try:
                            product_url = _validate_http_url(product_url, "ProductURL")
                        except ValueError as url_err:
                            errors.append(str(url_err))

                    # --- Type/Format Validation ---
                    try:
                        purchase_date = parse_unambiguous_date(purchase_date_str)
                    except ValueError as e:
                        errors.append(f"Invalid PurchaseDate format. {e}")
                        purchase_date = None

                    is_lifetime = is_lifetime_str == 'true'
                    expiration_date = None
                    warranty_duration_years = 0
                    warranty_duration_months = 0
                    warranty_duration_days = 0

                    if not is_lifetime:
                        try:
                            warranty_duration_years = int(warranty_duration_years_str) if warranty_duration_years_str else 0
                            warranty_duration_months = int(warranty_duration_months_str) if warranty_duration_months_str else 0
                            warranty_duration_days = int(warranty_duration_days_str) if warranty_duration_days_str else 0

                            if warranty_duration_years < 0 or warranty_duration_months < 0 or warranty_duration_days < 0:
                                errors.append("Warranty duration components cannot be negative.")
                            if (
                                warranty_duration_years == 0 and
                                warranty_duration_months == 0 and
                                warranty_duration_days == 0 and
                                not expiration_date_str
                            ):
                                errors.append("Either duration (Years, Months, Days) or an ExpirationDate is required unless IsLifetime is TRUE.")
                            if warranty_duration_years > 999:
                                errors.append("WarrantyDurationYears must be 999 or less.")
                        except ValueError:
                            errors.append("WarrantyDurationYears, WarrantyDurationMonths, WarrantyDurationDays must be valid numbers.")

                    purchase_price = None
                    if purchase_price_str:
                        try:
                            purchase_price = _parse_purchase_price(purchase_price_str)
                        except ValueError as price_err:
                            errors.append(f"{price_err}.")

                    # Calculate expiration date if valid
                    if not errors and not is_lifetime and purchase_date:
                        if (
                            warranty_duration_years == 0 and
                            warranty_duration_months == 0 and
                            warranty_duration_days == 0 and
                            expiration_date_str
                        ):
                            try:
                                expiration_date = parse_unambiguous_date(expiration_date_str)
                                if expiration_date < purchase_date:
                                    errors.append("ExpirationDate cannot be before PurchaseDate.")
                            except ValueError as e:
                                errors.append(f"Invalid ExpirationDate format. {e}")
                        elif (
                            warranty_duration_years > 0 or
                            warranty_duration_months > 0 or
                            warranty_duration_days > 0
                        ):
                            try:
                                expiration_date = _add_warranty_duration(
                                    purchase_date,
                                    warranty_duration_years,
                                    warranty_duration_months,
                                    warranty_duration_days,
                                )
                            except Exception as calc_err:
                                logger.error(f"[Import] Error calculating expiration date for row {row_number}: {calc_err}")
                                errors.append("Failed to calculate expiration date from duration components.")
                                expiration_date = None
                        else:
                            errors.append("Either duration (Years, Months, Days) or an ExpirationDate is required unless IsLifetime is TRUE.")

                    # Split & validate serial numbers
                    serial_numbers = _parse_list_field(serial_numbers_str)
                    if serial_numbers:
                        for sn in serial_numbers:
                            if len(sn) > 255:
                                errors.append("SerialNumber entries must be 255 characters or less.")
                                break

                    # Parse & validate tags (without DB roundtrips)
                    row_tag_lowers = []
                    if tags_str:
                        tag_names = _parse_list_field(tags_str)
                        seen_row_tags = set()
                        for name in tag_names:
                            name_lower = name.lower()
                            if name_lower in seen_row_tags:
                                continue
                            seen_row_tags.add(name_lower)
                            if name_lower not in existing_tags and len(name) > 50:
                                errors.append(f"Failed to create or find tag: {name}")
                            else:
                                row_tag_lowers.append((name_lower, name))

                    if errors:
                        failed_rows.append({"row": row_number, "errors": errors})
                        continue

                    # Resolve row currency once so merge and insert paths match preview
                    row_currency = user_currency_code
                    if currency_str:
                        if currency_str in _VALID_CURRENCIES:
                            row_currency = currency_str
                        else:
                            logger.warning(f"[Import] Row {row_number}: unknown currency '{currency_str}', using {user_currency_code}")

                    lower_key = (product_name.lower(), purchase_date.isoformat())
                    row_res = resolutions.get(row_number)
                    if row_res is None and (resolutions or default_duplicate_action != 'keep_both'):
                        if lower_key in seen_in_file_lower:
                            row_res = {'action': 'keep_existing' if default_duplicate_action == 'keep_existing' else 'keep_both'}
                        elif default_duplicate_action != 'keep_both':
                            existing_match = match_existing_warranty(
                                product_name, purchase_date, existing_by_exact, existing_by_lower
                            )
                            if existing_match is not None:
                                if default_duplicate_action == 'keep_existing':
                                    row_res = {'action': 'keep_existing'}
                                elif default_duplicate_action == 'overwrite':
                                    row_res = {'action': 'overwrite', 'target_id': existing_match['id']}

                    action = (row_res or {}).get('action', 'keep_both')
                    if action == 'keep_existing':
                        seen_in_file_lower.add(lower_key)
                        skipped_count += 1
                        continue

                    if action in ('overwrite', 'merge'):
                        target_id = row_res['target_id']
                        if target_id not in existing_by_id:
                            failed_rows.append({"row": row_number, "errors": ["Target warranty not found for merge."]})
                            continue
                        if action == 'merge' and not row_res.get('fields'):
                            seen_in_file_lower.add(lower_key)
                            skipped_count += 1
                            continue
                        if action == 'overwrite' or 'tags' in row_res.get('fields', []):
                            for name_lower, orig_name in row_tag_lowers:
                                if name_lower not in existing_tags and name_lower not in new_tags_to_create:
                                    new_tags_to_create[name_lower] = orig_name
                        incoming_snap = normalize_warranty_snapshot({
                            'id': None,
                            'product_name': product_name,
                            'purchase_date': purchase_date,
                            'expiration_date': expiration_date,
                            'is_lifetime': is_lifetime,
                            'warranty_duration_years': warranty_duration_years,
                            'warranty_duration_months': warranty_duration_months,
                            'warranty_duration_days': warranty_duration_days,
                            'purchase_price': purchase_price,
                            'currency': row_currency,
                            'vendor': vendor,
                            'warranty_type': warranty_type,
                            'model_number': model_number,
                            'serial_numbers': serial_numbers,
                            'tags': [orig_name for _, orig_name in row_tag_lowers],
                            'product_url': product_url,
                            'notes': notes,
                        }, include_backup_extras=False)
                        if action == 'overwrite' or 'product_name' in row_res.get('fields', []):
                            taken_name_date_pairs.add((product_name, purchase_date))
                        seen_in_file_lower.add(lower_key)
                        merge_operations.append({
                            'row_number': row_number,
                            'target_id': target_id,
                            'action': action,
                            'fields': row_res.get('fields'),
                            'incoming_snap': incoming_snap,
                        })
                        continue

                    # --- Check for Duplicates and auto-append suffix in O(1) memory ---
                    if (product_name, purchase_date) in taken_name_date_pairs:
                        base_name = product_name
                        suffix_index = next_suffix.get((base_name, purchase_date), 1)
                        while True:
                            candidate_name = f"{base_name} ({suffix_index})"
                            if (candidate_name, purchase_date) not in taken_name_date_pairs:
                                product_name = candidate_name
                                next_suffix[(base_name, purchase_date)] = suffix_index + 1
                                break
                            suffix_index += 1

                    if len(product_name) > 255:
                        failed_rows.append({"row": row_number, "errors": ["ProductName must be 255 characters or less."]})
                        continue

                    taken_name_date_pairs.add((product_name, purchase_date))
                    seen_in_file_lower.add(lower_key)

                    # Queue any missing tags for bulk creation
                    tag_keys_for_row = []
                    for name_lower, orig_name in row_tag_lowers:
                        tag_keys_for_row.append(name_lower)
                        if name_lower not in existing_tags and name_lower not in new_tags_to_create:
                            new_tags_to_create[name_lower] = orig_name

                    valid_rows.append({
                        "row_number": row_number,
                        "warranty_tuple": (
                            product_name, purchase_date, expiration_date,
                            product_url, purchase_price, user_id, is_lifetime, vendor, warranty_type,
                            warranty_duration_years, warranty_duration_months, warranty_duration_days, row_currency,
                            notes, model_number,
                        ),
                        "serial_numbers": serial_numbers,
                        "tag_keys": tag_keys_for_row,
                    })
                except Exception as e:
                    logger.error(f"Error processing CSV row {row_number}: {e}")
                    failed_rows.append({"row": row_number, "errors": ["Internal processing error while importing row"]})

            # --- Bulk-create missing tags in 1 query (with safe fallback) ---
            if new_tags_to_create:
                default_color = '#808080'
                tag_tuples = [(orig_name, default_color, user_id) for orig_name in new_tags_to_create.values()]
                cur.execute('SAVEPOINT csv_bulk_tags')
                try:
                    created = execute_values(
                        cur,
                        "INSERT INTO tags (name, color, user_id) VALUES %s RETURNING id, LOWER(name)",
                        tag_tuples,
                        fetch=True,
                    )
                    for new_tag_id, name_lower in created:
                        existing_tags[name_lower] = new_tag_id
                    cur.execute('RELEASE SAVEPOINT csv_bulk_tags')
                except Exception:
                    cur.execute('ROLLBACK TO SAVEPOINT csv_bulk_tags')
                    cur.execute('RELEASE SAVEPOINT csv_bulk_tags')
                    for name_lower, orig_name in new_tags_to_create.items():
                        cur.execute('SAVEPOINT csv_tag_insert')
                        try:
                            cur.execute(
                                "INSERT INTO tags (name, color, user_id) VALUES (%s, %s, %s) RETURNING id",
                                (orig_name, default_color, user_id),
                            )
                            existing_tags[name_lower] = cur.fetchone()[0]
                            cur.execute('RELEASE SAVEPOINT csv_tag_insert')
                        except Exception as tag_err:
                            cur.execute('ROLLBACK TO SAVEPOINT csv_tag_insert')
                            cur.execute('RELEASE SAVEPOINT csv_tag_insert')
                            logger.error(f"Error creating tag '{orig_name}' for user {user_id} during import: {tag_err}")
                            cur.execute("SELECT id FROM tags WHERE LOWER(name) = %s AND user_id = %s", (name_lower, user_id))
                            existing_id_result = cur.fetchone()
                            if existing_id_result:
                                existing_tags[name_lower] = existing_id_result[0]

            # --- Apply overwrite / field-level merge updates inside per-row savepoints ---
            for op in merge_operations:
                cur.execute('SAVEPOINT csv_merge_row')
                try:
                    target_id = op['target_id']
                    existing_snap = existing_by_id.get(target_id)
                    if existing_snap is None:
                        cur.execute('ROLLBACK TO SAVEPOINT csv_merge_row')
                        cur.execute('RELEASE SAVEPOINT csv_merge_row')
                        failed_rows.append({"row": op['row_number'], "errors": ["Target warranty not found for merge."]})
                        continue
                    merged = _apply_warranty_merge_update(
                        cur,
                        user_id,
                        target_id,
                        existing_snap,
                        op['incoming_snap'],
                        op['action'],
                        op['fields'],
                        lambda name: existing_tags.get(name.lower()),
                        include_backup_extras=False,
                        reason='Updated via CSV import merge',
                    )
                    if merged is None:
                        cur.execute('ROLLBACK TO SAVEPOINT csv_merge_row')
                        cur.execute('RELEASE SAVEPOINT csv_merge_row')
                        failed_rows.append({"row": op['row_number'], "errors": ["Target warranty not found for merge."]})
                        continue
                    cur.execute('RELEASE SAVEPOINT csv_merge_row')
                    existing_by_id[target_id] = normalize_warranty_snapshot({
                        'id': target_id,
                        'product_name': merged['product_name'],
                        'purchase_date': existing_snap['purchase_date'],
                        'expiration_date': merged['expiration_date'],
                        'is_lifetime': merged['is_lifetime'],
                        'warranty_duration_years': merged['warranty_duration_years'],
                        'warranty_duration_months': merged['warranty_duration_months'],
                        'warranty_duration_days': merged['warranty_duration_days'],
                        'purchase_price': merged['purchase_price'],
                        'currency': merged['currency'],
                        'vendor': merged['vendor'],
                        'warranty_type': merged['warranty_type'],
                        'model_number': merged['model_number'],
                        'serial_numbers': merged['serial_numbers'],
                        'tags': merged['tags'],
                        'product_url': merged['product_url'],
                        'notes': merged['notes'],
                    }, include_backup_extras=False)
                    updated_count += 1
                except Exception as merge_err:
                    logger.error(f"Error merging CSV row {op['row_number']}: {merge_err}")
                    failed_rows.append({"row": op['row_number'], "errors": ["Internal processing error while importing row"]})
                    try:
                        cur.execute('ROLLBACK TO SAVEPOINT csv_merge_row')
                        cur.execute('RELEASE SAVEPOINT csv_merge_row')
                    except Exception as savepoint_err:
                        logger.error(f"Error rolling back CSV merge row {op['row_number']}: {savepoint_err}")

            # --- Bulk-insert valid warranties, serial numbers, and tag links in chunks ---
            INSERT_WARRANTY_BULK_SQL = """
                INSERT INTO warranties (
                    product_name, purchase_date, expiration_date,
                    product_url, purchase_price, user_id, is_lifetime, vendor, warranty_type,
                    warranty_duration_years, warranty_duration_months, warranty_duration_days, currency,
                    notes, model_number
                )
                VALUES %s
                RETURNING id
            """
            INSERT_WARRANTY_SINGLE_SQL = """
                INSERT INTO warranties (
                    product_name, purchase_date, expiration_date,
                    product_url, purchase_price, user_id, is_lifetime, vendor, warranty_type,
                    warranty_duration_years, warranty_duration_months, warranty_duration_days, currency,
                    notes, model_number
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
            """
            CHUNK_SIZE = 1000
            for start in range(0, len(valid_rows), CHUNK_SIZE):
                chunk = valid_rows[start:start + CHUNK_SIZE]
                cur.execute('SAVEPOINT csv_chunk')
                try:
                    returned_ids = execute_values(
                        cur,
                        INSERT_WARRANTY_BULK_SQL,
                        [item["warranty_tuple"] for item in chunk],
                        page_size=CHUNK_SIZE,
                        fetch=True,
                    )
                    serial_tuples = []
                    tag_link_tuples = []
                    for item, (wid,) in zip(chunk, returned_ids):
                        for sn in item["serial_numbers"]:
                            serial_tuples.append((wid, sn))
                        for tkey in item["tag_keys"]:
                            tid = existing_tags.get(tkey)
                            if tid is not None:
                                tag_link_tuples.append((wid, tid))

                    if serial_tuples:
                        execute_values(
                            cur,
                            "INSERT INTO serial_numbers (warranty_id, serial_number) VALUES %s",
                            serial_tuples,
                            page_size=1000,
                        )
                    if tag_link_tuples:
                        execute_values(
                            cur,
                            "INSERT INTO warranty_tags (warranty_id, tag_id) VALUES %s ON CONFLICT (warranty_id, tag_id) DO NOTHING",
                            tag_link_tuples,
                            page_size=1000,
                        )
                    cur.execute('RELEASE SAVEPOINT csv_chunk')
                    imported_count += len(chunk)
                except Exception as chunk_err:
                    # Fallback to row-level savepoints for this chunk so any unexpected
                    # DB constraint error stays isolated to the offending row (CSV-01).
                    logger.warning(f"[Import] Chunk bulk insert failed ({chunk_err}); falling back to row-level savepoints")
                    cur.execute('ROLLBACK TO SAVEPOINT csv_chunk')
                    cur.execute('RELEASE SAVEPOINT csv_chunk')
                    for item in chunk:
                        cur.execute('SAVEPOINT csv_row')
                        try:
                            cur.execute(INSERT_WARRANTY_SINGLE_SQL, item["warranty_tuple"])
                            wid = cur.fetchone()[0]
                            if item["serial_numbers"]:
                                execute_values(
                                    cur,
                                    "INSERT INTO serial_numbers (warranty_id, serial_number) VALUES %s",
                                    [(wid, sn) for sn in item["serial_numbers"]],
                                )
                            tids = [existing_tags[k] for k in item["tag_keys"] if k in existing_tags]
                            if tids:
                                execute_values(
                                    cur,
                                    "INSERT INTO warranty_tags (warranty_id, tag_id) VALUES %s ON CONFLICT (warranty_id, tag_id) DO NOTHING",
                                    [(wid, tid) for tid in tids],
                                )
                            cur.execute('RELEASE SAVEPOINT csv_row')
                            imported_count += 1
                        except Exception as row_err:
                            logger.error(f"Error processing CSV row {item['row_number']}: {row_err}")
                            failed_rows.append({"row": item["row_number"], "errors": ["Internal processing error while importing row"]})
                            try:
                                cur.execute('ROLLBACK TO SAVEPOINT csv_row')
                                cur.execute('RELEASE SAVEPOINT csv_row')
                            except Exception as savepoint_err:
                                logger.error(f"Error rolling back CSV row {item['row_number']} to savepoint: {savepoint_err}")

            # --- Transaction Commit/Rollback ---
            total_applied = imported_count + updated_count
            if (total_applied > 0 or skipped_count > 0) and failed_rows:
                # Partial success: commit successful rows and return 200 with error details for failed rows
                conn.commit()
                return jsonify({
                    "message": "CSV processed with some errors.",
                    "success_count": total_applied,
                    "imported_count": imported_count,
                    "updated_count": updated_count,
                    "skipped_count": skipped_count,
                    "failure_count": len(failed_rows),
                    "errors": failed_rows,
                }), 200
            elif total_applied == 0 and skipped_count == 0 and failed_rows:
                # All rows failed: rollback and return 400
                conn.rollback()
                return jsonify({
                    "error": "Import failed due to errors in all rows. No warranties were imported.",
                    "success_count": 0,
                    "imported_count": 0,
                    "updated_count": 0,
                    "skipped_count": 0,
                    "failure_count": len(failed_rows),
                    "errors": failed_rows,
                }), 400
            else:
                # All rows succeeded
                conn.commit()

        return jsonify({
            "message": "CSV processed.",
            "success_count": total_applied,
            "imported_count": imported_count,
            "updated_count": updated_count,
            "skipped_count": skipped_count,
            "failure_count": len(failed_rows),
            "errors": failed_rows,
        }), 200

    except csv.Error as e:
        if conn:
            conn.rollback()
        logger.error(f"CSV parsing error during import: {e}")
        return jsonify({"error": "CSV file could not be parsed: a field exceeds the maximum allowed size.",
                        "code": "csv_field_too_large"}), 400
    except Exception as e:
        if conn:
            conn.rollback() # Rollback on general error
        logger.error(f"Error importing CSV: {e}")
        return jsonify({"error": "Failed to import CSV"}), 500
    finally:
        if conn:
            release_db_connection(conn)

@warranties_bp.route('/admin/warranties', methods=['GET'])
@admin_required
def get_all_warranties():
    """Get all warranties from all users (admin only)"""
    conn = None
    try:
        conn = get_db_connection()
        conn.autocommit = True
        with conn.cursor() as cur:
            # Get all warranties from all users with user information (exclude archived by default)
            cur.execute('''
                SELECT
                    w.id, w.product_name, w.purchase_date, w.expiration_date, w.invoice_path, w.manual_path, w.other_document_path,
                    w.product_url, w.notes, w.purchase_price, w.user_id, w.created_at, w.updated_at, w.is_lifetime,
                    w.vendor, w.warranty_type, w.warranty_duration_years, w.warranty_duration_months, w.warranty_duration_days, w.product_photo_path, w.currency,
                    w.paperless_invoice_id, w.paperless_manual_id, w.paperless_photo_id, w.paperless_other_id,
                    w.invoice_url, w.manual_url, w.other_document_url,
                    u.username, u.email, u.first_name, u.last_name
                FROM warranties w
                JOIN users u ON w.user_id = u.id
                WHERE w.archived_at IS NULL
                ORDER BY u.username, w.is_lifetime ASC, w.expiration_date NULLS LAST, w.product_name
            ''')

            warranties = cur.fetchall()
            columns = [desc[0] for desc in cur.description]
            warranties_list = _hydrate_warranty_rows(
                cur,
                warranties,
                columns,
                include_user_display_name=True,
            )

            return jsonify(warranties_list)
    except Exception as e:
        logger.error(f"Error retrieving all warranties: {e}")
        return jsonify({"error": "Failed to retrieve all warranties"}), 500
    finally:
        if conn:
            release_db_connection(conn)

@warranties_bp.route('/warranties/global', methods=['GET'])
@token_required
def get_global_warranties():
    """Get all warranties from all users (public view for all authenticated users)"""
    conn = None
    try:
        # Check if global view is enabled for this user
        user_id = request.user['id']
        user_is_admin = request.user.get('is_admin', False)
        include_archived = request.args.get('include_archived', '').lower() == 'true'

        denied = check_global_view_access(user_is_admin)
        if denied is not None:
            return jsonify({"error": denied[0]}), denied[1]

        conn = get_db_connection()
        conn.autocommit = True
        with conn.cursor() as cur:
            if include_archived:
                cur.execute('''
                    SELECT
                        w.id, w.product_name, w.purchase_date, w.expiration_date, w.invoice_path, w.manual_path, w.other_document_path,
                        w.product_url, w.notes, w.purchase_price, w.user_id, w.created_at, w.updated_at, w.is_lifetime,
                        w.vendor, w.warranty_type, w.warranty_duration_years, w.warranty_duration_months, w.warranty_duration_days, w.product_photo_path, w.currency,
                        w.paperless_invoice_id, w.paperless_manual_id, w.paperless_photo_id, w.paperless_other_id,
                        w.invoice_url, w.manual_url, w.other_document_url, w.model_number, w.voided_at,
                        (w.archived_at IS NOT NULL) AS is_archived,
                        u.username, u.email, u.first_name, u.last_name
                    FROM warranties w
                    JOIN users u ON w.user_id = u.id
                    ORDER BY (w.archived_at IS NOT NULL) ASC, u.username, w.is_lifetime ASC, w.expiration_date NULLS LAST, w.product_name
                ''')
            else:
                cur.execute('''
                    SELECT
                        w.id, w.product_name, w.purchase_date, w.expiration_date, w.invoice_path, w.manual_path, w.other_document_path,
                        w.product_url, w.notes, w.purchase_price, w.user_id, w.created_at, w.updated_at, w.is_lifetime,
                        w.vendor, w.warranty_type, w.warranty_duration_years, w.warranty_duration_months, w.warranty_duration_days, w.product_photo_path, w.currency,
                        w.paperless_invoice_id, w.paperless_manual_id, w.paperless_photo_id, w.paperless_other_id,
                        w.invoice_url, w.manual_url, w.other_document_url, w.model_number, w.voided_at,
                        u.username, u.email, u.first_name, u.last_name
                    FROM warranties w
                    JOIN users u ON w.user_id = u.id
                    WHERE w.archived_at IS NULL
                    ORDER BY u.username, w.is_lifetime ASC, w.expiration_date NULLS LAST, w.product_name
                ''')

            warranties = cur.fetchall()
            columns = [desc[0] for desc in cur.description]
            warranties_list = _hydrate_warranty_rows(
                cur,
                warranties,
                columns,
                viewer_user_id=user_id,
                viewer_is_admin=user_is_admin,
                include_user_display_name=True,
                redact_non_owner_private=True,
            )

            return jsonify(warranties_list)
    except Exception as e:
        logger.error(f"Error retrieving global warranties: {e}")
        return jsonify({"error": "Failed to retrieve global warranties"}), 500
    finally:
        if conn:
            release_db_connection(conn)


@warranties_bp.route('/warranties/global/archived', methods=['GET'])
@token_required
def get_global_warranties_archived():
    """Get archived warranties from all users (public view for all authenticated users)"""
    conn = None
    try:
        # Check if global view is enabled for this user
        user_id = request.user['id']
        user_is_admin = request.user.get('is_admin', False)

        denied = check_global_view_access(user_is_admin)
        if denied is not None:
            return jsonify({"error": denied[0]}), denied[1]

        conn = get_db_connection()
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute('''
                SELECT
                    w.id, w.product_name, w.purchase_date, w.expiration_date, w.invoice_path, w.manual_path, w.other_document_path,
                    w.product_url, w.notes, w.purchase_price, w.user_id, w.created_at, w.updated_at, w.is_lifetime,
                    w.vendor, w.warranty_type, w.warranty_duration_years, w.warranty_duration_months, w.warranty_duration_days, w.product_photo_path, w.currency,
                    w.paperless_invoice_id, w.paperless_manual_id, w.paperless_photo_id, w.paperless_other_id,
                    w.invoice_url, w.manual_url, w.other_document_url, w.model_number, w.voided_at,
                    u.username, u.email, u.first_name, u.last_name
                FROM warranties w
                JOIN users u ON w.user_id = u.id
                WHERE w.archived_at IS NOT NULL
                ORDER BY w.archived_at DESC NULLS LAST, w.updated_at DESC NULLS LAST, w.product_name
            ''')

            warranties = cur.fetchall()
            columns = [desc[0] for desc in cur.description]
            warranties_list = _hydrate_warranty_rows(
                cur,
                warranties,
                columns,
                viewer_user_id=user_id,
                viewer_is_admin=user_is_admin,
                include_user_display_name=True,
                redact_non_owner_private=True,
            )

            return jsonify(warranties_list)
    except Exception as e:
        logger.error(f"Error retrieving archived global warranties: {e}")
        return jsonify({"error": "Failed to retrieve archived global warranties"}), 500
    finally:
        if conn:
            release_db_connection(conn)


@warranties_bp.route('/currencies', methods=['GET'])
@token_required
def get_currencies():
    """Get list of available currencies with their symbols"""
    global _CURRENCIES_JSON_CACHE
    try:
        if _CURRENCIES_JSON_CACHE is not None:
            resp = Response(_CURRENCIES_JSON_CACHE, mimetype='application/json')
            resp.headers['Cache-Control'] = 'private, max-age=3600'
            return resp

        currencies = [
            {'code': 'USD', 'name': 'US Dollar', 'symbol': '$'},
            {'code': 'EUR', 'name': 'Euro', 'symbol': '€'},
            {'code': 'GBP', 'name': 'British Pound', 'symbol': '£'},
            {'code': 'JPY', 'name': 'Japanese Yen', 'symbol': '¥'},
            {'code': 'CNY', 'name': 'Chinese Yuan', 'symbol': '¥'},
            {'code': 'INR', 'name': 'Indian Rupee', 'symbol': '₹'},
            {'code': 'KRW', 'name': 'South Korean Won', 'symbol': '₩'},
            {'code': 'CHF', 'name': 'Swiss Franc', 'symbol': 'CHF'},
            {'code': 'CAD', 'name': 'Canadian Dollar', 'symbol': 'C$'},
            {'code': 'AUD', 'name': 'Australian Dollar', 'symbol': 'A$'},
            {'code': 'SEK', 'name': 'Swedish Krona', 'symbol': 'kr'},
            {'code': 'NOK', 'name': 'Norwegian Krone', 'symbol': 'kr'},
            {'code': 'DKK', 'name': 'Danish Krone', 'symbol': 'kr'},
            {'code': 'PLN', 'name': 'Polish Złoty', 'symbol': 'zł'},
            {'code': 'CZK', 'name': 'Czech Koruna', 'symbol': 'Kč'},
            {'code': 'HUF', 'name': 'Hungarian Forint', 'symbol': 'Ft'},
            {'code': 'BGN', 'name': 'Bulgarian Lev', 'symbol': 'лв'},
            {'code': 'RON', 'name': 'Romanian Leu', 'symbol': 'lei'},
            {'code': 'HRK', 'name': 'Croatian Kuna', 'symbol': 'kn'},
            {'code': 'RUB', 'name': 'Russian Ruble', 'symbol': '₽'},
            {'code': 'BRL', 'name': 'Brazilian Real', 'symbol': 'R$'},
            {'code': 'MXN', 'name': 'Mexican Peso', 'symbol': '$'},
            {'code': 'ARS', 'name': 'Argentine Peso', 'symbol': '$'},
            {'code': 'CLP', 'name': 'Chilean Peso', 'symbol': '$'},
            {'code': 'COP', 'name': 'Colombian Peso', 'symbol': '$'},
            {'code': 'PEN', 'name': 'Peruvian Sol', 'symbol': 'S/'},
            {'code': 'VES', 'name': 'Venezuelan Bolívar', 'symbol': 'Bs'},
            {'code': 'ZAR', 'name': 'South African Rand', 'symbol': 'R'},
            {'code': 'EGP', 'name': 'Egyptian Pound', 'symbol': '£'},
            {'code': 'NGN', 'name': 'Nigerian Naira', 'symbol': '₦'},
            {'code': 'KES', 'name': 'Kenyan Shilling', 'symbol': 'KSh'},
            {'code': 'GHS', 'name': 'Ghanaian Cedi', 'symbol': '₵'},
            {'code': 'MAD', 'name': 'Moroccan Dirham', 'symbol': 'DH'},
            {'code': 'TND', 'name': 'Tunisian Dinar', 'symbol': 'DT'},
            {'code': 'AED', 'name': 'UAE Dirham', 'symbol': 'AED'},
            {'code': 'SAR', 'name': 'Saudi Riyal', 'symbol': 'SR'},
            {'code': 'QAR', 'name': 'Qatari Riyal', 'symbol': 'QR'},
            {'code': 'KWD', 'name': 'Kuwaiti Dinar', 'symbol': 'KD'},
            {'code': 'BHD', 'name': 'Bahraini Dinar', 'symbol': 'BD'},
            {'code': 'OMR', 'name': 'Omani Rial', 'symbol': 'OR'},
            {'code': 'JOD', 'name': 'Jordanian Dinar', 'symbol': 'JD'},
            {'code': 'LBP', 'name': 'Lebanese Pound', 'symbol': 'LL'},
            {'code': 'ILS', 'name': 'Israeli Shekel', 'symbol': '₪'},
            {'code': 'TRY', 'name': 'Turkish Lira', 'symbol': '₺'},
            {'code': 'IRR', 'name': 'Iranian Rial', 'symbol': '﷼'},
            {'code': 'PKR', 'name': 'Pakistani Rupee', 'symbol': '₨'},
            {'code': 'BDT', 'name': 'Bangladeshi Taka', 'symbol': '৳'},
            {'code': 'LKR', 'name': 'Sri Lankan Rupee', 'symbol': 'Rs'},
            {'code': 'NPR', 'name': 'Nepalese Rupee', 'symbol': 'Rs'},
            {'code': 'BTN', 'name': 'Bhutanese Ngultrum', 'symbol': 'Nu'},
            {'code': 'MMK', 'name': 'Myanmar Kyat', 'symbol': 'K'},
            {'code': 'THB', 'name': 'Thai Baht', 'symbol': '฿'},
            {'code': 'VND', 'name': 'Vietnamese Dong', 'symbol': '₫'},
            {'code': 'LAK', 'name': 'Lao Kip', 'symbol': '₭'},
            {'code': 'KHR', 'name': 'Cambodian Riel', 'symbol': '៛'},
            {'code': 'MYR', 'name': 'Malaysian Ringgit', 'symbol': 'RM'},
            {'code': 'SGD', 'name': 'Singapore Dollar', 'symbol': 'S$'},
            {'code': 'IDR', 'name': 'Indonesian Rupiah', 'symbol': 'Rp'},
            {'code': 'PHP', 'name': 'Philippine Peso', 'symbol': '₱'},
            {'code': 'TWD', 'name': 'Taiwan Dollar', 'symbol': 'NT$'},
            {'code': 'HKD', 'name': 'Hong Kong Dollar', 'symbol': 'HK$'},
            {'code': 'MOP', 'name': 'Macanese Pataca', 'symbol': 'MOP'},
            {'code': 'KPW', 'name': 'North Korean Won', 'symbol': '₩'},
            {'code': 'MNT', 'name': 'Mongolian Tugrik', 'symbol': '₮'},
            {'code': 'KZT', 'name': 'Kazakhstani Tenge', 'symbol': '₸'},
            {'code': 'UZS', 'name': 'Uzbekistani Som', 'symbol': 'soʻm'},
            {'code': 'TJS', 'name': 'Tajikistani Somoni', 'symbol': 'SM'},
            {'code': 'KGS', 'name': 'Kyrgyzstani Som', 'symbol': 'с'},
            {'code': 'TMT', 'name': 'Turkmenistani Manat', 'symbol': 'T'},
            {'code': 'AFN', 'name': 'Afghan Afghani', 'symbol': '؋'},
            {'code': 'AMD', 'name': 'Armenian Dram', 'symbol': '֏'},
            {'code': 'AZN', 'name': 'Azerbaijani Manat', 'symbol': '₼'},
            {'code': 'GEL', 'name': 'Georgian Lari', 'symbol': '₾'},
            {'code': 'MDL', 'name': 'Moldovan Leu', 'symbol': 'L'},
            {'code': 'UAH', 'name': 'Ukrainian Hryvnia', 'symbol': '₴'},
            {'code': 'BYN', 'name': 'Belarusian Ruble', 'symbol': 'Br'},
            {'code': 'RSD', 'name': 'Serbian Dinar', 'symbol': 'дин'},
            {'code': 'MKD', 'name': 'Macedonian Denar', 'symbol': 'ден'},
            {'code': 'ALL', 'name': 'Albanian Lek', 'symbol': 'L'},
            {'code': 'BAM', 'name': 'Bosnia-Herzegovina Mark', 'symbol': 'KM'},
            {'code': 'ISK', 'name': 'Icelandic Króna', 'symbol': 'kr'},
            {'code': 'FJD', 'name': 'Fijian Dollar', 'symbol': 'FJ$'},
            {'code': 'PGK', 'name': 'Papua New Guinea Kina', 'symbol': 'K'},
            {'code': 'SBD', 'name': 'Solomon Islands Dollar', 'symbol': 'SI$'},
            {'code': 'TOP', 'name': 'Tongan Paʻanga', 'symbol': 'T$'},
            {'code': 'VUV', 'name': 'Vanuatu Vatu', 'symbol': 'VT'},
            {'code': 'WST', 'name': 'Samoan Tala', 'symbol': 'WS$'},
            {'code': 'XPF', 'name': 'CFP Franc', 'symbol': '₣'},
            {'code': 'NZD', 'name': 'New Zealand Dollar', 'symbol': 'NZ$'}
        ]
        _CURRENCIES_JSON_CACHE = json.dumps(currencies, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        resp = Response(_CURRENCIES_JSON_CACHE, mimetype='application/json')
        resp.headers['Cache-Control'] = 'private, max-age=3600'
        return resp
        
    except Exception as e:
        logger.error(f"Error getting currencies: {e}")
        return jsonify([{'code': 'USD', 'name': 'US Dollar', 'symbol': '$'}]), 500


@warranties_bp.route('/debug/warranty/<int:warranty_id>', methods=['GET'])
@token_required
def get_warranty_debug(warranty_id):
    """Get detailed information about a specific warranty (for debugging/status page)"""
    conn = None
    try:
        user_id = request.user['id']
        is_admin = request.user.get('is_admin', False)
        
        conn = get_db_connection()
        with conn.cursor() as cur:
            # Admins may view any warranty. Non-admins may too when global
            # view is enabled and not restricted to admins, matching the
            # list and claims endpoints and the shared-instance design:
            # with global view on, any user sees all users' information.
            # Otherwise a non-admin is restricted to their own warranties.
            can_view_all = is_admin
            if not is_admin:
                can_view_all = check_global_view_access(False, cur=cur) is None

            # Check if warranty exists and user has access to it
            if can_view_all:
                cur.execute('''
                    SELECT w.id, w.product_name, w.purchase_date, w.expiration_date, w.invoice_path, w.manual_path, w.other_document_path, 
                           w.product_url, w.notes, w.purchase_price, w.user_id, w.created_at, w.updated_at, w.is_lifetime, 
                           w.vendor, w.warranty_type, w.warranty_duration_years, w.warranty_duration_months, w.warranty_duration_days, 
                           w.product_photo_path, w.currency, w.paperless_invoice_id, w.paperless_manual_id, w.paperless_photo_id, w.paperless_other_id,
                           u.username, u.email, u.first_name, u.last_name,
                           (SELECT COUNT(*) FROM warranty_expiry_history h WHERE h.warranty_id = w.id) AS expiry_change_count,
                    (SELECT COUNT(*) FROM warranty_note_entries n WHERE n.warranty_id = w.id) AS note_entry_count
                    FROM warranties w
                    JOIN users u ON w.user_id = u.id
                    WHERE w.id = %s
                ''', (warranty_id,))
            else:
                cur.execute('''
                    SELECT w.id, w.product_name, w.purchase_date, w.expiration_date, w.invoice_path, w.manual_path, w.other_document_path, 
                           w.product_url, w.notes, w.purchase_price, w.user_id, w.created_at, w.updated_at, w.is_lifetime, 
                           w.vendor, w.warranty_type, w.warranty_duration_years, w.warranty_duration_months, w.warranty_duration_days, 
                           w.product_photo_path, w.currency, w.paperless_invoice_id, w.paperless_manual_id, w.paperless_photo_id, w.paperless_other_id,
                           u.username, u.email, u.first_name, u.last_name,
                           (SELECT COUNT(*) FROM warranty_expiry_history h WHERE h.warranty_id = w.id) AS expiry_change_count,
                    (SELECT COUNT(*) FROM warranty_note_entries n WHERE n.warranty_id = w.id) AS note_entry_count
                    FROM warranties w
                    JOIN users u ON w.user_id = u.id
                    WHERE w.id = %s AND w.user_id = %s
                ''', (warranty_id, user_id))
            
            warranty = cur.fetchone()
            
            if not warranty:
                return jsonify({"error": "Warranty not found or you don't have permission to access it"}), 404
            
            # Convert to dictionary
            columns = [desc[0] for desc in cur.description]
            warranty_dict = dict(zip(columns, warranty))
            
            # Convert date objects to ISO format strings for JSON serialization
            for key, value in warranty_dict.items():
                if isinstance(value, (datetime, date)):
                    warranty_dict[key] = value.isoformat()
                # Convert Decimal objects to float for JSON serialization
                elif isinstance(value, (Decimal, float)):
                    num = float(value)
                    warranty_dict[key] = num if math.isfinite(num) else None
            
            # Get serial numbers for this warranty
            cur.execute('SELECT serial_number FROM serial_numbers WHERE warranty_id = %s', (warranty_id,))
            serial_numbers = [row[0] for row in cur.fetchall()]
            warranty_dict['serial_numbers'] = serial_numbers
            
            # Get tags for this warranty
            cur.execute('''
                SELECT t.id, t.name, t.color
                FROM tags t
                JOIN warranty_tags wt ON t.id = wt.tag_id
                WHERE wt.warranty_id = %s
                ORDER BY t.name
            ''', (warranty_id,))
            tags = [{'id': t[0], 'name': t[1], 'color': t[2]} for t in cur.fetchall()]
            warranty_dict['tags'] = tags
            
            # Add user display name for better UI (if admin is viewing)
            if is_admin:
                first_name = warranty_dict.get('first_name', '').strip() if warranty_dict.get('first_name') else ''
                last_name = warranty_dict.get('last_name', '').strip() if warranty_dict.get('last_name') else ''
                username = warranty_dict.get('username', '').strip() if warranty_dict.get('username') else ''
                
                if first_name and last_name:
                    warranty_dict['user_display_name'] = f"{first_name} {last_name}"
                elif first_name:
                    warranty_dict['user_display_name'] = first_name
                elif username:
                    warranty_dict['user_display_name'] = username
                else:
                    warranty_dict['user_display_name'] = 'Unknown User'

            # Do not expose another user's email address or private
            # "other document" references in global view to non-admins.
            if not is_admin and warranty_dict.get('user_id') != user_id:
                warranty_dict.pop('email', None)
                warranty_dict['other_document_path'] = None
                if 'other_document_url' in warranty_dict:
                    warranty_dict['other_document_url'] = None
                warranty_dict['paperless_other_id'] = None
            
            return jsonify(warranty_dict)
            
    except Exception as e:
        logger.error(f"Error retrieving warranty {warranty_id}: {e}")
        return jsonify({"error": "Failed to retrieve warranty"}), 500
    finally:
        if conn:
            release_db_connection(conn)


@warranties_bp.route('/warranties/<int:warranty_id>/expiry-history', methods=['GET'])
@token_required
def get_warranty_expiry_history(warranty_id):
    """Get recorded expiration date / lifetime changes for a warranty (issue #209)."""
    conn = None
    try:
        user_id = request.user['id']
        is_admin = request.user.get('is_admin', False)

        conn = get_db_connection()
        with conn.cursor() as cur:
            # Match get_warranty_debug access rules: owner, admin, or any
            # authenticated user when global view is enabled and not admin-only.
            can_view_all = is_admin
            if not is_admin:
                can_view_all = check_global_view_access(False, cur=cur) is None

            if can_view_all:
                cur.execute('SELECT id FROM warranties WHERE id = %s', (warranty_id,))
            else:
                cur.execute(
                    'SELECT id FROM warranties WHERE id = %s AND user_id = %s',
                    (warranty_id, user_id),
                )
            if not cur.fetchone():
                return jsonify({"error": "Warranty not found or access denied"}), 404

            cur.execute('''
                SELECT
                    h.id,
                    h.warranty_id,
                    h.previous_expiration_date,
                    h.new_expiration_date,
                    h.previous_is_lifetime,
                    h.new_is_lifetime,
                    h.reason,
                    h.changed_at,
                    u.first_name,
                    u.last_name,
                    u.username
                FROM warranty_expiry_history h
                LEFT JOIN users u ON h.changed_by_user_id = u.id
                WHERE h.warranty_id = %s
                ORDER BY h.changed_at DESC, h.id DESC
            ''', (warranty_id,))

            history = []
            for row in cur.fetchall():
                first_name = row[8].strip() if row[8] else ''
                last_name = row[9].strip() if row[9] else ''
                username = row[10].strip() if row[10] else ''
                if first_name and last_name:
                    changed_by = f"{first_name} {last_name}"
                elif first_name:
                    changed_by = first_name
                elif username:
                    changed_by = username
                else:
                    changed_by = None

                history.append({
                    'id': row[0],
                    'warranty_id': row[1],
                    'previous_expiration_date': row[2].isoformat() if row[2] else None,
                    'new_expiration_date': row[3].isoformat() if row[3] else None,
                    'previous_is_lifetime': bool(row[4]),
                    'new_is_lifetime': bool(row[5]),
                    'reason': row[6],
                    'changed_at': row[7].isoformat() if row[7] else None,
                    'changed_by': changed_by,
                })

            return jsonify(history), 200
    except Exception as e:
        logger.error(f"Error retrieving expiry history for warranty {warranty_id}: {e}")
        return jsonify({"error": "Failed to retrieve expiry history"}), 500
    finally:
        if conn:
            release_db_connection(conn)

@warranties_bp.route('/timezones', methods=['GET'])
@token_required
def get_timezones():
    """Get list of available timezones grouped by region"""
    global _TIMEZONES_JSON_CACHE
    try:
        if _TIMEZONES_JSON_CACHE is not None:
            resp = Response(_TIMEZONES_JSON_CACHE, mimetype='application/json')
            resp.headers['Cache-Control'] = 'private, max-age=3600'
            return resp, 200

        # Get all timezones and group them by region
        all_timezones = available_timezones()
        grouped_timezones = {}
        
        for tz in sorted(all_timezones):
            # Skip deprecated/non-standard timezones
            if '/' not in tz or tz.startswith(('Etc/', 'SystemV/', 'US/', 'posix/', 'right/')):
                continue
                
            region = tz.split('/')[0]
            if region not in grouped_timezones:
                grouped_timezones[region] = []
            
            # Create display name (replace underscores with spaces)
            display_name = tz.split('/', 1)[1].replace('_', ' ')
            grouped_timezones[region].append({
                'value': tz,
                'label': display_name,
                'full_name': tz
            })
        
        # Convert to frontend expected format: array of objects with region and timezones
        timezone_groups_array = [
            {
                'region': 'UTC',
                'timezones': [
                    {
                        'value': 'UTC',
                        'label': 'UTC (Coordinated Universal Time)',
                        'full_name': 'UTC'
                    }
                ]
            }
        ]
        for region, timezones in grouped_timezones.items():
            timezone_groups_array.append({
                'region': region,
                'timezones': timezones
            })

        _TIMEZONES_JSON_CACHE = json.dumps(timezone_groups_array, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        resp = Response(_TIMEZONES_JSON_CACHE, mimetype='application/json')
        resp.headers['Cache-Control'] = 'private, max-age=3600'
        return resp, 200
        
    except Exception as e:
        logger.error(f"Error getting timezones: {e}")
        # Return a basic fallback list in correct format
        fallback_timezones = [
            {
                'region': 'UTC',
                'timezones': [{'value': 'UTC', 'label': 'UTC', 'full_name': 'UTC'}]
            },
            {
                'region': 'America',
                'timezones': [
                    {'value': 'America/New_York', 'label': 'New York', 'full_name': 'America/New_York'},
                    {'value': 'America/Chicago', 'label': 'Chicago', 'full_name': 'America/Chicago'},
                    {'value': 'America/Denver', 'label': 'Denver', 'full_name': 'America/Denver'},
                    {'value': 'America/Los_Angeles', 'label': 'Los Angeles', 'full_name': 'America/Los_Angeles'},
                    {'value': 'America/Halifax', 'label': 'Halifax', 'full_name': 'America/Halifax'}
                ]
            },
            {
                'region': 'Europe',
                'timezones': [
                    {'value': 'Europe/London', 'label': 'London', 'full_name': 'Europe/London'},
                    {'value': 'Europe/Paris', 'label': 'Paris', 'full_name': 'Europe/Paris'},
                    {'value': 'Europe/Berlin', 'label': 'Berlin', 'full_name': 'Europe/Berlin'}
                ]
            }
        ]
        return jsonify(fallback_timezones), 200

@warranties_bp.route('/locales', methods=['GET'])
def get_locales():
    """Get list of supported locales/languages"""
    global _LOCALES_JSON_CACHE
    try:
        if _LOCALES_JSON_CACHE is not None:
            resp = Response(_LOCALES_JSON_CACHE, mimetype='application/json')
            resp.headers['Cache-Control'] = 'public, max-age=3600'
            return resp, 200

        # Import the supported languages from localization
        try:
            from .localization import SUPPORTED_LANGUAGES
        except ImportError:
            from localization import SUPPORTED_LANGUAGES
        
        # Language code to name mapping
        language_names = {
            'en': 'English',
            'fr': 'Français',
            'es': 'Español', 
            'de': 'Deutsch',
            'it': 'Italiano',
            'cs': 'Čeština',
            'nl': 'Nederlands',
            'hi': 'हिन्दी',
            'fa': 'فارسی',
            'ar': 'العربية',
            'ru': 'Русский',
            'uk': 'Українська',
            'zh_CN': '简体中文',
            'zh_HK': '繁體中文',
            'ja': '日本語',
            'pt': 'Português',
            'ko': '한국어',
            'tr': 'Türkçe',
            'pl': 'Polski',
            'he': 'עברית',
            'da': 'Dansk'
        }
        
        locales = []
        for lang_code in SUPPORTED_LANGUAGES:
            locales.append({
                'code': lang_code,
                'name': language_names.get(lang_code, lang_code),
                'native_name': language_names.get(lang_code, lang_code)
            })

        _LOCALES_JSON_CACHE = json.dumps(locales, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        resp = Response(_LOCALES_JSON_CACHE, mimetype='application/json')
        resp.headers['Cache-Control'] = 'public, max-age=3600'
        return resp, 200
        
    except ImportError:
        # Fallback if localization module is not available
        fallback_locales = [
            {'code': 'en', 'name': 'English', 'native_name': 'English'},
            {'code': 'fr', 'name': 'French', 'native_name': 'Français'},
            {'code': 'es', 'name': 'Spanish', 'native_name': 'Español'},
            {'code': 'de', 'name': 'German', 'native_name': 'Deutsch'}
        ]
        return jsonify(fallback_locales), 200
    except Exception as e:
        logger.error(f"Error getting locales: {e}")
        return jsonify([{'code': 'en', 'name': 'English', 'native_name': 'English'}]), 500

# ====== WARRANTY CLAIMS ENDPOINTS ======

@warranties_bp.route('/warranties/<int:warranty_id>/claims', methods=['POST'])
@token_required
def create_claim(warranty_id):
    """Create a new warranty claim"""
    conn = None
    cur = None
    
    try:
        user_id = request.user['id']
        data = request.get_json()
        if not data:
            return jsonify({'error': 'No data provided'}), 400
            
        # Verify warranty exists and user owns it
        conn = get_db_connection()
        cur = conn.cursor()
        
        cur.execute("""
            SELECT id, product_name, voided_at FROM warranties
            WHERE id = %s AND user_id = %s
        """, (warranty_id, user_id))

        warranty = cur.fetchone()
        if not warranty:
            return jsonify({'error': 'Warranty not found or access denied'}), 404

        # A voided warranty's coverage is dead, so it cannot gain new
        # claims. Claims recorded before the void stay editable.
        if warranty[2] is not None:
            return jsonify({
                'error': 'Claims cannot be added to a voided warranty. Un-void the warranty first.',
                'code': 'warranty_voided',
            }), 400
        
        # Validate required fields
        claim_date = data.get('claim_date')
        status = data.get('status', 'Submitted')

        # Process optional fields, converting empty strings to None for the database
        claim_number_raw = data.get('claim_number')
        claim_number = claim_number_raw.strip() if claim_number_raw else None

        description_raw = data.get('description')
        description = description_raw.strip() if description_raw else None

        resolution_raw = data.get('resolution')
        resolution = resolution_raw.strip() if resolution_raw else None

        resolution_date = data.get('resolution_date')

        if not claim_date:
            return jsonify({'error': 'Claim date is required'}), 400

        # Parse dates
        try:
            parsed_claim_date = parse_unambiguous_date(claim_date)
        except (ValueError, TypeError) as e:
            return jsonify({'error': f'Invalid claim date format. {e}'}), 400

        parsed_resolution_date = None
        if resolution_date:
            try:
                parsed_resolution_date = parse_unambiguous_date(resolution_date)
            except (ValueError, TypeError) as e:
                return jsonify({'error': f'Invalid resolution date format. {e}'}), 400

        # Validate status
        valid_statuses = ['Submitted', 'In Progress', 'Approved', 'Denied', 'Resolved', 'Cancelled']
        if status not in valid_statuses:
            return jsonify({'error': f"Invalid claim status. Must be one of: {', '.join(valid_statuses)}",
                            'code': 'invalid_claim_status',
                            'valid_statuses': valid_statuses}), 400

        # Insert new claim
        cur.execute("""
            INSERT INTO warranty_claims 
            (warranty_id, claim_date, status, claim_number, description, resolution, resolution_date)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            RETURNING id, created_at, updated_at
        """, (warranty_id, parsed_claim_date, status, claim_number, description, 
              resolution, parsed_resolution_date))
        
        result = cur.fetchone()
        claim_id = result[0]
        created_at = result[1]
        updated_at = result[2]
        
        conn.commit()
        
        # Return the created claim
        claim = {
            'id': claim_id,
            'warranty_id': warranty_id,
            'claim_date': parsed_claim_date.isoformat(),
            'status': status,
            'claim_number': claim_number,
            'description': description,
            'resolution': resolution,
            'resolution_date': parsed_resolution_date.isoformat() if parsed_resolution_date else None,
            'created_at': created_at.isoformat() if created_at else None,
            'updated_at': updated_at.isoformat() if updated_at else None,
            'documents': []
        }
        
        logger.info(f"Created claim {claim_id} for warranty {warranty_id} by user {user_id}")
        return jsonify(claim), 201
        
    except Exception as e:
        if conn:
            conn.rollback()
        logger.error(f"Error creating claim: {e}")
        return jsonify({'error': 'Internal server error'}), 500
        
    finally:
        if cur:
            cur.close()
        if conn:
            release_db_connection(conn)

@warranties_bp.route('/warranties/<int:warranty_id>/claims', methods=['GET'])
@token_required
def get_claims(warranty_id):
    """Get all claims for a warranty.

    Owner/admin only (GHSA-ccrw-mvp2-g39g). Claim metadata follows the
    same policy as claim documents and single-warranty exports, which
    withhold claims from non-owner global viewers.
    """
    conn = None
    cur = None
    
    try:
        user_id = request.user['id']
        is_admin = request.user.get('is_admin', False)
        
        conn = get_db_connection()
        cur = conn.cursor()
        
        cur.execute("""
            SELECT id, product_name, user_id FROM warranties
            WHERE id = %s
        """, (warranty_id,))

        warranty = cur.fetchone()
        if not warranty or not (is_admin or warranty[2] == user_id):
            return jsonify({'error': 'Warranty not found'}), 404
        
        # Get all claims for this warranty
        cur.execute("""
            SELECT id, warranty_id, claim_date, status, claim_number, description, 
                   resolution, resolution_date, created_at, updated_at
            FROM warranty_claims 
            WHERE warranty_id = %s
            ORDER BY claim_date DESC, created_at DESC
        """, (warranty_id,))
        
        claims = []
        for row in cur.fetchall():
            claim = {
                'id': row[0],
                'warranty_id': row[1],
                'claim_date': row[2].isoformat() if row[2] else None,
                'status': row[3],
                'claim_number': row[4],
                'description': row[5],
                'resolution': row[6],
                'resolution_date': row[7].isoformat() if row[7] else None,
                'created_at': row[8].isoformat() if row[8] else None,
                'updated_at': row[9].isoformat() if row[9] else None
            }
            claims.append(claim)

        # Embed each claim's documents (issue #148) in one extra query.
        # The caller is the owner or an admin at this point.
        if claims:
            claim_ids = [c['id'] for c in claims]
            cur.execute("""
                SELECT id, claim_id, original_filename, file_path, paperless_document_id, created_at
                FROM claim_documents
                WHERE claim_id = ANY(%s)
                ORDER BY created_at, id
            """, (claim_ids,))
            docs_by_claim = {}
            for drow in cur.fetchall():
                doc = {
                    'id': drow[0],
                    'claim_id': drow[1],
                    'original_filename': drow[2],
                    'file_path': drow[3],
                    'paperless_document_id': drow[4],
                    'created_at': drow[5].isoformat() if drow[5] else None
                }
                docs_by_claim.setdefault(drow[1], []).append(doc)
            for claim in claims:
                claim['documents'] = docs_by_claim.get(claim['id'], [])

        return jsonify(claims), 200
        
    except Exception as e:
        logger.error(f"Error getting claims: {e}")
        return jsonify({'error': 'Internal server error'}), 500
        
    finally:
        if cur:
            cur.close()
        if conn:
            release_db_connection(conn)


def _warranty_viewable_by(cur, warranty_id, user_id, is_admin):
    """Return the warranty's (id, user_id) row if the caller may view it.

    Admins and owners always may. Other users may only when global view
    is enabled and not restricted to admins, matching get_warranty_debug.
    Returns None both when the warranty does not exist
    and when the caller may not view it, so callers answer 404 in either
    case without revealing which one it is.
    """
    cur.execute("SELECT id, user_id FROM warranties WHERE id = %s", (warranty_id,))
    row = cur.fetchone()
    if not row:
        return None
    if is_admin or row[1] == user_id:
        return row
    if check_global_view_access(False, cur=cur) is None:
        return row
    return None


def _note_entry_dict(row):
    return {
        'id': row[0],
        'warranty_id': row[1],
        'user_id': row[2],
        'username': row[3],
        'text': row[4],
        'created_at': row[5].isoformat() if row[5] else None,
    }


@warranties_bp.route('/warranties/<int:warranty_id>/notes', methods=['GET'])
@token_required
def get_warranty_note_entries(warranty_id):
    """List the team note entries on a warranty, newest first by default.

    Accepts an optional ``sort`` query parameter (``newest``/``desc`` or
    ``oldest``/``asc``); omitted or unrecognized values default to newest
    first.

    Viewable by anyone who may view the warranty: the owner, an admin,
    or any authenticated user when global view allows it.
    """
    conn = None
    cur = None
    try:
        user_id = request.user['id']
        is_admin = request.user.get('is_admin', False)
        sort_param = (request.args.get('sort') or 'newest').strip().lower()
        conn = get_db_connection()
        cur = conn.cursor()
        if not _warranty_viewable_by(cur, warranty_id, user_id, is_admin):
            return jsonify({'error': 'Warranty not found'}), 404
        if sort_param in ('oldest', 'asc'):
            query = """
                SELECT e.id, e.warranty_id, e.user_id, u.username, e.note_text, e.created_at
                FROM warranty_note_entries e
                JOIN users u ON e.user_id = u.id
                WHERE e.warranty_id = %s
                ORDER BY e.created_at ASC, e.id ASC
            """
        else:
            query = """
                SELECT e.id, e.warranty_id, e.user_id, u.username, e.note_text, e.created_at
                FROM warranty_note_entries e
                JOIN users u ON e.user_id = u.id
                WHERE e.warranty_id = %s
                ORDER BY e.created_at DESC, e.id DESC
            """
        cur.execute(query, (warranty_id,))
        return jsonify([_note_entry_dict(row) for row in cur.fetchall()]), 200
    except Exception as e:
        logger.error(f"Error getting note entries: {e}")
        return jsonify({'error': 'Internal server error'}), 500
    finally:
        if cur:
            cur.close()
        if conn:
            release_db_connection(conn)


@warranties_bp.route('/warranties/<int:warranty_id>/notes', methods=['POST'])
@token_required
def create_warranty_note_entry(warranty_id):
    """Add a team note entry to a warranty.

    Allowed for the warranty owner or an admin. Global view is read-only
    for non-owners (GHSA-m6vc-fc4g-cr2h), so viewing a warranty does not
    grant note creation. The entry is attributed to the caller with the
    current time; the warranty's own notes field is untouched.
    """
    conn = None
    cur = None
    try:
        user_id = request.user['id']
        is_admin = request.user.get('is_admin', False)
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({'error': 'No data provided'}), 400
        text = data.get('text')
        if not isinstance(text, str) or not text.strip():
            return jsonify({'error': 'Note text is required'}), 400
        text = text.strip()
        if len(text) > 5000:
            return jsonify({'error': 'Note text must be 5000 characters or fewer'}), 400
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT user_id FROM warranties WHERE id = %s", (warranty_id,))
        warranty = cur.fetchone()
        if not warranty or not (is_admin or warranty[0] == user_id):
            return jsonify({'error': 'Warranty not found'}), 404
        cur.execute("""
            INSERT INTO warranty_note_entries (warranty_id, user_id, note_text)
            VALUES (%s, %s, %s)
            RETURNING id, created_at
        """, (warranty_id, user_id, text))
        entry_id, created_at = cur.fetchone()
        conn.commit()
        return jsonify({
            'id': entry_id,
            'warranty_id': warranty_id,
            'user_id': user_id,
            'username': request.user.get('username'),
            'text': text,
            'created_at': created_at.isoformat() if created_at else None,
        }), 201
    except Exception as e:
        logger.error(f"Error creating note entry: {e}")
        return jsonify({'error': 'Internal server error'}), 500
    finally:
        if cur:
            cur.close()
        if conn:
            release_db_connection(conn)


@warranties_bp.route('/warranties/<int:warranty_id>/notes/<int:entry_id>', methods=['DELETE'])
@token_required
def delete_warranty_note_entry(warranty_id, entry_id):
    """Delete a team note entry.

    Allowed for the entry's author, the warranty owner, or an admin.
    """
    conn = None
    cur = None
    try:
        user_id = request.user['id']
        is_admin = request.user.get('is_admin', False)
        conn = get_db_connection()
        cur = conn.cursor()
        warranty = _warranty_viewable_by(cur, warranty_id, user_id, is_admin)
        if not warranty:
            return jsonify({'error': 'Warranty not found'}), 404
        cur.execute("""
            SELECT id, user_id FROM warranty_note_entries
            WHERE id = %s AND warranty_id = %s
        """, (entry_id, warranty_id))
        entry = cur.fetchone()
        if not entry:
            return jsonify({'error': 'Note entry not found'}), 404
        if not (is_admin or entry[1] == user_id or warranty[1] == user_id):
            return jsonify({'error': 'Only the entry author, the warranty owner, or an admin may delete this note'}), 403
        cur.execute("DELETE FROM warranty_note_entries WHERE id = %s", (entry_id,))
        conn.commit()
        return jsonify({'success': True}), 200
    except Exception as e:
        logger.error(f"Error deleting note entry: {e}")
        return jsonify({'error': 'Internal server error'}), 500
    finally:
        if cur:
            cur.close()
        if conn:
            release_db_connection(conn)

@warranties_bp.route('/warranties/<int:warranty_id>/claims/<int:claim_id>', methods=['PUT'])
@token_required
def update_claim(warranty_id, claim_id):
    """Update a warranty claim"""
    conn = None
    cur = None
    
    try:
        user_id = request.user['id']
        data = request.get_json()
        if not data:
            return jsonify({'error': 'No data provided'}), 400
            
        # Verify warranty exists and user owns it
        conn = get_db_connection()
        cur = conn.cursor()
        
        cur.execute("""
            SELECT w.id, w.product_name 
            FROM warranties w
            JOIN warranty_claims c ON w.id = c.warranty_id
            WHERE w.id = %s AND c.id = %s AND w.user_id = %s
        """, (warranty_id, claim_id, user_id))
        
        result = cur.fetchone()
        if not result:
            return jsonify({'error': 'Warranty or claim not found or access denied'}), 404
        
        # Get current claim data
        cur.execute("""
            SELECT claim_date, status, claim_number, description, resolution, resolution_date
            FROM warranty_claims 
            WHERE id = %s AND warranty_id = %s
        """, (claim_id, warranty_id))
        
        current_claim = cur.fetchone()
        if not current_claim:
            return jsonify({'error': 'Claim not found'}), 404
        
        # Update fields (keep existing values if not provided)
        claim_date = data.get('claim_date')
        status = data.get('status', current_claim[1])
        claim_number = data.get('claim_number', current_claim[2])
        description = data.get('description', current_claim[3])
        resolution = data.get('resolution', current_claim[4])
        resolution_date = data.get('resolution_date', current_claim[5])
        
        # Parse dates
        if claim_date:
            try:
                parsed_claim_date = parse_unambiguous_date(claim_date)
            except (ValueError, TypeError) as e:
                return jsonify({'error': f'Invalid claim date format. {e}'}), 400
        else:
            parsed_claim_date = current_claim[0]
            
        if resolution_date:
            try:
                parsed_resolution_date = parse_unambiguous_date(resolution_date)
            except (ValueError, TypeError) as e:
                return jsonify({'error': f'Invalid resolution date format. {e}'}), 400
        else:
            parsed_resolution_date = current_claim[5]
        
        # Validate status
        valid_statuses = ['Submitted', 'In Progress', 'Approved', 'Denied', 'Resolved', 'Cancelled']
        if status not in valid_statuses:
            return jsonify({'error': f"Invalid claim status. Must be one of: {', '.join(valid_statuses)}",
                            'code': 'invalid_claim_status',
                            'valid_statuses': valid_statuses}), 400

        # Handle empty strings as None
        claim_number = claim_number.strip() if claim_number else None
        description = description.strip() if description else None
        resolution = resolution.strip() if resolution else None
        
        # Update the claim
        cur.execute("""
            UPDATE warranty_claims 
            SET claim_date = %s, status = %s, claim_number = %s, description = %s, 
                resolution = %s, resolution_date = %s, updated_at = CURRENT_TIMESTAMP
            WHERE id = %s AND warranty_id = %s
            RETURNING updated_at
        """, (parsed_claim_date, status, claim_number, description, resolution, 
              parsed_resolution_date, claim_id, warranty_id))
        
        updated_at = cur.fetchone()[0]
        conn.commit()
        
        # Return updated claim
        claim = {
            'id': claim_id,
            'warranty_id': warranty_id,
            'claim_date': parsed_claim_date.isoformat() if parsed_claim_date else None,
            'status': status,
            'claim_number': claim_number,
            'description': description,
            'resolution': resolution,
            'resolution_date': parsed_resolution_date.isoformat() if parsed_resolution_date else None,
            'updated_at': updated_at.isoformat() if updated_at else None
        }
        
        logger.info(f"Updated claim {claim_id} for warranty {warranty_id} by user {user_id}")
        return jsonify(claim), 200
        
    except Exception as e:
        if conn:
            conn.rollback()
        logger.error(f"Error updating claim: {e}")
        return jsonify({'error': 'Internal server error'}), 500
        
    finally:
        if cur:
            cur.close()
        if conn:
            release_db_connection(conn)

@warranties_bp.route('/warranties/<int:warranty_id>/claims/<int:claim_id>', methods=['DELETE'])
@token_required
def delete_claim(warranty_id, claim_id):
    """Delete a warranty claim"""
    conn = None
    cur = None
    
    try:
        user_id = request.user['id']
        # Verify warranty exists and user owns it
        conn = get_db_connection()
        cur = conn.cursor()
        
        cur.execute("""
            SELECT w.id, w.product_name 
            FROM warranties w
            JOIN warranty_claims c ON w.id = c.warranty_id
            WHERE w.id = %s AND c.id = %s AND w.user_id = %s
        """, (warranty_id, claim_id, user_id))
        
        result = cur.fetchone()
        if not result:
            return jsonify({'error': 'Warranty or claim not found or access denied'}), 404

        # Remember attached local files so they can be removed with the claim
        # (the claim_documents rows themselves cascade on delete)
        cur.execute("""
            SELECT file_path FROM claim_documents
            WHERE claim_id = %s AND file_path IS NOT NULL
        """, (claim_id,))
        document_files = [row[0] for row in cur.fetchall()]

        # Delete the claim
        cur.execute("""
            DELETE FROM warranty_claims
            WHERE id = %s AND warranty_id = %s
        """, (claim_id, warranty_id))

        if cur.rowcount == 0:
            return jsonify({'error': 'Claim not found'}), 404

        conn.commit()

        if document_files:
            _delete_stored_files(cur, document_files)
        
        logger.info(f"Deleted claim {claim_id} for warranty {warranty_id} by user {user_id}")
        return jsonify({'message': 'Claim deleted successfully'}), 200
        
    except Exception as e:
        if conn:
            conn.rollback()
        logger.error(f"Error deleting claim: {e}")
        return jsonify({'error': 'Internal server error'}), 500
        
    finally:
        if cur:
            cur.close()
        if conn:
            release_db_connection(conn)

 

# ============================
# Claim Documents (issue #148)
# ============================

def _serialize_claim_document(row):
    """Serialize a claim_documents row (id, claim_id, original_filename,
    file_path, paperless_document_id, created_at)."""
    return {
        'id': row[0],
        'claim_id': row[1],
        'original_filename': row[2],
        'file_path': row[3],
        'paperless_document_id': row[4],
        'created_at': row[5].isoformat() if row[5] else None
    }


def _verify_claim_ownership(cur, warranty_id, claim_id, user_id):
    """True when the user owns the warranty the claim belongs to."""
    cur.execute("""
        SELECT w.id
        FROM warranties w
        JOIN warranty_claims c ON w.id = c.warranty_id
        WHERE w.id = %s AND c.id = %s AND w.user_id = %s
    """, (warranty_id, claim_id, user_id))
    return cur.fetchone() is not None


@warranties_bp.route('/warranties/<int:warranty_id>/claims/<int:claim_id>/documents', methods=['POST'])
@token_required
def add_claim_document(warranty_id, claim_id):
    """Attach a document to a claim: a local file upload, or a link to an
    existing Paperless-ngx document (paperless_document_id form field)."""
    conn = None
    cur = None

    try:
        user_id = request.user['id']
        conn = get_db_connection()
        cur = conn.cursor()

        if not _verify_claim_ownership(cur, warranty_id, claim_id, user_id):
            return jsonify({'error': 'Warranty or claim not found or access denied'}), 404

        paperless_document_id = None
        raw_pid = request.form.get('paperless_document_id')
        if raw_pid:
            try:
                paperless_document_id = int(raw_pid)
            except (TypeError, ValueError):
                return jsonify({'error': 'Invalid paperless_document_id'}), 400

        # Claim documents follow the same Paperless linking rule as
        # warranties: another user's document cannot be linked here either
        # (GHSA-fv62-3hrm-gf83 / GHSA-3h89-rqfj-5674 via the claims path).
        if paperless_document_id is not None and not user_can_link_paperless_document(
                cur, user_id, request.user.get('is_admin', False), paperless_document_id):
            return jsonify({'error': 'You are not authorized to link this Paperless document',
                            'code': 'paperless_document_not_owned'}), 403

        db_file_path = None
        original_filename = None

        if paperless_document_id is not None:
            # Link an existing Paperless document; the local file input is ignored.
            original_filename = (request.form.get('original_filename') or '').strip() \
                or f'Paperless document {paperless_document_id}'
        elif 'file' in request.files and request.files['file'].filename:
            upload = request.files['file']
            if not allowed_file(upload.filename):
                return jsonify({'error': 'File type not allowed',
                                'code': 'file_type_not_allowed'}), 400
            filename = unique_upload_filename(upload.filename, infix="claim_")
            full_path = os.path.join(current_app.config['UPLOAD_FOLDER'], filename)
            try:
                upload.save(full_path)
            except OSError as e:
                logger.error(f"Error saving claim document {filename}: {e}")
                return jsonify({'error': 'Could not save the uploaded file'}), 500
            db_file_path = os.path.join('uploads', filename)
            original_filename = upload.filename
        else:
            return jsonify({'error': 'No file or paperless_document_id provided'}), 400

        if len(original_filename) > 255:
            original_filename = original_filename[:255]

        cur.execute("""
            INSERT INTO claim_documents
            (claim_id, original_filename, file_path, paperless_document_id)
            VALUES (%s, %s, %s, %s)
            RETURNING id, claim_id, original_filename, file_path, paperless_document_id, created_at
        """, (claim_id, original_filename, db_file_path, paperless_document_id))

        document = _serialize_claim_document(cur.fetchone())
        if paperless_document_id is not None:
            record_paperless_document_owner(cur, paperless_document_id, user_id)
        conn.commit()

        logger.info(f"Added document {document['id']} to claim {claim_id} by user {user_id}")
        return jsonify(document), 201

    except Exception as e:
        if conn:
            conn.rollback()
        logger.error(f"Error adding claim document: {e}")
        return jsonify({'error': 'Internal server error'}), 500

    finally:
        if cur:
            cur.close()
        if conn:
            release_db_connection(conn)


@warranties_bp.route('/warranties/<int:warranty_id>/claims/<int:claim_id>/documents', methods=['GET'])
@token_required
def get_claim_documents(warranty_id, claim_id):
    """List a claim's documents. Owner and admins only: claim documents are
    private even under global view, and their metadata (filenames, linked
    Paperless ids) stays private with them."""
    conn = None
    cur = None

    try:
        user_id = request.user['id']
        is_admin = request.user.get('is_admin', False)
        conn = get_db_connection()
        cur = conn.cursor()

        # The claim must exist under this warranty
        cur.execute("""
            SELECT w.user_id FROM warranties w
            JOIN warranty_claims c ON w.id = c.warranty_id
            WHERE w.id = %s AND c.id = %s
        """, (warranty_id, claim_id))
        owner_row = cur.fetchone()
        if not owner_row or (owner_row[0] != user_id and not is_admin):
            return jsonify({'error': 'Warranty or claim not found or access denied'}), 404

        cur.execute("""
            SELECT id, claim_id, original_filename, file_path, paperless_document_id, created_at
            FROM claim_documents
            WHERE claim_id = %s
            ORDER BY created_at, id
        """, (claim_id,))

        return jsonify([_serialize_claim_document(row) for row in cur.fetchall()]), 200

    except Exception as e:
        logger.error(f"Error getting claim documents: {e}")
        return jsonify({'error': 'Internal server error'}), 500

    finally:
        if cur:
            cur.close()
        if conn:
            release_db_connection(conn)


@warranties_bp.route('/warranties/<int:warranty_id>/claims/<int:claim_id>/documents/<int:document_id>', methods=['DELETE'])
@token_required
def delete_claim_document(warranty_id, claim_id, document_id):
    """Remove a document from a claim. Local files are deleted from disk;
    Paperless documents are only unlinked (never deleted from Paperless)."""
    conn = None
    cur = None

    try:
        user_id = request.user['id']
        conn = get_db_connection()
        cur = conn.cursor()

        if not _verify_claim_ownership(cur, warranty_id, claim_id, user_id):
            return jsonify({'error': 'Warranty or claim not found or access denied'}), 404

        cur.execute("""
            SELECT file_path FROM claim_documents
            WHERE id = %s AND claim_id = %s
        """, (document_id, claim_id))
        row = cur.fetchone()
        if not row:
            return jsonify({'error': 'Document not found'}), 404
        file_path = row[0]

        cur.execute("DELETE FROM claim_documents WHERE id = %s AND claim_id = %s",
                    (document_id, claim_id))
        conn.commit()

        _delete_stored_file(cur, file_path)

        logger.info(f"Deleted document {document_id} from claim {claim_id} by user {user_id}")
        return jsonify({'message': 'Document deleted successfully'}), 200

    except Exception as e:
        if conn:
            conn.rollback()
        logger.error(f"Error deleting claim document: {e}")
        return jsonify({'error': 'Internal server error'}), 500

    finally:
        if cur:
            cur.close()
        if conn:
            release_db_connection(conn)
