"""
Warranty Expiration Notification System
Updated: 2025-01-24 - Fixed scheduler initialization in application factory

This module handles all notification-related functionality for the Warracker application,
including email notifications, scheduling, and Apprise integration.
"""

import os
import html
import threading
import time
import atexit
import smtplib
import logging
from datetime import datetime, date, UTC, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from threading import Lock
from decimal import Decimal

from zoneinfo import ZoneInfo
from flask import current_app
from psycopg2.extras import execute_values

try:
    from apscheduler.schedulers.background import BackgroundScheduler
    BACKGROUND_SCHEDULER_AVAILABLE = True
except ImportError:
    BACKGROUND_SCHEDULER_AVAILABLE = False
    BackgroundScheduler = None

try:
    from apscheduler.schedulers.base import STATE_STOPPED
except ImportError:
    STATE_STOPPED = 0

try:
    from apscheduler.schedulers.gevent import GeventScheduler
    GEVENT_SCHEDULER_AVAILABLE = True
except ImportError:
    GEVENT_SCHEDULER_AVAILABLE = False
    GeventScheduler = None

# Import database functions
try:
    from .db_handler import get_site_setting
    DB_HANDLER_IMPORTED = True
except ImportError:
    try:
        from db_handler import get_site_setting
        DB_HANDLER_IMPORTED = True
    except ImportError:
        DB_HANDLER_IMPORTED = False
        def get_site_setting(key, default=None):
            return default

# Configure logging
logger = logging.getLogger(__name__)

# Global variables for notification management
notification_lock = threading.Lock()
last_notification_sent = {}
scheduler = None
scheduler_initialized = False
scheduler_retry_attempted = False

# Apprise integration (will be set by app.py if available)
APPRISE_AVAILABLE = False
apprise_handler = None

def set_apprise_handler(handler):
    """Set the Apprise handler if available"""
    global APPRISE_AVAILABLE, apprise_handler
    APPRISE_AVAILABLE = handler is not None
    apprise_handler = handler

def get_expiring_warranties(get_db_connection, release_db_connection):
    """Get warranties that are expiring soon for notification purposes"""
    conn = None
    try:
        # Add retry logic for database connections in scheduled context
        max_retries = 3
        retry_delay = 2
        
        for attempt in range(max_retries):
            try:
                conn = get_db_connection()
                conn.autocommit = True
                break  # Connection is good, exit retry loop
            except Exception as conn_error:
                logger.warning(f"Database connection attempt {attempt + 1} failed in get_expiring_warranties: {conn_error}")
                if conn:
                    try:
                        release_db_connection(conn)
                    except:
                        pass
                conn = None
                
                if attempt < max_retries - 1:
                    logger.info(f"Retrying database connection in {retry_delay} seconds...")
                    time.sleep(retry_delay)
                else:
                    logger.error("All database connection attempts failed in get_expiring_warranties")
                    return []
        
        today = date.today()
        max_window_date = today + timedelta(days=365)

        with conn.cursor() as cur:
            cur.execute("""
                SELECT
                    u.id, -- Select user_id
                    u.email,
                    u.first_name,
                    w.id AS warranty_id,
                    w.product_name,
                    w.expiration_date,
                    COALESCE(up.expiring_soon_days, 30) AS expiring_soon_days
                FROM
                    warranties w
                JOIN
                    users u ON w.user_id = u.id
                LEFT JOIN
                    user_preferences up ON u.id = up.user_id
                WHERE
                    w.is_lifetime = FALSE
                    AND w.expiration_date >= %s
                    AND w.expiration_date <= %s
                    AND w.expiration_date <= (%s::date + (COALESCE(up.expiring_soon_days, 30) || ' days')::interval)::date
                    AND w.archived_at IS NULL
                    AND w.voided_at IS NULL
                    AND u.is_active = TRUE;
            """, (today, max_window_date, today))

            expiring_warranties = []
            for row in cur.fetchall():
                user_id, email, first_name, warranty_id, product_name, expiration_date, expiring_soon_days = row
                expiration_date_str = expiration_date.strftime('%Y-%m-%d')
                expiring_warranties.append({
                    'user_id': user_id,
                    'email': email,
                    'first_name': first_name or 'User',  # Default if first_name is NULL
                    'warranty_id': warranty_id,
                    'product_name': product_name,
                    'expiration_date': expiration_date_str,
                })

            return expiring_warranties

    except Exception as e:
        logger.error(f"Error retrieving expiring warranties: {e}")
        return []  # Return an empty list on error
    finally:
        if conn:
            release_db_connection(conn)

