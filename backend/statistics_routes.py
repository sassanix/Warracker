from datetime import date, timedelta
from decimal import Decimal
import logging
import math

from flask import Blueprint, jsonify, request

from .auth_utils import token_required
from .db_handler import check_global_view_access, db_cursor


def _finite_float_or(value, fallback=None):
    """Convert numeric DB values to finite JSON-safe floats."""
    if value is None:
        return fallback
    try:
        num = float(value)
    except (TypeError, ValueError):
        return fallback
    return num if math.isfinite(num) else fallback

statistics_bp = Blueprint('statistics_bp', __name__)
logger = logging.getLogger(__name__)

# Maps user currency_symbol preference to ISO code stored on warranties (#192, #289).
CURRENCY_SYMBOL_TO_CODE = {
    '$': 'USD', '\u20ac': 'EUR', '\u00a3': 'GBP', '\u00a5': 'JPY',
    '\u20b9': 'INR', '\u20a9': 'KRW', 'CHF': 'CHF', 'C$': 'CAD',
    'A$': 'AUD', 'kr': 'SEK', 'z\u0142': 'PLN', 'K\u010d': 'CZK',
    'Ft': 'HUF', '\u20bd': 'RUB', 'R$': 'BRL', '\u20aa': 'ILS',
    '\u20ba': 'TRY', 'NZ$': 'NZD', '\u043b\u0432': 'BGN', 'lei': 'RON',
    'kn': 'HRK', 'S/': 'PEN', 'Bs': 'VES', 'R': 'ZAR',
    '\u20a6': 'NGN', 'KSh': 'KES', '\u20b5': 'GHS', 'DH': 'MAD',
    'DT': 'TND', 'AED': 'AED', 'SR': 'SAR', 'QR': 'QAR',
    'KD': 'KWD', 'BD': 'BHD', 'OR': 'OMR', 'JD': 'JOD',
    'LL': 'LBP', '\ufdfc': 'IRR', '\u20a8': 'PKR', '\u09f3': 'BDT',
    'Nu': 'BTN', '\u0e3f': 'THB', '\u20ab': 'VND', '\u20ad': 'LAK',
    '\u17db': 'KHR', 'RM': 'MYR', 'S$': 'SGD', 'Rp': 'IDR',
    '\u20b1': 'PHP', 'NT$': 'TWD', 'HK$': 'HKD', 'MOP': 'MOP',
    '\u20ae': 'MNT', '\u20b8': 'KZT', 'so\u02bbm': 'UZS', 'SM': 'TJS',
    '\u0441': 'KGS', 'T': 'TMT', '\u060b': 'AFN', '\u058f': 'AMD',
    '\u20bc': 'AZN', '\u20be': 'GEL', '\u20b4': 'UAH', 'Br': 'BYN',
    '\u0434\u0438\u043d': 'RSD', '\u0434\u0435\u043d': 'MKD', 'KM': 'BAM', 'FJ$': 'FJD',
    'SI$': 'SBD', 'T$': 'TOP', 'VT': 'VUV', 'WS$': 'WST',
    '\u20a3': 'XPF',
}


def get_user_currency_code(cur, user_id):
    """Return the ISO currency code for the user's default currency_symbol."""
    try:
        cur.execute("SELECT currency_symbol FROM user_preferences WHERE user_id = %s", (user_id,))
        row = cur.fetchone()
        symbol = row[0] if row and row[0] else '$'
    except Exception:
        symbol = '$'
    return CURRENCY_SYMBOL_TO_CODE.get(symbol, 'USD')


def _fetch_user_stats_prefs(cur, user_id):
    """Fetch expiring_soon_days and resolved currency code in one query."""
    expiring_soon_days, symbol = 30, '$'
    try:
        cur.execute(
            "SELECT expiring_soon_days, currency_symbol FROM user_preferences WHERE user_id = %s",
            (user_id,),
        )
        row = cur.fetchone()
        if row:
            if row[0] is not None:
                expiring_soon_days = row[0]
            if row[1]:
                symbol = row[1]
    except Exception as pref_err:
        logger.error(f"Error fetching preferences for user {user_id}: {pref_err}. Using defaults.")
    return expiring_soon_days, CURRENCY_SYMBOL_TO_CODE.get(symbol, 'USD')


