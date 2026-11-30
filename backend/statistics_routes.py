from flask import Blueprint, request, jsonify, current_app
from datetime import date, timedelta
from decimal import Decimal
import logging

# Use try-except pattern for imports to handle both Docker and development environments
try:
    from . import db_handler
    from .auth_utils import token_required
    from .db_handler import get_db_connection, release_db_connection
except ImportError:
    import db_handler
    from auth_utils import token_required
    from db_handler import get_db_connection, release_db_connection

# Create the statistics blueprint
statistics_bp = Blueprint('statistics_bp', __name__)

# Set up logging
logger = logging.getLogger(__name__)

# Maps the user's currency_symbol preference to the ISO code stored on
# warranties. Mirrors getCurrencyCode() in frontend/js/lib/currency.js.
# Issue #192: the Total Value card sums only the default currency.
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
    '\u20a3': 'XPF'
}

def get_user_currency_code(cur, user_id):
    """Return the ISO currency code for the user's default currency_symbol."""
    try:
        cur.execute("SELECT currency_symbol FROM user_preferences WHERE user_id = %s", (user_id,))
        row = cur.fetchone()
        symbol = (row[0] if row and row[0] else '$')
    except Exception:
        symbol = '$'
    return CURRENCY_SYMBOL_TO_CODE.get(symbol, 'USD')

