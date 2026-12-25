# backend/file_routes.py
from contextlib import contextmanager
from datetime import UTC, datetime
import logging
import mimetypes
import os
from pathlib import PurePosixPath
from urllib.parse import urlparse

from flask import Blueprint, Response, current_app, jsonify, request, send_from_directory
from werkzeug.security import safe_join

from .auth_utils import admin_required, token_required
from .db_handler import check_global_view_access, get_db_connection, release_db_connection
from .paperless_access import (
    check_paperless_document_access,
    claim_upload_ownership,
    record_paperless_document_owner,
    user_can_link_paperless_document,
    visible_paperless_document_ids,
)
from .paperless_handler import PaperlessHandler, get_paperless_handler
from .utils import allowed_file, validate_admin_http_url

file_bp = Blueprint('file_bp', __name__)
logger = logging.getLogger(__name__)

# Strictly passive MIME types that may render inline; active formats force attachment + sandbox CSP.
_SAFE_INLINE_MIME_TYPES = frozenset({
    'application/pdf', 'image/png', 'image/jpeg', 'image/webp', 'image/gif', 'text/plain',
})

_PAPERLESS_DOC_TYPE_COLUMNS = {
    'invoice': 'paperless_invoice_id',
    'manual': 'paperless_manual_id',
    'photo': 'paperless_photo_id',
    'other': 'paperless_other_id',
}


@contextmanager
def _db_conn(autocommit=False):
    """Borrow a DB connection using module globals so tests can monkeypatch them."""
    conn = get_db_connection()
    try:
        if autocommit:
            conn.autocommit = True
        yield conn
    finally:
        release_db_connection(conn)


def _acquire_paperless_handler(*, with_visible_ids_for=None):
    """Fetch PaperlessHandler (and optional visible IDs) and release the DB connection before HTTP I/O."""
    visible_ids = None
    with _db_conn(autocommit=True) as conn:
        handler = get_paperless_handler(conn)
        if handler and with_visible_ids_for is not None:
            with conn.cursor() as cur:
                visible_ids = visible_paperless_document_ids(cur, with_visible_ids_for, False)
    return handler, visible_ids


def _safe_serving_headers(raw_mimetype, filename_for_disposition):
    """Return (mimetype, content_disposition, csp) safe for serving user/Paperless files."""
    base_mime = (raw_mimetype or '').split(';', 1)[0].strip().lower()
    safe_name = os.path.basename(filename_for_disposition or 'document').replace('"', '').replace('\r', '').replace('\n', '')
    if base_mime in _SAFE_INLINE_MIME_TYPES:
        return base_mime, f'inline; filename="{safe_name}"', "default-src 'none'; frame-ancestors 'self'"
    return 'application/octet-stream', f'attachment; filename="{safe_name}"', 'sandbox'


def _apply_no_cache_headers(response, disposition, csp):
    response.headers['Content-Disposition'] = disposition
    response.headers['Content-Security-Policy'] = csp
    response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Expires'] = '0'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


def _is_safe_upload_subpath(rel_path):
    """Reject traversal, backslashes, absolute paths, and dotfiles (e.g. .secret_key)."""
    if not rel_path or rel_path.startswith('/') or '\\' in rel_path or '\x00' in rel_path:
        return False
    parts = PurePosixPath(rel_path).parts
    return bool(parts) and all(p not in ('', '.', '..') and not p.startswith('.') for p in parts)


def _resolve_upload_file_path(upload_dir, rel_path):
    """Safely resolve a file inside upload_dir, rejecting symlinks and escapes."""
    if not _is_safe_upload_subpath(rel_path):
        return None
    joined = safe_join(upload_dir, rel_path)
    if not joined or os.path.islink(joined):
        return None
    real_root = os.path.realpath(upload_dir)
    real_target = os.path.realpath(joined)
    try:
        if os.path.commonpath([real_root, real_target]) != real_root or real_target == real_root:
            return None
    except ValueError:
        return None
    return real_target


# ============================
# Shared file authorization
# ============================