def _derive_timeline_and_recent(all_warranties_list, today, expiring_soon_days, *, include_user_fields=False):
    """Compute 90-day timeline and top-10 recent expiring warranties in a single O(N) pass."""
    today_iso = today.isoformat()
    ninety_iso = (today + timedelta(days=90)).isoformat()
    recent_start_iso = (today - timedelta(days=expiring_soon_days)).isoformat()
    recent_end_iso = (today + timedelta(days=expiring_soon_days)).isoformat()

    timeline_counts = {}
    recent_candidates = []
    for w in all_warranties_list:
        if w.get('is_lifetime') or w.get('is_archived') or w.get('is_voided'):
            continue
        exp = w.get('expiration_date')
        if not exp:
            continue
        if today_iso <= exp <= ninety_iso:
            ym = (int(exp[0:4]), int(exp[5:7]))
            timeline_counts[ym] = timeline_counts.get(ym, 0) + 1
        if recent_start_iso <= exp <= recent_end_iso:
            recent_candidates.append(w)

    timeline = [{"year": y, "month": m, "count": cnt} for (y, m), cnt in sorted(timeline_counts.items())]
    recent_candidates.sort(key=lambda w: w['expiration_date'])
    recent_fields = (
        'id', 'product_name', 'purchase_date',
        'warranty_duration_years', 'warranty_duration_months', 'warranty_duration_days',
        'expiration_date', 'invoice_path', 'manual_path', 'other_document_path',
        'product_url', 'purchase_price', 'is_lifetime',
    )
    if include_user_fields:
        recent_fields += ('user_id', 'username', 'email', 'first_name', 'last_name', 'user_display_name')

    recent_warranties = [{k: w[k] for k in recent_fields if k in w} for w in recent_candidates[:10]]
    return timeline, recent_warranties


def _batch_hydrate_stats_warranties(
    cur,
    rows,
    columns,
    *,
    viewer_user_id=None,
    viewer_is_admin=False,
    include_user_display_name=False,
    redact_non_owner_private=False,
):
    """Hydrate statistics all_warranties rows with O(1) batched child queries."""
    if not rows:
        return []

    warranties_list = []
    warranty_ids = []
    for row in rows:
        warranty = dict(zip(columns, row))
        for key in ('purchase_date', 'expiration_date'):
            val = warranty.get(key)
            if isinstance(val, date):
                warranty[key] = val.isoformat()
        pp = warranty.get('purchase_price')
        if isinstance(pp, (Decimal, float)):
            num = float(pp)
            warranty['purchase_price'] = num if (num == num and abs(num) != float('inf')) else None
        warranties_list.append(warranty)
        warranty_ids.append(warranty['id'])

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

    cur.execute(
        'SELECT warranty_id, COUNT(*) FROM warranty_expiry_history WHERE warranty_id = ANY(%s) GROUP BY warranty_id',
        (warranty_ids,),
    )
    expiry_counts_by_wid = dict(cur.fetchall())

    should_redact = redact_non_owner_private and not viewer_is_admin
    for warranty in warranties_list:
        wid = warranty['id']
        warranty['serial_numbers'] = serials_by_wid.get(wid, [])
        warranty['tags'] = tags_by_wid.get(wid, [])
        warranty['expiry_change_count'] = expiry_counts_by_wid.get(wid, 0)

        if include_user_display_name:
            first_name = (warranty.get('first_name') or '').strip()
            last_name = (warranty.get('last_name') or '').strip()
            username = (warranty.get('username') or '').strip()
            if first_name and last_name:
                warranty['user_display_name'] = f"{first_name} {last_name}"
            else:
                warranty['user_display_name'] = first_name or username or 'Unknown User'

        if should_redact and warranty.get('user_id') != viewer_user_id:
            warranty.pop('email', None)
            warranty['other_document_path'] = None

    return warranties_list


@statistics_bp.route('/statistics', methods=['GET'])
@token_required
def get_statistics():
    return _build_statistics_response(is_global=False)


@statistics_bp.route('/statistics/global', methods=['GET'])
@token_required
def get_global_statistics():
    """Get global warranty statistics for all users (with global view permission check)."""
    denied = check_global_view_access(request.user.get('is_admin', False))
    if denied:
        return jsonify({"error": denied[0]}), denied[1]
    return _build_statistics_response(is_global=True)