# Helper function
def convert_decimals(obj):
    """Recursively convert Decimal objects to float in dicts/lists for JSON serialization."""
    if isinstance(obj, dict):
        return {k: convert_decimals(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [convert_decimals(i) for i in obj]
    elif isinstance(obj, Decimal):
        return float(obj)
    else:
        return obj

# ============================
# Statistics Routes
# ============================

def _fetch_user_stats_prefs(cur, user_id):
    """Fetch expiring_soon_days and resolved currency code in one query."""
    expiring_soon_days = 30
    symbol = '$'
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
        if warranty.get('purchase_date') and isinstance(warranty['purchase_date'], date):
            warranty['purchase_date'] = warranty['purchase_date'].isoformat()
        if warranty.get('expiration_date') and isinstance(warranty['expiration_date'], date):
            warranty['expiration_date'] = warranty['expiration_date'].isoformat()
        if warranty.get('purchase_price') and isinstance(warranty['purchase_price'], Decimal):
            warranty['purchase_price'] = float(warranty['purchase_price'])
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
    expiry_counts_by_wid = {wid: count for wid, count in cur.fetchall()}

    for warranty in warranties_list:
        wid = warranty['id']
        warranty['serial_numbers'] = serials_by_wid.get(wid, [])
        warranty['tags'] = tags_by_wid.get(wid, [])
        warranty['expiry_change_count'] = expiry_counts_by_wid.get(wid, 0)

        if include_user_display_name:
            first_name = warranty.get('first_name', '').strip() if warranty.get('first_name') else ''
            last_name = warranty.get('last_name', '').strip() if warranty.get('last_name') else ''
            username = warranty.get('username', '').strip() if warranty.get('username') else ''

            if first_name and last_name:
                display_name = f"{first_name} {last_name}"
            elif first_name:
                display_name = first_name
            elif username:
                display_name = username
            else:
                display_name = 'Unknown User'

            warranty['user_display_name'] = display_name

        if redact_non_owner_private and not viewer_is_admin and warranty.get('user_id') != viewer_user_id:
            warranty.pop('email', None)
            warranty['other_document_path'] = None

    return warranties_list


@statistics_bp.route('/statistics', methods=['GET'])
@token_required
def get_statistics():
    user_id = request.user['id']
    conn = None

    try:
        conn = get_db_connection()
        today = date.today()

        with conn.cursor() as cur:
            expiring_soon_days, user_currency = _fetch_user_stats_prefs(cur, user_id)
            expiring_soon_date = today + timedelta(days=expiring_soon_days)
            ninety_days_later = today + timedelta(days=90)

            # Single-pass summary aggregate across all counters and Total Value
            # (issue #192: default currency + NULL legacy currency; issue #250: voided excluded from active/value)
            cur.execute("""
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
                WHERE w.user_id = %s
            """, (user_currency, today, today, today, expiring_soon_date, user_id))
            (
                total_count,
                archived_count,
                voided_count,
                total_value,
                active_count,
                expired_count,
                expiring_soon_count,
            ) = cur.fetchone()

            # Get expiration timeline (next 90 days, excluding lifetime)
            cur.execute("""
                SELECT
                    EXTRACT(YEAR FROM expiration_date) as year,
                    EXTRACT(MONTH FROM expiration_date) as month,
                    COUNT(*) as count
                FROM warranties w
                WHERE w.user_id = %s
                  AND w.is_lifetime = FALSE AND w.expiration_date >= %s AND w.expiration_date <= %s
                  AND w.archived_at IS NULL AND w.voided_at IS NULL
                GROUP BY EXTRACT(YEAR FROM expiration_date), EXTRACT(MONTH FROM expiration_date)
                ORDER BY year, month
            """, (user_id, today, ninety_days_later))

            timeline = [
                {"year": int(row[0]), "month": int(row[1]), "count": row[2]}
                for row in cur.fetchall()
            ]

            # Get recent expiring warranties (+/- expiring_soon_days around today, excluding lifetime)
            days_ago_for_recent = today - timedelta(days=expiring_soon_days)
            cur.execute("""
                SELECT
                    id, product_name, purchase_date,
                    warranty_duration_years, warranty_duration_months, warranty_duration_days,
                    expiration_date, invoice_path, manual_path, other_document_path, product_url, purchase_price, is_lifetime
                FROM warranties w
                WHERE w.user_id = %s
                  AND w.is_lifetime = FALSE AND w.expiration_date >= %s AND w.expiration_date <= %s
                  AND w.archived_at IS NULL AND w.voided_at IS NULL
                ORDER BY expiration_date
                LIMIT 10
            """, (user_id, days_ago_for_recent, expiring_soon_date))

            columns = [desc[0] for desc in cur.description]
            recent_warranties = []
            for row in cur.fetchall():
                warranty = dict(zip(columns, row))
                if warranty['purchase_date']:
                    warranty['purchase_date'] = warranty['purchase_date'].isoformat()
                if warranty['expiration_date']:
                    warranty['expiration_date'] = warranty['expiration_date'].isoformat()
                if warranty.get('purchase_price') and isinstance(warranty['purchase_price'], Decimal):
                    warranty['purchase_price'] = float(warranty['purchase_price'])
                recent_warranties.append(warranty)

            cur.execute("""
                SELECT
                    id, user_id, product_name, purchase_date,
                    warranty_duration_years, warranty_duration_months, warranty_duration_days,
                    expiration_date, invoice_path, manual_path, other_document_path, product_url, purchase_price, is_lifetime,
                    model_number, notes, currency, vendor, warranty_type,
                    (archived_at IS NOT NULL) AS is_archived,
                    (voided_at IS NOT NULL) AS is_voided
                FROM warranties w
                WHERE w.user_id = %s
                ORDER BY expiration_date DESC
            """, (user_id,))

            all_columns = [desc[0] for desc in cur.description]
            all_warranties_list = _batch_hydrate_stats_warranties(
                cur, cur.fetchall(), all_columns
            )

            statistics = {
                'total': total_count,
                'active': active_count,
                'expired': expired_count,
                'expiring_soon': expiring_soon_count,
                'archived': archived_count,
                'voided': voided_count,
                'total_value': total_value,
                'timeline': timeline,
                'recent_warranties': recent_warranties,
                'all_warranties': all_warranties_list
            }

            return jsonify(convert_decimals(statistics))

    except Exception as e:
        logger.error(f"Error getting warranty statistics: {e}")
        return jsonify({"error": "Failed to load statistics."}), 500

    finally:
        if conn:
            release_db_connection(conn)

@statistics_bp.route('/statistics/global', methods=['GET'])
@token_required
def get_global_statistics():
    """Get global warranty statistics for all users (with proper permissions check)"""
    conn = None
    try:
        user_id = request.user['id']
        user_is_admin = request.user.get('is_admin', False)

        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("SELECT key, value FROM site_settings WHERE key IN ('global_view_enabled', 'global_view_admin_only')")
            settings = {row[0]: row[1] for row in cur.fetchall()}

            global_view_enabled = settings.get('global_view_enabled', 'true').lower() == 'true'
            if not global_view_enabled:
                return jsonify({"error": "Global view is disabled by administrator"}), 403

            admin_only = settings.get('global_view_admin_only', 'false').lower() == 'true'
            if admin_only and not user_is_admin:
                return jsonify({"error": "Global view is restricted to administrators only"}), 403

            expiring_soon_days, user_currency = _fetch_user_stats_prefs(cur, user_id)
            today = date.today()
            expiring_soon_date = today + timedelta(days=expiring_soon_days)
            ninety_days_later = today + timedelta(days=90)

            cur.execute("""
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
            """, (user_currency, today, today, today, expiring_soon_date))
            (
                total_count,
                archived_count,
                voided_count,
                total_value,
                active_count,
                expired_count,
                expiring_soon_count,
            ) = cur.fetchone()

            cur.execute("""
                SELECT
                    EXTRACT(YEAR FROM expiration_date) as year,
                    EXTRACT(MONTH FROM expiration_date) as month,
                    COUNT(*) as count
                FROM warranties w
                WHERE w.is_lifetime = FALSE AND w.expiration_date >= %s AND w.expiration_date <= %s
                  AND w.archived_at IS NULL AND w.voided_at IS NULL
                GROUP BY EXTRACT(YEAR FROM expiration_date), EXTRACT(MONTH FROM expiration_date)
                ORDER BY year, month
            """, (today, ninety_days_later))

            timeline = [
                {"year": int(row[0]), "month": int(row[1]), "count": row[2]}
                for row in cur.fetchall()
            ]

            days_ago_for_recent = today - timedelta(days=expiring_soon_days)
            cur.execute("""
                SELECT
                    w.id, w.user_id, w.product_name, w.purchase_date,
                    w.warranty_duration_years, w.warranty_duration_months, w.warranty_duration_days,
                    w.expiration_date, w.invoice_path, w.manual_path, w.other_document_path,
                    w.product_url, w.purchase_price, w.is_lifetime,
                    u.username, u.email, u.first_name, u.last_name
                FROM warranties w
                JOIN users u ON w.user_id = u.id
                WHERE w.is_lifetime = FALSE AND w.expiration_date >= %s AND w.expiration_date <= %s
                  AND w.archived_at IS NULL AND w.voided_at IS NULL
                ORDER BY w.expiration_date
                LIMIT 10
            """, (days_ago_for_recent, expiring_soon_date))

            columns = [desc[0] for desc in cur.description]
            recent_warranties = []
            for row in cur.fetchall():
                warranty = dict(zip(columns, row))
                if warranty['purchase_date']:
                    warranty['purchase_date'] = warranty['purchase_date'].isoformat()
                if warranty['expiration_date']:
                    warranty['expiration_date'] = warranty['expiration_date'].isoformat()
                if warranty.get('purchase_price') and isinstance(warranty['purchase_price'], Decimal):
                    warranty['purchase_price'] = float(warranty['purchase_price'])

                first_name = warranty.get('first_name', '').strip() if warranty.get('first_name') else ''
                last_name = warranty.get('last_name', '').strip() if warranty.get('last_name') else ''
                username = warranty.get('username', '').strip() if warranty.get('username') else ''

                if first_name and last_name:
                    display_name = f"{first_name} {last_name}"
                elif first_name:
                    display_name = first_name
                elif username:
                    display_name = username
                else:
                    display_name = 'Unknown User'

                warranty['user_display_name'] = display_name

                if not user_is_admin and warranty.get('user_id') != user_id:
                    warranty.pop('email', None)
                    warranty['other_document_path'] = None

                recent_warranties.append(warranty)

            cur.execute("""
                SELECT
                    w.id, w.user_id, w.product_name, w.purchase_date,
                    w.warranty_duration_years, w.warranty_duration_months, w.warranty_duration_days,
                    w.expiration_date, w.invoice_path, w.manual_path, w.other_document_path,
                    w.product_url, w.purchase_price, w.is_lifetime,
                    u.username, u.email, u.first_name, u.last_name,
                    w.model_number, w.notes, w.currency, w.vendor, w.warranty_type,
                    (w.archived_at IS NOT NULL) AS is_archived,
                    (w.voided_at IS NOT NULL) AS is_voided
                FROM warranties w
                JOIN users u ON w.user_id = u.id
                ORDER BY w.expiration_date DESC
            """)

            all_columns = [desc[0] for desc in cur.description]
            all_warranties_list = _batch_hydrate_stats_warranties(
                cur,
                cur.fetchall(),
                all_columns,
                viewer_user_id=user_id,
                viewer_is_admin=user_is_admin,
                include_user_display_name=True,
                redact_non_owner_private=True,
            )

            statistics = {
                'total': total_count,
                'active': active_count,
                'expired': expired_count,
                'expiring_soon': expiring_soon_count,
                'archived': archived_count,
                'voided': voided_count,
                'total_value': total_value,
                'timeline': timeline,
                'recent_warranties': recent_warranties,
                'all_warranties': all_warranties_list
            }

            return jsonify(convert_decimals(statistics))

    except Exception as e:
        logger.error(f"Error getting global warranty statistics: {e}")
        return jsonify({"error": "Failed to load statistics."}), 500

    finally:
        if conn:
            release_db_connection(conn)


@statistics_bp.route('/settings/global-view-status', methods=['GET'])
@token_required
def check_global_view_status():
    """Check if global view is enabled for the current user"""
    conn = None
    try:
        user_is_admin = request.user.get('is_admin', False)
        
        conn = get_db_connection()
        with conn.cursor() as cur:
            # Check if settings table exists
            cur.execute("""
                SELECT EXISTS (
                    SELECT FROM information_schema.tables 
                    WHERE table_name = 'site_settings'
                )
            """)
            table_exists = cur.fetchone()[0]
            
            if not table_exists:
                # If table doesn't exist, global view is enabled by default
                return jsonify({"enabled": True}), 200
            
            # Get both global view settings
            cur.execute("SELECT key, value FROM site_settings WHERE key IN ('global_view_enabled', 'global_view_admin_only')")
            settings = {row[0]: row[1] for row in cur.fetchall()}
            
            # Check if global view is enabled at all
            global_view_enabled = settings.get('global_view_enabled', 'true').lower() == 'true'
            if not global_view_enabled:
                return jsonify({"enabled": False}), 200
            
            # Check if global view is restricted to admins only
            admin_only = settings.get('global_view_admin_only', 'false').lower() == 'true'
            if admin_only and not user_is_admin:
                return jsonify({"enabled": False}), 200
            
            # Global view is enabled for this user
            return jsonify({"enabled": True}), 200
            
    except Exception as e:
        logger.error(f"Error checking global view status: {e}")
        # Default to enabled on error for admins, disabled for non-admins
        user_is_admin = request.user.get('is_admin', False)
        return jsonify({"enabled": user_is_admin}), 500
    finally:
        if conn:
            release_db_connection(conn) 