def _check_file_access(cur, db_search_path, user_id, is_admin):
    """Shared authorization check for serving uploaded files ('ok', 'not_found', or 'forbidden')."""
    # Fast path: product_photo_path has a dedicated partial index (idx_warranties_photo_path).
    cur.execute(
        "SELECT w.id, w.user_id, TRUE AS is_shared "
        "FROM warranties w WHERE w.product_photo_path = %s",
        (db_search_path,),
    )
    photo_results = cur.fetchall() or []

    global_view_allowed = None

    def _is_global_view_allowed():
        nonlocal global_view_allowed
        if global_view_allowed is None:
            global_view_allowed = (
                check_global_view_access(is_admin, cur=cur) is None)
        return global_view_allowed

    if photo_results:
        if is_admin or any(uid == user_id for _wid, uid, _s in photo_results) or _is_global_view_allowed():
            return "ok"

    cur.execute(
        """
        SELECT w.id, w.user_id,
               (w.invoice_path = %s OR w.manual_path = %s) AS is_shared
        FROM warranties w
        WHERE w.invoice_path = %s OR w.manual_path = %s OR w.other_document_path = %s
        """,
        (db_search_path,) * 5,
    )
    results = photo_results + (cur.fetchall() or [])

    claim_owners = []
    if not results:
        cur.execute("""
            SELECT w.user_id
            FROM claim_documents d
            JOIN warranty_claims c ON d.claim_id = c.id
            JOIN warranties w ON c.warranty_id = w.id
            WHERE d.file_path = %s
        """, (db_search_path,))
        claim_owners = [row[0] for row in (cur.fetchall() or [])]

    if not results and not claim_owners:
        logger.warning(f"[FILE_AUTH] Unreferenced file access attempt: '{db_search_path}' by user {user_id}")
        return "not_found" if is_admin else "forbidden"
    if is_admin:
        return "ok"
    if not results:
        return "ok" if user_id in claim_owners else "forbidden"
    if any(uid == user_id for _wid, uid, _s in results):
        return "ok"
    if any(is_shared for _wid, _uid, is_shared in results) and _is_global_view_allowed():
        return "ok"

    logger.warning(f"[FILE_AUTH] Unauthorized file access attempt: '{db_search_path}' by user {user_id}")
    return "forbidden"


def _check_file_authorization(cur, db_search_path, user_id, is_admin):
    """Backward-compatible boolean wrapper around _check_file_access."""
    return _check_file_access(cur, db_search_path, user_id, is_admin) == "ok"


def _paperless_next_path(next_url):
    """Convert an absolute Paperless `next` pagination URL to path+query."""
    if next_url and next_url.startswith('http'):
        parts = urlparse(next_url)
        return parts.path + (('?' + parts.query) if parts.query else '')
    return next_url


def _paperless_upstream_error(label, exc):
    """Log the full upstream Paperless error and return a generic 400 response (CFG-10)."""
    logger.error(f"Paperless-ngx {label} failed: {exc}")
    status = getattr(getattr(exc, 'response', None), 'status_code', None)
    if status in (401, 403):
        msg = f'Paperless-ngx {label} failed: Paperless-ngx rejected the credentials.'
    else:
        msg = f'Paperless-ngx {label} failed. Check that Paperless-ngx is reachable.'
    return jsonify({'success': False, 'message': msg}), 400


def _serve_authorized_local_file(rel_path, *, strict_is_file_400=False):
    """Authorize and stream a local uploaded file with FILE-01 no-cache & CSP headers."""
    if not _is_safe_upload_subpath(rel_path):
        logger.warning(f"Rejected unsafe upload path '{rel_path}' by user {request.user['id']}")
        return jsonify({"message": "Invalid file path"}), 400

    db_search_path = f"uploads/{rel_path}"
    with _db_conn(autocommit=True) as conn:
        with conn.cursor() as cur:
            access = _check_file_access(cur, db_search_path, request.user['id'], request.user.get('is_admin', False))

    if access == "not_found":
        return jsonify({"message": "File not found"}), 404
    if access != "ok":
        return jsonify({"message": "You are not authorized to access this file"}), 403

    upload_dir = current_app.config['UPLOAD_FOLDER']
    full_path = _resolve_upload_file_path(upload_dir, rel_path)
    if not full_path or not os.path.exists(full_path):
        return jsonify({"message": "File not found"}), 404
    if not os.path.isfile(full_path):
        return jsonify({"message": "Invalid file" if strict_is_file_400 else "File not found"}), (400 if strict_is_file_400 else 404)

    guessed_mime, _ = mimetypes.guess_type(full_path)
    safe_mime, disposition, csp = _safe_serving_headers(guessed_mime, rel_path)
    response = send_from_directory(upload_dir, rel_path, mimetype=safe_mime, max_age=0, conditional=False)
    return _apply_no_cache_headers(response, disposition, csp)


