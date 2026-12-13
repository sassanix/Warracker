# backend/paperless_access.py
"""Authorization helpers for Paperless-ngx documents (shared API token scoped via paperless_document_ownership)."""
import logging

from .db_handler import check_global_view_access

logger = logging.getLogger(__name__)

_WARRANTY_ID_CONDITION = (
    "(paperless_invoice_id = %s OR paperless_manual_id = %s "
    "OR paperless_photo_id = %s OR paperless_other_id = %s)"
)
_SHARED_ID_CONDITION = (
    "(paperless_invoice_id = %s OR paperless_manual_id = %s "
    "OR paperless_photo_id = %s)"
)


def get_paperless_document_owner(cur, document_id):
    """Return the owning user id for a Paperless document, or None."""
    cur.execute(
        "SELECT user_id FROM paperless_document_ownership WHERE paperless_document_id = %s",
        (document_id,),
    )
    row = cur.fetchone()
    return row[0] if row else None


def record_paperless_document_owner(cur, document_id, user_id):
    """Record ownership of a Paperless document (first recorder wins)."""
    if document_id is None or user_id is None:
        return
    cur.execute(
        "INSERT INTO paperless_document_ownership (paperless_document_id, user_id) "
        "VALUES (%s, %s) ON CONFLICT (paperless_document_id) DO NOTHING",
        (document_id, user_id),
    )


def claim_upload_ownership(cur, document_id, user_id, upload_started_at):
    """Record the uploader as owner, reclaiming mid-upload speculative claims (PPL-03)."""
    if document_id is None or user_id is None:
        return
    cur.execute(
        "INSERT INTO paperless_document_ownership (paperless_document_id, user_id) "
        "VALUES (%s, %s) ON CONFLICT (paperless_document_id) DO NOTHING RETURNING paperless_document_id",
        (document_id, user_id),
    )
    if cur.fetchone():
        return
    cur.execute(
        "UPDATE paperless_document_ownership SET user_id = %s "
        "WHERE paperless_document_id = %s AND created_at >= %s",
        (user_id, document_id, upload_started_at),
    )


def _referenced_by(cur, document_id, user_id, own):
    """True when a warranty or claim-document reference exists for user_id (own=True) or another user."""
    op = "=" if own else "<>"
    cur.execute(
        f"SELECT 1 FROM warranties WHERE user_id {op} %s AND {_WARRANTY_ID_CONDITION} LIMIT 1",
        (user_id, document_id, document_id, document_id, document_id),
    )
    if cur.fetchone():
        return True
    cur.execute(
        "SELECT 1 FROM claim_documents d "
        "JOIN warranty_claims c ON d.claim_id = c.id "
        "JOIN warranties w ON c.warranty_id = w.id "
        f"WHERE d.paperless_document_id = %s AND w.user_id {op} %s LIMIT 1",
        (document_id, user_id),
    )
    return cur.fetchone() is not None


def is_paperless_strict_ownership_enabled(cur):
    """True unless an admin explicitly disabled strict ownership.

    Missing, malformed, or unreadable settings fail closed so a bare
    Paperless document ID cannot mint ownership for an unclaimed document
    (GHSA-mpp9-pffj-6qp4). An explicit ``false`` remains available as an
    admin opt-out for trusted shared Paperless instances.
    """
    conn = getattr(cur, 'connection', None)
    use_savepoint = conn is not None and not getattr(conn, 'autocommit', True)
    try:
        if use_savepoint:
            cur.execute("SAVEPOINT check_paperless_strict_ownership")
        cur.execute("SELECT value FROM site_settings WHERE key = 'paperless_strict_ownership'")
        row = cur.fetchone()
        if use_savepoint:
            cur.execute("RELEASE SAVEPOINT check_paperless_strict_ownership")
        return not (row and row[0] is not None and str(row[0]).strip().lower() == 'false')
    except Exception as exc:
        logger.error("Error reading paperless_strict_ownership; failing closed: %s", exc)
        if use_savepoint:
            try:
                cur.execute("ROLLBACK TO SAVEPOINT check_paperless_strict_ownership")
                cur.execute("RELEASE SAVEPOINT check_paperless_strict_ownership")
            except Exception:
                pass
        return True


def user_can_link_paperless_document(cur, user_id, is_admin, document_id):
    """True when the user may link this Paperless document to their own warranty or claim."""
    if document_id is None or is_admin:
        return True
    owner = get_paperless_document_owner(cur, document_id)
    if owner is not None:
        return owner == user_id
    if _referenced_by(cur, document_id, user_id, own=True):
        return True
    if _referenced_by(cur, document_id, user_id, own=False):
        return False
    return not is_paperless_strict_ownership_enabled(cur)


def check_paperless_document_access(cur, user_id, is_admin, document_id):
    """Access verdict for serving a Paperless document: 'ok', 'forbidden', or 'not_found'."""
    if is_admin:
        return "ok"
    owner = get_paperless_document_owner(cur, document_id)
    if owner == user_id or _referenced_by(cur, document_id, user_id, own=True):
        return "ok"

    cur.execute(f"SELECT 1 FROM warranties WHERE {_SHARED_ID_CONDITION} LIMIT 1", (document_id,) * 3)
    if cur.fetchone() and check_global_view_access(False, cur=cur) is None:
        return "ok"

    known = owner is not None or _referenced_by(cur, document_id, user_id, own=False)
    return "forbidden" if known else "not_found"


def visible_paperless_document_ids(cur, user_id, is_admin):
    """Set of Paperless document IDs visible to a non-admin user, or None for admins."""
    if is_admin:
        return None
    cur.execute(
        "SELECT paperless_document_id FROM paperless_document_ownership WHERE user_id = %s",
        (user_id,),
    )
    ids = {row[0] for row in cur.fetchall()}
    cur.execute(
        "SELECT paperless_invoice_id, paperless_manual_id, paperless_photo_id, paperless_other_id "
        "FROM warranties WHERE user_id = %s",
        (user_id,),
    )
    for row in cur.fetchall():
        ids.update(val for val in row if val is not None)
    cur.execute(
        "SELECT d.paperless_document_id FROM claim_documents d "
        "JOIN warranty_claims c ON d.claim_id = c.id "
        "JOIN warranties w ON c.warranty_id = w.id "
        "WHERE w.user_id = %s AND d.paperless_document_id IS NOT NULL",
        (user_id,),
    )
    ids.update(row[0] for row in cur.fetchall())
    return ids