def format_expiration_email(user, warranties, get_db_connection, release_db_connection, email_base_url=None):
    """
    Format an email notification for expiring warranties.
    Returns a MIMEMultipart email object with both text and HTML versions.
    """
    subject = "Warracker: Upcoming Warranty Expirations"
    
    # Get email base URL from settings with correct precedence
    # Priority: Explicit arg > Environment Variable > Database Setting > Hardcoded Default
    if email_base_url is None:
        email_base_url = os.environ.get('APP_BASE_URL')
    if email_base_url is None:
        # Fall back to database setting if environment variable is not set
        conn = None
        email_base_url = 'http://localhost:8080'  # Default fallback
        try:
            conn = get_db_connection()
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("SELECT value FROM site_settings WHERE key = 'email_base_url'")
                result = cur.fetchone()
                if result:
                    email_base_url = result[0]
                else:
                    logger.warning("email_base_url setting not found, using default.")
        except Exception as e:
            logger.error(f"Error fetching email_base_url from settings: {e}. Using default.")
        finally:
            if conn:
                release_db_connection(conn)
    
    # Ensure base URL doesn't end with a slash
    email_base_url = email_base_url.rstrip('/')

    # EMAIL-01: the recipient's own first name and product names are
    # user-controlled strings. Escape them in the HTML part so markup
    # typed into a name or product renders as text in the mailbox. The
    # plain text part keeps the raw values. The base URL is escaped
    # for its href attributes as well; it comes from an admin-written
    # setting, and escaping keeps a stray quote or ampersand from
    # breaking out of the attribute.
    first_name_html = html.escape(str(user['first_name']))
    email_base_url_html = html.escape(email_base_url, quote=True)

    # Create both plain text and HTML versions of the email body
    text_body = f"Hello {user['first_name']},\\n\\n"
    text_body += "The following warranties are expiring soon:\\n\\n"

    html_body = f"""\
    <html>
      <head></head>
      <body>
        <p>Hello {first_name_html},</p>
        <p>The following warranties are expiring soon:</p>
        <table border="1" style="border-collapse: collapse;">
          <thead>
            <tr>
              <th style="padding: 8px; text-align: left;">Product Name</th>
              <th style="padding: 8px; text-align: left;">Expiration Date</th>
            </tr>
          </thead>
          <tbody>
    """

    for warranty in warranties:
        text_body += f"- {warranty['product_name']} (expires on {warranty['expiration_date']})\\n"
        product_name_html = html.escape(str(warranty['product_name']))
        html_body += f"""\
            <tr>
              <td style="padding: 8px;">{product_name_html}</td>
              <td style="padding: 8px;">{warranty['expiration_date']}</td>
            </tr>
        """

    text_body += "\\nLog in to Warracker to view details:\\n"
    text_body += f"{email_base_url}\\n\\n"
    text_body += "Manage your notification settings:\\n"
    text_body += f"{email_base_url}/settings-new.html\\n"

    html_body += f"""\
          </tbody>
        </table>
        <p>Log in to <a href="{email_base_url_html}">Warracker</a> to view details.</p> 
        <p>Manage your notification settings <a href="{email_base_url_html}/settings-new.html">here</a>.</p>
      </body>
    </html>
    """

    # Create a MIMEMultipart object for both text and HTML
    msg = MIMEMultipart('alternative')
    msg['Subject'] = subject
    # Single canonical sender variable (issue #201)
    try:
        from .utils import get_smtp_from_address
    except ImportError:
        from utils import get_smtp_from_address
    msg['From'] = get_smtp_from_address()
    msg['To'] = user['email']

    part1 = MIMEText(text_body, 'plain')
    part2 = MIMEText(html_body, 'html')

    msg.attach(part1)
    msg.attach(part2)

    return msg

def is_notification_due(utc_now, notification_time, timezone, channel_name, user_id):
    """Check if a notification is due for a user based on their timezone and preferences"""
    try:
        user_tz = ZoneInfo(timezone or 'UTC')
        user_local_time = utc_now.replace(tzinfo=UTC).astimezone(user_tz)
        time_hour, time_minute = map(int, notification_time.split(':'))
        
        user_minutes = time_hour * 60 + time_minute
        current_minutes = user_local_time.hour * 60 + user_local_time.minute
        time_diff = current_minutes - user_minutes
        
        # Handle day rollovers
        if time_diff < -720:  # More than 12 hours behind, probably crossed midnight
            time_diff += 1440
        elif time_diff > 720:  # More than 12 hours ahead, probably went backward over midnight  
            time_diff -= 1440

        if 0 <= time_diff <= 2:
            current_date = user_local_time.strftime('%Y-%m-%d')
            last_sent_key = f"{channel_name}_{user_id}_{current_date}"
            if last_sent_key not in last_notification_sent:
                last_notification_sent[last_sent_key] = True
                logger.info(f"User {user_id} eligible for {channel_name} notification at their local time {notification_time} ({timezone}). Time diff: {time_diff} minutes")
                return True
    except Exception as e:
        logger.error(f"Error processing timezone for user {user_id}: {e}")
    return False