# ============================
# Local & Paperless File Serving Routes
# ============================

@file_bp.route('/files/<path:filename>', methods=['GET', 'POST'])
@token_required
def serve_file(filename):
    """Serve an uploaded file with the same authorization checks as /secure-file/."""
    try:
        if not filename.startswith('uploads/'):
            return jsonify({"message": "Access denied"}), 403
        return _serve_authorized_local_file(filename[8:])
    except Exception as e:
        logger.error(f"Error serving file {filename}: {e}")
        return jsonify({"message": "Error accessing file"}), 500


@file_bp.route('/secure-file/<path:filename>', methods=['GET', 'POST'])
@token_required
def secure_file_access(filename):
    """Serve a local upload or proxy a Paperless-ngx document (`paperless-<id>`)."""
    try:
        if filename.startswith('paperless-'):
            try:
                return serve_paperless_document(int(filename[10:]))
            except ValueError:
                return jsonify({"message": "Invalid Paperless document ID"}), 400
        return _serve_authorized_local_file(filename, strict_is_file_400=True)
    except Exception as e:
        logger.error(f"[SECURE_FILE] Error serving '{filename}': {e}", exc_info=True)
        return jsonify({"message": "Error accessing file"}), 500


@file_bp.route('/paperless-file/<int:paperless_id>', methods=['GET'])
@token_required
def serve_paperless_document(paperless_id: int):
    """Serve a document from Paperless-ngx after checking Warracker ownership/global view."""
    try:
        user_id = request.user['id']
        is_admin = request.user.get('is_admin', False)

        # Authorize and read Paperless settings, then release the DB connection before HTTP I/O.
        with _db_conn(autocommit=True) as conn:
            with conn.cursor() as cur:
                access = check_paperless_document_access(cur, user_id, is_admin, paperless_id)
            if access == "not_found":
                return jsonify({"message": "Document not found"}), 404
            if access != "ok":
                return jsonify({"message": "You are not authorized to access this document"}), 403
            paperless_handler = get_paperless_handler(conn)

        if not paperless_handler:
            return jsonify({"message": "Paperless-ngx integration not available"}), 503

        success, content, message, content_type = paperless_handler.get_document_preview(paperless_id)
        if not success:
            logger.error(f"[PAPERLESS_FILE] Failed to retrieve document {paperless_id}: {message}")
            return jsonify({"message": "Document not found"}), 404

        safe_mime, disposition, csp = _safe_serving_headers(content_type, f"paperless_document_{paperless_id}")
        response = Response(content, mimetype=safe_mime, headers={'Content-Length': str(len(content))})
        return _apply_no_cache_headers(response, disposition, csp)
    except Exception as e:
        logger.error(f"[PAPERLESS_FILE] Error serving Paperless document {paperless_id}: {e}")
        return jsonify({"message": "Error retrieving document"}), 500


# ============================
# Paperless-ngx Integration Routes
# ============================