def _build_statistics_response(*, is_global):
    user_id = request.user['id']
    user_is_admin = request.user.get('is_admin', False)
    try:
        today = date.today()
        with db_cursor(autocommit=True) as (cur, _):
            expiring_soon_days, user_currency = _fetch_user_stats_prefs(cur, user_id)
            expiring_soon_date = today + timedelta(days=expiring_soon_days)

            where_clause = "" if is_global else "WHERE w.user_id = %s"
            agg_params = (user_currency, today, today, today, expiring_soon_date) + (() if is_global else (user_id,))
            cur.execute(f"""
                SELECT
                    COUNT(*) FILTER (WHERE w.archived_at IS NULL) AS total_count,
                    COUNT(*) FILTER (WHERE w.archived_at IS NOT NULL) AS archived_count,
                    COUNT(*) FILTER (WHERE w.archived_at IS NULL AND w.voided_at IS NOT NULL) AS voided_count,
                    COALESCE(SUM(w.purchase_price) FILTER (
                        WHERE w.archived_at IS NULL AND w.voided_at IS NULL
                          AND (w.currency = %s OR w.currency IS NULL)
                    ), 0) AS total_value,
                    COUNT(*) FILTER (
                        WHERE (w.is_lifetime = TRUE OR w.expiration_date >= %s)
                          AND w.archived_at IS NULL AND w.voided_at IS NULL
                    ) AS active_count,
                    COUNT(*) FILTER (
                        WHERE w.is_lifetime = FALSE AND w.expiration_date < %s
                          AND w.archived_at IS NULL AND w.voided_at IS NULL
                    ) AS expired_count,
                    COUNT(*) FILTER (
                        WHERE w.is_lifetime = FALSE
                          AND w.expiration_date >= %s AND w.expiration_date <= %s
                          AND w.archived_at IS NULL AND w.voided_at IS NULL
                    ) AS expiring_soon_count
                FROM warranties w
                {where_clause}
            """, agg_params)
            total, archived, voided, total_value, active, expired, expiring_soon = cur.fetchone()

            user_cols = ", u.username, u.email, u.first_name, u.last_name" if is_global else ""
            join_clause = "JOIN users u ON w.user_id = u.id" if is_global else ""
            cur.execute(f"""
                SELECT
                    w.id, w.user_id, w.product_name, w.purchase_date,
                    w.warranty_duration_years, w.warranty_duration_months, w.warranty_duration_days,
                    w.expiration_date, w.invoice_path, w.manual_path, w.other_document_path,
                    w.product_url, w.purchase_price, w.is_lifetime,
                    w.model_number, w.notes, w.currency, w.vendor, w.warranty_type,
                    (w.archived_at IS NOT NULL) AS is_archived,
                    (w.voided_at IS NOT NULL) AS is_voided
                    {user_cols}
                FROM warranties w
                {join_clause}
                {where_clause}
                ORDER BY w.expiration_date DESC
            """, () if is_global else (user_id,))

            all_columns = [desc[0] for desc in cur.description]
            all_warranties_list = _batch_hydrate_stats_warranties(
                cur,
                cur.fetchall(),
                all_columns,
                viewer_user_id=user_id if is_global else None,
                viewer_is_admin=user_is_admin if is_global else False,
                include_user_display_name=is_global,
                redact_non_owner_private=is_global,
            )
            timeline, recent_warranties = _derive_timeline_and_recent(
                all_warranties_list, today, expiring_soon_days, include_user_fields=is_global
            )

        return jsonify({
            'total': total,
            'active': active,
            'expired': expired,
            'expiring_soon': expiring_soon,
            'archived': archived,
            'voided': voided,
            'total_value': _finite_float_or(total_value, 0.0) if isinstance(total_value, (Decimal, float)) else total_value,
            'timeline': timeline,
            'recent_warranties': recent_warranties,
            'all_warranties': all_warranties_list,
        })
    except Exception as e:
        logger.error(f"Error getting {'global ' if is_global else ''}warranty statistics: {e}")
        return jsonify({"error": "Failed to load statistics."}), 500


@statistics_bp.route('/settings/global-view-status', methods=['GET'])
@token_required
def check_global_view_status():
    """Check if global view is enabled for the current user."""
    try:
        allowed = check_global_view_access(request.user.get('is_admin', False)) is None
        return jsonify({"enabled": allowed}), 200
    except Exception as e:
        logger.error(f"Error checking global view status: {e}")
        return jsonify({"enabled": False}), 500