def process_email_notifications(all_warranties, eligible_user_ids, is_manual, get_db_connection, release_db_connection):
    """Process and send email notifications"""
    logger.info(f"Processing email notifications for {len(eligible_user_ids)} eligible users")
    
    # Group warranties by user
    users_warranties = {}
    for warranty in all_warranties:
        user_id = warranty['user_id']
        email = warranty['email']
        
        # Check if user should receive notifications
        if not is_manual and user_id not in eligible_user_ids:
            continue
            
        if email not in users_warranties:
            users_warranties[email] = {
                'user_id': user_id,
                'first_name': warranty['first_name'],
                'warranties': []
            }
        users_warranties[email]['warranties'].append(warranty)
    
    if not users_warranties:
        logger.info("No users to notify via email")
        return
        
    # Get SMTP settings from environment variables
    smtp_host = os.environ.get('SMTP_HOST', 'localhost')
    smtp_port = int(os.environ.get('SMTP_PORT', '1025'))
    smtp_username = os.environ.get('SMTP_USERNAME')  # no fake default (issue #201)
    smtp_password = os.environ.get('SMTP_PASSWORD', '')
    if os.environ.get('SMTP_PASSWORD_FILE'):
        smtp_password = open(os.environ.get('SMTP_PASSWORD_FILE'), 'r').read().strip()
    smtp_use_tls_env = os.environ.get('SMTP_USE_TLS', 'not_set').lower()
    
    # For manual triggers, check email preferences
    email_enabled_users = set()
    if is_manual:
        conn_manual = None
        try:
            conn_manual = get_db_connection()
            with conn_manual.cursor() as cur:
                cur.execute("""
                    SELECT column_name FROM information_schema.columns 
                    WHERE table_name='user_preferences' AND column_name='notification_channel'
                """)
                has_channel_column = bool(cur.fetchone())
                
                if has_channel_column:
                    cur.execute("""
                        SELECT DISTINCT u.id 
                        FROM users u
                        JOIN user_preferences up ON u.id = up.user_id
                        WHERE u.is_active = TRUE 
                        AND up.notification_channel IN ('email', 'both')
                    """)
                    email_enabled_users = set(row[0] for row in cur.fetchall())
                else:
                    email_enabled_users = set(user_data.get('user_id') for user_data in users_warranties.values())
        except Exception as e:
            logger.error(f"Error checking email preferences for manual trigger: {e}")
            email_enabled_users = set(user_data.get('user_id') for user_data in users_warranties.values())
        finally:
            if conn_manual:
                release_db_connection(conn_manual)
    
    # Send emails
    try:
        logger.info(f"Attempting SMTP connection to {smtp_host}:{smtp_port}")
        if smtp_port == 465:
            server = smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=10)
        else:
            server = smtplib.SMTP(smtp_host, smtp_port, timeout=10)
            
            should_use_starttls = False
            if smtp_port == 587:
                should_use_starttls = (smtp_use_tls_env != 'false')
            elif smtp_use_tls_env == 'true':
                should_use_starttls = True

            if should_use_starttls:
                server.starttls()
        
        if smtp_username and smtp_password:
            server.login(smtp_username, smtp_password)

        emails_sent = 0
        utc_now = datetime.now(UTC)
        timestamp = int(utc_now.timestamp())
        
        # Resolve email_base_url ONCE before the user loop instead of opening a DB connection per recipient
        resolved_email_base_url = os.environ.get('APP_BASE_URL')
        if resolved_email_base_url is None:
            resolved_email_base_url = 'http://localhost:8080'
            base_conn = None
            try:
                base_conn = get_db_connection()
                base_conn.autocommit = True
                with base_conn.cursor() as cur:
                    cur.execute("SELECT value FROM site_settings WHERE key = 'email_base_url'")
                    row = cur.fetchone()
                    if row and row[0]:
                        resolved_email_base_url = row[0]
            except Exception as e:
                logger.error(f"Error fetching email_base_url from settings: {e}. Using default.")
            finally:
                if base_conn:
                    release_db_connection(base_conn)

        # Prune stale entries from last_notification_sent so memory stays bounded
        if len(last_notification_sent) > 500:
            cutoff_ts = timestamp - 86400
            stale_keys = [k for k, v in last_notification_sent.items() if isinstance(v, (int, float)) and v < cutoff_ts]
            for k in stale_keys:
                last_notification_sent.pop(k, None)

        for email, user_data in users_warranties.items():
            user_id_to_check = user_data.get('user_id')
            
            # For manual triggers, check if user has email notifications enabled
            if is_manual and user_id_to_check not in email_enabled_users:
                continue
            
            # For manual triggers, check if we've sent recently
            if is_manual and email in last_notification_sent:
                last_sent = last_notification_sent[email]
                if timestamp - last_sent < 120:
                    continue
            
            msg = format_expiration_email(
                {'first_name': user_data['first_name'], 'email': email},
                user_data['warranties'],
                get_db_connection,
                release_db_connection,
                email_base_url=resolved_email_base_url,
            )
            try:
                server.sendmail(smtp_username or msg['From'], email, msg.as_string())
                last_notification_sent[email] = timestamp
                emails_sent += 1
                logger.info(f"Email sent to {email} for {len(user_data['warranties'])} warranties")
            except Exception as e:
                logger.error(f"Error sending email to {email}: {e}")
        
        logger.info(f"Email process completed. Sent {emails_sent} emails")
        server.quit()
        
    except Exception as e:
        logger.error(f"Error connecting to SMTP server: {e}")

def days_until_expiry(expiration_date):
    """Days from today until expiration. Returns None if unparseable."""
    try:
        if isinstance(expiration_date, str):
            parsed = datetime.fromisoformat(expiration_date.replace('Z', '+00:00'))
            exp_date = parsed.date()
        elif isinstance(expiration_date, datetime):
            exp_date = expiration_date.date()
        else:
            exp_date = expiration_date
        return (exp_date - date.today()).days
    except Exception:
        return None

def filter_to_due_thresholds(warranties, thresholds, channel, conn):
    """Keep warranties due for a threshold notification (issue #188).

    A warranty is due when days_until_expiry <= one of the configured
    thresholds and no notification_log row exists for that
    (warranty, threshold, channel) yet. Returns [(warranty, threshold)].
    The <= comparison (instead of ==) lets a missed day still notify
    once at the next run instead of skipping the threshold entirely.
    """
    if not thresholds or not warranties:
        return []
    thresholds = sorted(set(int(t) for t in thresholds))
    candidates = []
    candidate_wids = []
    for w in warranties:
        warranty_id = w.get('warranty_id')
        if not warranty_id:
            continue
        days_left = days_until_expiry(w.get('expiration_date'))
        if days_left is None or days_left < 0:
            continue
        hit = next((t for t in thresholds if days_left <= t), None)
        if hit is None:
            continue
        candidates.append((w, warranty_id, hit))
        candidate_wids.append(warranty_id)

    if not candidates:
        return []

    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT warranty_id, days_before FROM notification_log "
                "WHERE channel = %s AND warranty_id = ANY(%s)",
                (channel, list(set(candidate_wids))),
            )
            already_sent = set(cur.fetchall())
    except Exception as e:
        logger.error(f"Error filtering threshold notifications: {e}")
        return []

    return [(w, hit) for w, wid, hit in candidates if (wid, hit) not in already_sent]