@file_bp.route('/paperless/upload', methods=['POST'])
@token_required
def paperless_upload():
    """Proxy endpoint to upload files to Paperless-ngx."""
    try:
        # Release the DB connection before polling Paperless (up to 10 minutes, #298).
        paperless_handler, _ = _acquire_paperless_handler()
        if not paperless_handler:
            return jsonify({"error": "Paperless-ngx integration is not enabled or configured"}), 400

        if 'file' not in request.files:
            return jsonify({"error": "No file provided"}), 400
        uploaded_file = request.files['file']
        if not uploaded_file.filename:
            return jsonify({"error": "No file selected"}), 400
        if not allowed_file(uploaded_file.filename):
            return jsonify({"error": "File type not allowed"}), 400

        title = request.form.get('title', uploaded_file.filename)
        document_type = request.form.get('document_type', 'warranty_document')
        tags = ['warracker', document_type]
        if request.form.get('warranty_id'):
            tags.append(f"warranty_{request.form.get('warranty_id')}")

        try:
            file_content = uploaded_file.read()
        except Exception as e:
            logger.error(f"Error reading file content: {e}")
            return jsonify({"error": "Error reading uploaded file"}), 400

        upload_started_at = datetime.now(UTC)
        try:
            success, document_id, message = paperless_handler.upload_document(
                file_content=file_content,
                filename=uploaded_file.filename,
                title=title,
                tags=tags,
                correspondent="Warracker",
            )
        except Exception as e:
            logger.error(f"Error during paperless upload: {e}")
            return jsonify({"error": "Upload to Paperless-ngx failed"}), 500

        if success:
            try:
                numeric_id = int(document_id)
                with _db_conn() as conn:
                    with conn.cursor() as cur:
                        claim_upload_ownership(cur, numeric_id, request.user['id'], upload_started_at)
                    conn.commit()
            except (TypeError, ValueError):
                pass
            return jsonify({"success": True, "document_id": document_id, "message": message}), 200

        # PPL-05: reveal duplicate document ID only when the requester may link it.
        revealed_id = document_id
        if document_id is not None:
            with _db_conn(autocommit=True) as conn:
                with conn.cursor() as cur:
                    if not user_can_link_paperless_document(
                        cur, request.user['id'], request.user.get('is_admin', False), document_id
                    ):
                        revealed_id = None
        return jsonify({"success": False, "document_id": revealed_id, "error": message}), 200
    except Exception as e:
        logger.error(f"Error in Paperless upload: {e}")
        return jsonify({"error": "Upload failed"}), 500


@file_bp.route('/paperless/test', methods=['POST'])
@admin_required
def test_paperless_connection():
    """Test connection to Paperless-ngx using request credentials or saved site settings."""
    try:
        data = request.get_json(silent=True) or {}
        url = (data.get('url') or '').strip()
        api_token = (data.get('api_token') or '').strip()
        if url and api_token:
            try:
                url = validate_admin_http_url(url, 'Paperless URL', allow_empty=False)
            except ValueError as err:
                return jsonify({"success": False, "error": str(err)}), 400
            paperless_handler = PaperlessHandler(url, api_token)
        else:
            paperless_handler, _ = _acquire_paperless_handler()
            if paperless_handler:
                try:
                    validate_admin_http_url(paperless_handler.base_url, 'Paperless URL', allow_empty=False)
                except ValueError as err:
                    return jsonify({"success": False, "error": str(err)}), 400

        if not paperless_handler:
            return jsonify({"error": "Paperless-ngx integration is not enabled or configured"}), 400

        success, message = paperless_handler.test_connection()
        if success:
            return jsonify({"success": True, "message": message}), 200
        return jsonify({"success": False, "error": message}), 400
    except Exception as e:
        logger.error(f"Error testing Paperless connection: {e}")
        return jsonify({"error": "Connection test failed"}), 500