def mark_thresholds_sent(due_pairs, channel, conn):
    """Record sent threshold notifications so they are not repeated."""
    if not due_pairs:
        return
    try:
        rows = [(w.get('warranty_id'), threshold, channel) for w, threshold in due_pairs]
        with conn.cursor() as cur:
            execute_values(
                cur,
                "INSERT INTO notification_log (warranty_id, days_before, channel) "
                "VALUES %s ON CONFLICT DO NOTHING",
                rows,
                page_size=500,
            )
        conn.commit()
    except Exception as e:
        logger.error(f"Error recording sent notifications: {e}")
        try:
            conn.rollback()
        except Exception:
            pass


def claim_thresholds(due_pairs, channel, conn):
    """Claim due thresholds so only one process sends each one (#299).

    Inserts the notification_log row up front and returns only the
    pairs this process actually inserted (INSERT ... ON CONFLICT DO
    NOTHING RETURNING). A concurrent copy of the job that loses the
    race gets no row back and sends nothing, so a threshold is never
    sent twice even if two processes run the job at once. The caller
    must delete the claimed rows again (unclaim_thresholds) if the
    send fails, so a failed send stays due and retries on the next
    tick instead of being lost.
    """
    if not due_pairs:
        return []
    try:
        rows = [(w.get('warranty_id'), threshold, channel) for w, threshold in due_pairs]
        with conn.cursor() as cur:
            inserted = execute_values(
                cur,
                "INSERT INTO notification_log (warranty_id, days_before, channel) "
                "VALUES %s ON CONFLICT DO NOTHING "
                "RETURNING warranty_id, days_before",
                rows,
                page_size=500,
                fetch=True,
            )
        conn.commit()
        inserted_set = set(inserted)
        claimed = []
        seen = set()
        for w, threshold in due_pairs:
            key = (w.get('warranty_id'), threshold)
            if key in inserted_set and key not in seen:
                seen.add(key)
                claimed.append((w, threshold))
        return claimed
    except Exception as e:
        logger.error(f"Error claiming threshold notifications: {e}")
        try:
            conn.rollback()
        except Exception:
            pass
        return []


def unclaim_thresholds(pairs, channel, conn):
    """Delete claimed rows again so a failed send stays due (#299)."""
    if not pairs:
        return
    try:
        wids = [w.get('warranty_id') for w, _ in pairs]
        days = [threshold for _, threshold in pairs]
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM notification_log nl "
                "USING UNNEST(%s::int[], %s::int[]) AS v(wid, db) "
                "WHERE nl.warranty_id = v.wid AND nl.days_before = v.db AND nl.channel = %s",
                (wids, days, channel),
            )
        conn.commit()
    except Exception as e:
        logger.error(f"Error releasing claimed threshold notifications: {e}")
        try:
            conn.rollback()
        except Exception:
            pass

def process_apprise_notifications(all_warranties, eligible_user_ids, is_manual, get_db_connection, release_db_connection):
    """Process and send Apprise notifications"""
    # ---> FIX: Get the handler from the application context <---
    apprise_handler = current_app.config.get('APPRISE_HANDLER')

    if not apprise_handler:
        logger.info("Apprise handler not found in app config, skipping Apprise notifications.")
        return

    if is_manual:
        logger.debug("Manual trigger: Skipping Apprise notifications (use dedicated Apprise endpoint for manual Apprise notifications)")
        return

    logger.info(f"Processing Apprise notifications for {len(eligible_user_ids)} eligible users.")

    # Thresholds claimed by this run and thresholds already recorded as
    # sent. If the run fails part-way, the claimed-but-unrecorded ones
    # are released again so they stay due and retry (#299).
    claimed_pairs = []
    recorded_pairs = []

    try:
        # Reload configuration to ensure we have the latest settings from the database
        apprise_handler.reload_configuration()
        
        if not apprise_handler.is_available():
            logger.info("Apprise is not enabled or configured, skipping.")
            return

        if not eligible_user_ids:
            logger.info("No users eligible for Apprise notifications")
            return

        # Filter warranties for eligible users
        warranties_for_apprise = [w for w in all_warranties if w['user_id'] in eligible_user_ids]
        
        if not warranties_for_apprise:
            logger.info("No expiring warranties for Apprise-eligible users.")
            return

        # Get the Apprise notification settings
        notification_mode = get_site_setting('apprise_notification_mode', 'global')
        warranty_scope = get_site_setting('apprise_warranty_scope', 'all')
        logger.info(f"Apprise notification mode set to: '{notification_mode}', warranty scope: '{warranty_scope}'")
        
        # Apply warranty scope filtering
        if warranty_scope == 'admin':
            admin_user_id = None
            conn_scope = None
            try:
                conn_scope = get_db_connection()
                with conn_scope.cursor() as cur:
                    cur.execute("SELECT id FROM users WHERE is_owner = TRUE LIMIT 1")
                    owner_result = cur.fetchone()
                    if owner_result:
                        admin_user_id = owner_result[0]
                    else:
                        cur.execute("SELECT id FROM users WHERE is_admin = TRUE ORDER BY id LIMIT 1")
                        admin_result = cur.fetchone()
                        if admin_result:
                            admin_user_id = admin_result[0]
            except Exception as e:
                logger.error(f"Error finding admin user ID for warranty scope filtering: {e}")
            finally:
                if conn_scope:
                    release_db_connection(conn_scope)
            
            if admin_user_id:
                original_count = len(warranties_for_apprise)
                warranties_for_apprise = [w for w in warranties_for_apprise if w['user_id'] == admin_user_id]
                logger.info(f"Warranty scope 'admin': Filtered from {original_count} to {len(warranties_for_apprise)} warranties")
            else:
                logger.warning("Warranty scope 'admin' requested but no admin user found, including all warranties")
        
        if not warranties_for_apprise:
            logger.info("No expiring warranties after scope filtering")
            return

        logger.info(f"Processing Apprise notifications in {notification_mode.upper()} mode for {len(warranties_for_apprise)} warranties")

        # Issue #188: only notify once per configured threshold (e.g. 30d, 7d)
        # instead of every day until expiration. Filter to warranties that
        # have crossed a threshold without being notified for it yet.
        due_pairs = []
        filter_conn = None
        try:
            filter_conn = get_db_connection()
            due_pairs = filter_to_due_thresholds(
                warranties_for_apprise,
                apprise_handler.expiration_days,
                'apprise',
                filter_conn,
            )
        except Exception as e:
            logger.error(f"Error preparing threshold notifications: {e}")
        finally:
            if filter_conn:
                try:
                    release_db_connection(filter_conn)
                except Exception:
                    pass
        if not due_pairs:
            logger.info("No threshold notifications due; skipping Apprise send")
            return
        # Claim the due thresholds up front (#299): only the pairs this
        # process actually inserts are sent, so a concurrent copy of the
        # job cannot send the same threshold twice.
        claim_conn = None
        try:
            claim_conn = get_db_connection()
            claimed_pairs = claim_thresholds(due_pairs, 'apprise', claim_conn)
        except Exception as e:
            logger.error(f"Error claiming threshold notifications: {e}")
        finally:
            if claim_conn:
                try:
                    release_db_connection(claim_conn)
                except Exception:
                    pass
        if not claimed_pairs:
            logger.info("No threshold notifications claimed; skipping Apprise send")
            return
        due_pairs = claimed_pairs
        warranties_for_apprise = [w for w, _ in due_pairs]
        logger.info(f"{len(warranties_for_apprise)} warranties due for a threshold notification")

        def _record_sent(pairs):
            # Rows were already inserted and committed by claim_thresholds();
            # just record them as confirmed sent so an error later won't unclaim them.
            recorded_pairs.extend(pairs)

        def _unclaim(pairs):
            rc = None
            try:
                rc = get_db_connection()
                unclaim_thresholds(pairs, 'apprise', rc)
            except Exception as e:
                logger.error(f"Error releasing claimed notifications: {e}")
            finally:
                if rc:
                    try:
                        release_db_connection(rc)
                    except Exception:
                        pass

        if notification_mode == 'global':
            # GLOBAL MODE: Send one consolidated notification
            logger.info("Sending GLOBAL Apprise notification")
            success = apprise_handler.send_global_expiration_notification(warranties_for_apprise)
            logger.info(f"Global Apprise notification result: {'Success' if success else 'Failed'}")
            if success:
                _record_sent(due_pairs)
            else:
                _unclaim(due_pairs)

        elif notification_mode == 'individual':
            # INDIVIDUAL MODE: Send one notification per user
            logger.info("Sending INDIVIDUAL Apprise notifications")
            sent_count = 0
            error_count = 0

            # Group due warranties by user
            user_warranties = {}
            user_pairs = {}
            for w, threshold in due_pairs:
                uid = w['user_id']
                user_warranties.setdefault(uid, []).append(w)
                user_pairs.setdefault(uid, []).append((w, threshold))

            # Send notification for each user
            for user_id, warranties in user_warranties.items():
                try:
                    success = apprise_handler.send_individual_expiration_notification(user_id, warranties, get_db_connection, release_db_connection)
                    if success:
                        sent_count += 1
                        logger.info(f"Individual Apprise notification sent for user {user_id}")
                        _record_sent(user_pairs[user_id])
                    else:
                        error_count += 1
                        logger.warning(f"Individual Apprise notification failed for user {user_id}")
                        _unclaim(user_pairs[user_id])
                except Exception as e:
                    logger.error(f"Error sending individual Apprise notification for user {user_id}: {e}")
                    error_count += 1
                    _unclaim(user_pairs[user_id])

            logger.info(f"Individual Apprise notifications completed: {sent_count} sent, {error_count} errors")

        else:
            logger.warning(f"Unknown Apprise notification mode: '{notification_mode}'. Skipping Apprise notifications.")
            _unclaim(due_pairs)

    except Exception as e:
        logger.error(f"Error sending Apprise notifications: {e}")
        # A failure part-way through must not leave claimed thresholds
        # marked as sent: release the ones that were never recorded so
        # they stay due and retry on the next tick.
        unsent = [p for p in claimed_pairs if p not in recorded_pairs]
        if unsent:
            try:
                rc = get_db_connection()
                try:
                    unclaim_thresholds(unsent, 'apprise', rc)
                finally:
                    release_db_connection(rc)
            except Exception:
                pass