@file_bp.route('/paperless/search', methods=['GET'])
@token_required
def paperless_search():
    """Search documents in Paperless-ngx, scoped to the requester's visible IDs for non-admins."""
    try:
        is_admin = request.user.get('is_admin', False)
        paperless_handler, visible_ids = _acquire_paperless_handler(
            with_visible_ids_for=None if is_admin else request.user['id']
        )
        if not paperless_handler:
            return jsonify({'success': False, 'message': 'Paperless-ngx not configured'}), 400

        limit = request.args.get('limit', request.args.get('page_size', '25'))
        offset = request.args.get('offset', '0')
        page = request.args.get('page', '1')
        try:
            limit_int, offset_int = int(limit), int(offset)
            if offset_int > 0:
                page = str((offset_int // limit_int) + 1)
        except (ValueError, ZeroDivisionError):
            page, limit = '1', '25'

        # PPL-07: cap forwarded page_size at 100.
        try:
            limit = str(max(1, min(int(limit), 100)))
        except ValueError:
            limit = '25'

        params = {'ordering': request.args.get('ordering', '-created'), 'page_size': limit, 'page': page}
        created_gte = request.args.get('created__gte')
        if created_gte:
            try:
                params['created__gte'] = datetime.fromisoformat(created_gte.replace('Z', '+00:00')).strftime('%Y-%m-%d')
            except Exception:
                params['created__gte'] = datetime.now().strftime('%Y-%m-%d')
        for key in ('query', 'document_type', 'tags__id__in'):
            val = request.args.get(key, '')
            if val:
                params[key] = val

        try:
            response = paperless_handler.get(f"{paperless_handler.base_url.rstrip('/')}/api/documents/", params=params, timeout=30)
            response.raise_for_status()
        except Exception as e:
            return _paperless_upstream_error('search', e)

        search_result = response.json()
        if not is_admin:
            filtered = [d for d in search_result.get('results', []) if d.get('id') in visible_ids]
            search_result.update({'results': filtered, 'count': len(filtered), 'next': None, 'previous': None})
            search_result.pop('all', None)
        return jsonify(search_result)
    except Exception as e:
        logger.error(f"Error searching Paperless documents: {e}")
        return jsonify({'success': False, 'message': 'An error occurred while searching Paperless documents.'}), 500


@file_bp.route('/paperless/tags', methods=['GET'])
@token_required
def paperless_tags():
    """Get tags from Paperless-ngx (filtered to tags on visible documents for non-admins, PPL-06)."""
    try:
        is_admin = request.user.get('is_admin', False)
        paperless_handler, visible_ids = _acquire_paperless_handler(
            with_visible_ids_for=None if is_admin else request.user['id']
        )
        if not paperless_handler:
            return jsonify({'success': False, 'message': 'Paperless-ngx integration not available'}), 400

        try:
            all_tags = []
            url = '/api/tags/?page_size=1000'
            while url:
                response = paperless_handler.get(url, timeout=30)
                response.raise_for_status()
                page = response.json()
                all_tags.extend(page.get('results', []))
                url = _paperless_next_path(page.get('next'))

            if not is_admin:
                if not visible_ids:
                    all_tags = []
                else:
                    used_tag_ids = set()
                    sorted_ids = sorted(visible_ids)
                    for idx in range(0, len(sorted_ids), 50):
                        batch = sorted_ids[idx:idx + 50]
                        url = f"/api/documents/?id__in={','.join(map(str, batch))}&page_size=50"
                        while url:
                            response = paperless_handler.get(url, timeout=30)
                            response.raise_for_status()
                            page = response.json()
                            for doc in page.get('results', []):
                                if doc.get('id') in visible_ids:
                                    used_tag_ids.update(doc.get('tags') or [])
                            url = _paperless_next_path(page.get('next'))
                    all_tags = [t for t in all_tags if t.get('id') in used_tag_ids]
        except Exception as e:
            return _paperless_upstream_error('tags', e)

        return jsonify({'results': all_tags, 'count': len(all_tags)})
    except Exception as e:
        logger.error(f"Error fetching Paperless tags: {e}")
        return jsonify({'success': False, 'message': 'An error occurred while fetching Paperless tags.'}), 500


@file_bp.route('/paperless/status', methods=['GET'])
@token_required
def paperless_status():
    """Return only the Paperless-ngx enabled flag for any authenticated user."""
    try:
        with _db_conn(autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT value FROM site_settings WHERE key = 'paperless_enabled'")
                row = cur.fetchone()
        enabled = bool(row and str(row[0]).lower() == 'true')
        return jsonify({'paperless_enabled': 'true' if enabled else 'false'}), 200
    except Exception as e:
        logger.error(f"Error reading Paperless status: {e}")
        return jsonify({'paperless_enabled': 'false'}), 200


@file_bp.route('/paperless/debug', methods=['GET'])
@admin_required
def paperless_debug():
    """Debug endpoint to inspect Paperless-ngx settings and test connectivity."""
    try:
        paperless_handler = None
        handler_error = None
        with _db_conn(autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT key, value FROM site_settings "
                    "WHERE key IN ('paperless_enabled', 'paperless_url', 'paperless_api_token')"
                )
                settings = dict(cur.fetchall())
            try:
                paperless_handler = get_paperless_handler(conn)
            except Exception as err:
                logger.error(f"Error initializing Paperless handler in debug: {err}")
                handler_error = "Failed to initialize Paperless handler"

        debug_info = {
            "paperless_enabled": settings.get('paperless_enabled', 'false'),
            "paperless_url": settings.get('paperless_url', ''),
            "paperless_api_token_set": bool(settings.get('paperless_api_token', '').strip()),
            "paperless_handler_available": paperless_handler is not None,
            "test_connection_result": None,
        }
        if handler_error:
            debug_info["paperless_handler_error"] = handler_error

        if paperless_handler:
            try:
                success, message = paperless_handler.test_connection()
                debug_info["test_connection_result"] = {"success": success, "message": message}
            except Exception as err:
                logger.error(f"Error testing Paperless connection in debug: {err}")
                debug_info["test_connection_result"] = {"success": False, "error": "Connection test failed"}
        return jsonify(debug_info), 200
    except Exception as e:
        logger.error(f"Error in Paperless debug: {e}")
        return jsonify({"error": "Debug failed"}), 500


@file_bp.route('/paperless/test-upload', methods=['POST'])
@admin_required
def test_file_upload():
    """Test multipart file upload handling without contacting Paperless-ngx."""
    try:
        if 'file' not in request.files:
            return jsonify({"error": "No file provided"}), 400
        uploaded_file = request.files['file']
        file_content = uploaded_file.read()
        return jsonify({
            "success": True,
            "message": "File upload test successful",
            "file_info": {
                "filename": uploaded_file.filename,
                "size": len(file_content),
                "content_type": uploaded_file.content_type,
            },
        }), 200
    except Exception as e:
        logger.error(f"Test upload error: {e}", exc_info=True)
        return jsonify({"error": "Test upload failed"}), 500


@file_bp.route('/paperless/debug-document/<int:document_id>', methods=['GET'])
@admin_required
def paperless_debug_document(document_id: int):
    """Inspect a Paperless-ngx document's API status and database references."""
    try:
        with _db_conn(autocommit=True) as conn:
            paperless_handler = get_paperless_handler(conn)
            if not paperless_handler:
                return jsonify({"error": "Paperless-ngx integration not available"}), 400
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT w.id, w.product_name, w.user_id,
                           CASE
                               WHEN w.paperless_invoice_id = %s THEN 'invoice'
                               WHEN w.paperless_manual_id = %s THEN 'manual'
                               WHEN w.paperless_photo_id = %s THEN 'photo'
                               WHEN w.paperless_other_id = %s THEN 'other'
                               ELSE 'unknown'
                           END AS document_type
                    FROM warranties w
                    WHERE w.paperless_invoice_id = %s OR w.paperless_manual_id = %s
                       OR w.paperless_photo_id = %s OR w.paperless_other_id = %s
                """, (document_id,) * 8)
                db_results = cur.fetchall()

        debug_info = paperless_handler.debug_document_status(document_id)
        debug_info['database_references'] = [
            {'warranty_id': r[0], 'product_name': r[1], 'user_id': r[2], 'document_type': r[3]}
            for r in db_results
        ]
        return jsonify(debug_info), 200
    except Exception as e:
        logger.error(f"Error in Paperless document debug: {e}")
        return jsonify({"error": "Debug failed"}), 500


@file_bp.route('/paperless/cleanup-invalid', methods=['POST'])
@token_required
def cleanup_invalid_paperless_documents():
    """Unlink Paperless-ngx document IDs confirmed deleted (HTTP 404), preserving refs on outages (PPL-04)."""
    try:
        user_id = request.user['id']
        is_admin = request.user.get('is_admin', False)
        fields = ('paperless_invoice_id', 'paperless_manual_id', 'paperless_photo_id', 'paperless_other_id')
        non_null_cond = " OR ".join(f"{f} IS NOT NULL" for f in fields)

        with _db_conn(autocommit=True) as conn:
            paperless_handler = get_paperless_handler(conn)
            if not paperless_handler:
                return jsonify({"error": "Paperless-ngx integration not available"}), 400
            with conn.cursor() as cur:
                if is_admin:
                    cur.execute(f"SELECT id, product_name, {', '.join(fields)} FROM warranties WHERE {non_null_cond}")
                else:
                    cur.execute(
                        f"SELECT id, product_name, {', '.join(fields)} FROM warranties "
                        f"WHERE user_id = %s AND ({non_null_cond})",
                        (user_id,),
                    )
                warranties = cur.fetchall()

        results = {'checked': 0, 'invalid_found': 0, 'cleaned_up': 0, 'skipped': 0, 'errors': []}
        to_clear_by_field = {}
        existence_cache = {}
        for row in warranties:
            warranty_id = row[0]
            for field_name, doc_id in zip(fields, row[2:]):
                if doc_id is None:
                    continue
                results['checked'] += 1
                try:
                    if doc_id not in existence_cache:
                        existence_cache[doc_id] = paperless_handler.document_existence(doc_id)
                    status = existence_cache[doc_id]
                    if status == 'unknown':
                        results['skipped'] += 1
                        results['errors'].append(
                            f"Could not check document {doc_id}: Paperless-ngx is unreachable; reference left in place."
                        )
                    elif status == 'gone':
                        results['invalid_found'] += 1
                        to_clear_by_field.setdefault(field_name, []).append((warranty_id, doc_id))
                except Exception as e:
                    logger.error(f"Error checking document {doc_id}: {e}")
                    results['errors'].append(f"Error checking document {doc_id}")

        if to_clear_by_field:
            with _db_conn() as conn:
                with conn.cursor() as cur:
                    for field_name, pairs in to_clear_by_field.items():
                        cur.execute(
                            f"UPDATE warranties w SET {field_name} = NULL "
                            "FROM UNNEST(%s::int[], %s::int[]) AS v(wid, did) "
                            f"WHERE w.id = v.wid AND w.{field_name} = v.did",
                            ([p[0] for p in pairs], [p[1] for p in pairs]),
                        )
                        results['cleaned_up'] += cur.rowcount
                conn.commit()

        message = (
            f"Cleanup complete. Checked {results['checked']} documents, "
            f"found {results['invalid_found']} invalid, cleaned up {results['cleaned_up']}."
        )
        if results['skipped']:
            message += (
                f" {results['skipped']} could not be checked because "
                "Paperless-ngx was unreachable; those references were left in place."
            )
        return jsonify({"success": True, "message": message, "details": results}), 200
    except Exception as e:
        logger.error(f"Error in Paperless cleanup: {e}")
        return jsonify({"error": "Cleanup failed"}), 500


@file_bp.route('/paperless-search-and-link', methods=['POST'])
@token_required
def paperless_search_and_link():
    """Search for a Paperless document by title and link it to a user's warranty."""
    try:
        data = request.get_json() or {}
        warranty_id = data.get("warranty_id")
        document_type = data.get("document_type")
        search_title = data.get("search_title")

        if not all([warranty_id, document_type, search_title]):
            return jsonify({"success": False, "message": "Missing required parameters"}), 400
        db_field = _PAPERLESS_DOC_TYPE_COLUMNS.get(document_type)
        if not db_field:
            return jsonify({"success": False, "message": "Invalid document type"}), 400

        paperless_handler, _ = _acquire_paperless_handler()
        if not paperless_handler:
            return jsonify({"success": False, "message": "Paperless-ngx not configured"}), 400

        success, document_id, _ = paperless_handler.find_document_by_title(search_title)
        if not success or not document_id:
            return jsonify({"success": False, "message": "Document not found"}), 404

        with _db_conn() as conn:
            with conn.cursor() as cursor:
                if not user_can_link_paperless_document(
                    cursor, request.user["id"], request.user.get("is_admin", False), document_id
                ):
                    return jsonify({"success": False, "message": "Document not found"}), 404
                cursor.execute(
                    f"UPDATE warranties SET {db_field} = %s WHERE id = %s AND user_id = %s",
                    (document_id, warranty_id, request.user["id"]),
                )
                if cursor.rowcount == 0:
                    conn.rollback()
                    return jsonify({"success": False, "message": "Warranty not found or access denied"}), 404
                record_paperless_document_owner(cursor, document_id, request.user["id"])
            conn.commit()
        return jsonify({"success": True, "message": "Document linked successfully", "document_id": document_id})
    except Exception as e:
        logger.error("Error in paperless_search_and_link: %s", e, exc_info=True)
        return jsonify({"success": False, "message": "Internal server error"}), 500


@file_bp.route('/paperless/url', methods=['GET'])
@token_required
def get_paperless_url():
    """Get the Paperless-ngx base URL for opening documents directly."""
    try:
        paperless_handler, _ = _acquire_paperless_handler()
        if not paperless_handler:
            return jsonify({'success': False, 'message': 'Paperless-ngx not configured'}), 400
        try:
            safe_url = validate_admin_http_url(
                paperless_handler.base_url, 'Paperless URL', allow_empty=False, check_metadata=False
            )
        except ValueError:
            logger.warning("Refusing to serve invalid Paperless URL scheme from site_settings")
            return jsonify({'success': False, 'message': 'Paperless-ngx URL is invalid'}), 400
        return jsonify({'success': True, 'url': safe_url})
    except Exception as e:
        logger.error(f"Error getting Paperless URL: {e}")
        return jsonify({'success': False, 'message': 'Failed to retrieve Paperless URL'}), 500