def send_expiration_notifications(manual_trigger=False, get_db_connection=None, release_db_connection=None):
    """
    Main function to send warranty expiration notifications.
    Refactored for better separation of email and Apprise notification logic.
    Now properly manages database connections for the entire job execution.
    
    Args:
        manual_trigger (bool): Whether this function was triggered manually (vs scheduled)
        get_db_connection: Database connection function
        release_db_connection: Database connection release function
    """
    if get_db_connection is None or release_db_connection is None:
        logger.error("Database connection functions not provided")
        return

    if not notification_lock.acquire(blocking=False):
        logger.info("Notification job already running, skipping")
        return

    conn = None
    try:
        logger.info("Starting expiration notification process")
        # Acquire a fresh database connection for this entire job run
        conn = get_db_connection()
        
        users_to_notify_email = set()
        users_to_notify_apprise = set()

        if not manual_trigger:
            with conn.cursor() as cur:
                utc_now = datetime.now(UTC)
                
                # Check if required columns exist for dynamic query building
                cur.execute("""
                    SELECT column_name FROM information_schema.columns 
                    WHERE table_name='user_preferences' 
                    AND column_name IN ('notification_channel', 'apprise_notification_time', 'apprise_timezone')
                """)
                existing_columns = [row[0] for row in cur.fetchall()]
                
                has_notification_channel = 'notification_channel' in existing_columns
                has_apprise_notification_time = 'apprise_notification_time' in existing_columns
                has_apprise_timezone = 'apprise_timezone' in existing_columns
                
                # Build dynamic query based on available columns
                select_fields = [
                    "u.id", 
                    "u.email",
                    "up.notification_time",
                    "up.timezone",
                    "up.notification_frequency"
                ]
                
                if has_apprise_notification_time:
                    select_fields.append("up.apprise_notification_time")
                else:
                    select_fields.append("up.notification_time as apprise_notification_time")
                
                if has_apprise_timezone:
                    select_fields.append("up.apprise_timezone")
                else:
                    select_fields.append("up.timezone as apprise_timezone")
                
                if has_notification_channel:
                    select_fields.append("up.notification_channel")
                    where_clause = "WHERE u.is_active = TRUE AND up.notification_channel != 'none'"
                else:
                    select_fields.append("'email' as notification_channel")
                    where_clause = "WHERE u.is_active = TRUE"
                
                query = f"""
                    SELECT {', '.join(select_fields)}
                    FROM users u
                    JOIN user_preferences up ON u.id = up.user_id
                    {where_clause}
                """
                cur.execute(query)
                eligible_users = cur.fetchall()

                for user in eligible_users:
                    try:
                        user_id, email, email_time, tz, frequency, apprise_time, apprise_tz, channel = user
                        
                        # Check Email Eligibility
                        if channel in ['email', 'both']:
                            # Check frequency
                            should_send = False
                            user_tz = ZoneInfo(tz or 'UTC')
                            user_local_time = utc_now.replace(tzinfo=UTC).astimezone(user_tz)
                            
                            if frequency == 'daily':
                                should_send = True
                            elif frequency == 'weekly' and user_local_time.weekday() == 0:
                                should_send = True
                            elif frequency == 'monthly' and user_local_time.day == 1:
                                should_send = True
                            
                            if should_send and is_notification_due(utc_now, email_time, tz, 'email', user_id):
                                users_to_notify_email.add(user_id)
                        
                        # Check Apprise Eligibility
                        if channel in ['apprise', 'both']:
                            # Use separate frequency check for Apprise if available
                            should_send_apprise = True  # Default to daily for now
                            if is_notification_due(utc_now, apprise_time, apprise_tz or tz, 'apprise', user_id):
                                users_to_notify_apprise.add(user_id)

                    except Exception as e:
                        logger.error(f"Error processing user {user}: {e}")
                        continue

        if not users_to_notify_email and not users_to_notify_apprise and not manual_trigger:
            logger.info("No users are scheduled for notifications at this time")
            return

        # Get expiring warranties using the connection functions
        expiring_warranties = get_expiring_warranties(get_db_connection, release_db_connection)
        if not expiring_warranties:
            logger.info("No expiring warranties found.")
            return

        # --- Process Email Notifications ---
        if manual_trigger or users_to_notify_email:
            process_email_notifications(expiring_warranties, users_to_notify_email, manual_trigger, get_db_connection, release_db_connection)

        # --- Process Apprise Notifications ---
        if manual_trigger or users_to_notify_apprise:
            process_apprise_notifications(expiring_warranties, users_to_notify_apprise, manual_trigger, get_db_connection, release_db_connection)

    except Exception as e:
        logger.error(f"Error in send_expiration_notifications: {e}")
    finally:
        # Ensure the connection is always released
        if conn:
            release_db_connection(conn)
        notification_lock.release()

def should_run_scheduler():
    """Check if this process should start the scheduler from create_app.

    Under gunicorn the scheduler is started exactly once, in the master
    from when_ready, so create_app must never start it there: the master
    would start it before forking and every worker would inherit a
    running copy (#299). Workers never run create_app under preload
    anyway. Outside gunicorn (dev server, single process) the single
    process runs it. WARRACKER_GUNICORN_MASTER is set by the gunicorn
    config at import time, before the preloaded app loads.
    """
    worker_id = os.environ.get('GUNICORN_WORKER_ID')

    if worker_id is not None:
        logger.info(f"ℹ️ Scheduler will NOT run in this worker (ID: {worker_id}); it runs in the gunicorn master.")
        return False

    if os.environ.get('WARRACKER_GUNICORN_MASTER'):
        logger.info("ℹ️ Scheduler will NOT run in the gunicorn master from create_app; it is started from when_ready.")
        return False

    logger.info(f"✅ Scheduler will run: Single-worker environment detected (Worker ID not set).")
    return True


def _master_scheduler_status_path(master_pid=None):
    """Path to the live scheduler status snapshot written by the gunicorn master."""
    import tempfile
    pid = master_pid or os.environ.get('WARRACKER_GUNICORN_MASTER_PID') or os.getpid()
    uid = os.getuid() if hasattr(os, 'getuid') else 0
    runtime_dir = os.path.join(tempfile.gettempdir(), f'warracker-runtime-{uid}')
    try:
        os.makedirs(runtime_dir, mode=0o700, exist_ok=True)
        os.chmod(runtime_dir, 0o700)
    except OSError:
        runtime_dir = tempfile.gettempdir()
    return os.path.join(runtime_dir, f'scheduler_status_{pid}.json')


def _collect_local_scheduler_jobs():
    """Return serializable job descriptors from the in-process scheduler."""
    if not (scheduler and hasattr(scheduler, 'get_jobs')):
        return False, []
    try:
        jobs = scheduler.get_jobs()
        return bool(scheduler.running), [
            {
                'id': job.id,
                'next_run_time': job.next_run_time.isoformat() if job.next_run_time else None,
                'trigger': str(job.trigger),
            }
            for job in jobs
        ]
    except Exception as e:
        logger.error(f"Error getting scheduler jobs: {e}")
        return False, []


def _write_master_scheduler_status():
    """Publish the master's live scheduler status so gunicorn workers can read it (#299)."""
    if not os.environ.get('WARRACKER_GUNICORN_MASTER') or os.environ.get('GUNICORN_WORKER_ID') is not None:
        return
    try:
        import json
        running, jobs = _collect_local_scheduler_jobs()
        payload = {
            'master_pid': os.getpid(),
            'scheduler_initialized': bool(scheduler_initialized),
            'scheduler_running': running,
            'scheduler_jobs': jobs,
            'updated_at': datetime.now(UTC).isoformat(),
        }
        path = _master_scheduler_status_path(os.getpid())
        tmp_path = f"{path}.{os.getpid()}.tmp"
        with open(tmp_path, 'w', encoding='utf-8') as fh:
            json.dump(payload, fh)
        os.replace(tmp_path, path)
    except Exception as e:
        logger.debug(f"Could not write master scheduler status snapshot: {e}")


def _clear_master_scheduler_status():
    """Remove the master scheduler status snapshot on master shutdown."""
    if not os.environ.get('WARRACKER_GUNICORN_MASTER') or os.environ.get('GUNICORN_WORKER_ID') is not None:
        return
    try:
        path = _master_scheduler_status_path(os.getpid())
        if os.path.exists(path):
            os.remove(path)
    except Exception:
        pass


def _read_master_scheduler_status():
    """Read the gunicorn master's scheduler snapshot from a worker process."""
    master_pid_str = os.environ.get('WARRACKER_GUNICORN_MASTER_PID')
    if not master_pid_str:
        return None
    try:
        master_pid = int(master_pid_str)
        # Verify the master process is alive before trusting the snapshot.
        os.kill(master_pid, 0)
    except (ValueError, OSError):
        return None
    try:
        import json
        path = _master_scheduler_status_path(master_pid)
        with open(path, 'r', encoding='utf-8') as fh:
            data = json.load(fh)
        if data.get('master_pid') != master_pid:
            return None
        return data
    except Exception:
        return None


def discard_inherited_scheduler():
    """Drop a scheduler inherited across a fork, without closing it.

    Under gunicorn with preload_app the master starts the scheduler
    before forking, so every worker inherits a running copy (#299).
    That copy must never send. Shutting it down would join its thread,
    which is a copy of the master's dead thread, so instead remove its
    only job, mark it stopped, and wake/stop any inherited event or
    greenlet so it exits immediately without sending anything. The
    master keeps the real scheduler. Safe to call when no scheduler
    exists.
    """
    global scheduler, scheduler_initialized
    if scheduler is None:
        return
    old_scheduler = scheduler
    try:
        old_scheduler.remove_job('notification_job')
    except Exception:
        pass
    try:
        old_scheduler.state = STATE_STOPPED
    except Exception:
        pass
    try:
        ev = getattr(old_scheduler, '_event', None)
        if ev is not None and hasattr(ev, 'set'):
            ev.set()
    except Exception:
        pass
    try:
        greenlet = getattr(old_scheduler, '_greenlet', None)
        if greenlet is not None and hasattr(greenlet, 'kill'):
            greenlet.kill(block=False)
    except Exception:
        pass
    scheduler = None
    scheduler_initialized = False
    logger.info("ℹ️ Discarded scheduler inherited from the gunicorn master; this worker will not send notifications.")


def init_scheduler(app, get_db_connection, release_db_connection, force=False):
    """Initialize the scheduler if this is the appropriate process.

    With force=True the should_run_scheduler check is skipped; the
    gunicorn when_ready hook uses that to start the single scheduler
    in the master. A second call is a no-op when the job already
    exists, so create_app and when_ready (or app.py) cannot add the
    job twice.
    """
    global scheduler, scheduler_initialized

    if not force and not should_run_scheduler():
        logger.info("ℹ️ Scheduler not started in this process")
        scheduler_initialized = False
        return False

    try:
        # Initialize scheduler if not already done
        if scheduler is None:
            # First try GeventScheduler if gevent is available and we're in a gevent worker
            worker_class = os.environ.get('GUNICORN_WORKER_CLASS', '')

            if GEVENT_SCHEDULER_AVAILABLE and worker_class == 'gevent':
                try:
                    scheduler = GeventScheduler(
                        job_defaults={
                            'coalesce': True,
                            'max_instances': 1,
                            'misfire_grace_time': 300
                        }
                    )
                    logger.info("Using GeventScheduler for gevent worker compatibility")
                except Exception as gevent_error:
                    logger.warning(f"Failed to initialize GeventScheduler: {gevent_error}")
                    logger.info("Falling back to BackgroundScheduler")
                    if BACKGROUND_SCHEDULER_AVAILABLE:
                        scheduler = BackgroundScheduler(
                            job_defaults={
                                'coalesce': True,
                                'max_instances': 1,
                                'misfire_grace_time': 300
                            }
                        )
                        logger.info("Using BackgroundScheduler (GeventScheduler fallback)")
                    else:
                        logger.error("BackgroundScheduler not available for fallback")
                        return False
            else:
                if BACKGROUND_SCHEDULER_AVAILABLE:
                    scheduler = BackgroundScheduler(
                        job_defaults={
                            'coalesce': True,
                            'max_instances': 1,
                            'misfire_grace_time': 300
                        }
                    )
                    if worker_class == 'gevent':
                        logger.info("Using BackgroundScheduler with gevent worker (GeventScheduler not available)")
                    else:
                        logger.info(f"Using BackgroundScheduler with {worker_class} worker")
                else:
                    logger.error("No scheduler available (BackgroundScheduler not found)")
                    return False

        # ---> FIX: Create a wrapper that pushes an app context <---
        def notification_job_with_context():
            try:
                with app.app_context():
                    send_expiration_notifications(
                        manual_trigger=False,
                        get_db_connection=get_db_connection,
                        release_db_connection=release_db_connection
                    )
            finally:
                _write_master_scheduler_status()

        # Only add the job once: a second init_scheduler call (from
        # app.py after create_app, or from when_ready after create_app)
        # used to re-add it and fail with ConflictingIdError.
        if scheduler.get_job('notification_job') is None:
            scheduler.add_job(func=notification_job_with_context, trigger="interval", minutes=2, id='notification_job')
            if not scheduler.running:
                scheduler.start()
            logger.info("✅ Notification scheduler started - checking every 2 minutes")

            # Add a shutdown hook. Guard against the scheduler having
            # been discarded (set to None) by a forked worker, or
            # already stopped by another hook; the hook is inherited
            # across the fork too, so more than one may be registered.
            def _shutdown_scheduler():
                _clear_master_scheduler_status()
                if scheduler is not None and scheduler.running:
                    scheduler.shutdown()

            atexit.register(_shutdown_scheduler)
        else:
            logger.info("ℹ️ Notification scheduler already running; keeping the existing job")
        scheduler_initialized = True
        _write_master_scheduler_status()
        return True
    except Exception as e:
        logger.error(f"❌ Failed to start scheduler: {e}")
        scheduler_initialized = False
        return False

def ensure_scheduler_initialized(get_db_connection, release_db_connection):
    """Ensure scheduler is initialized on the first request if it wasn't at startup"""
    global scheduler_initialized, scheduler_retry_attempted
    if not scheduler_initialized and not scheduler_retry_attempted:
        logger.info("Retrying scheduler initialization on first request...")
        scheduler_initialized = init_scheduler(get_db_connection, release_db_connection)
        scheduler_retry_attempted = True

def get_scheduler_status():
    """Get current scheduler status for admin endpoints"""
    global scheduler_initialized, scheduler_retry_attempted
    
    worker_id = os.environ.get('GUNICORN_WORKER_ID', 'unknown')
    worker_name = os.environ.get('GUNICORN_WORKER_PROCESS_NAME', 'unknown')
    worker_class = os.environ.get('GUNICORN_WORKER_CLASS', 'unknown')
    
    scheduler_running, scheduler_jobs = _collect_local_scheduler_jobs()
    effective_initialized = scheduler_initialized
    scheduler_owner = 'current-process'

    # Under gunicorn, HTTP requests always hit a worker whose local copy
    # was discarded in post_fork; read the live snapshot published by the
    # gunicorn master so admin diagnostics reflect reality (#299).
    if (
        not scheduler_running
        and os.environ.get('WARRACKER_GUNICORN_MASTER')
        and os.environ.get('GUNICORN_WORKER_ID') is not None
    ):
        master_status = _read_master_scheduler_status()
        if master_status is not None:
            effective_initialized = bool(master_status.get('scheduler_initialized'))
            scheduler_running = bool(master_status.get('scheduler_running'))
            scheduler_jobs = master_status.get('scheduler_jobs', [])
            scheduler_owner = 'gunicorn-master'
    
    return {
        'scheduler_initialized': effective_initialized,
        'scheduler_retry_attempted': scheduler_retry_attempted,
        'scheduler_running': scheduler_running,
        'scheduler_jobs': scheduler_jobs,
        'scheduler_owner': scheduler_owner,
        'worker_info': {
            'worker_id': worker_id,
            'worker_name': worker_name,
            'worker_class': worker_class,
            'should_run_scheduler': should_run_scheduler()
        },
        'environment_vars': {
            key: value for key, value in os.environ.items() 
            if key.startswith('GUNICORN_') or key in ['WARRACKER_MEMORY_MODE']
        }
    }

def trigger_notifications_manually(get_db_connection, release_db_connection):
    """Manually trigger warranty expiration notifications"""
    try:
        logger.info("Manual notification trigger requested")
        send_expiration_notifications(
            manual_trigger=True,
            get_db_connection=get_db_connection,
            release_db_connection=release_db_connection
        )
        return {'message': 'Notifications triggered successfully'}, 200
    except Exception as e:
        error_msg = f"Error triggering notifications: {str(e)}"
        logger.error(error_msg)
        return {'message': 'Failed to trigger notifications', 'error': error_msg}, 500
