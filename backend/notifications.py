"""Warranty expiration notification system (email, Apprise, and single-process scheduler)."""
import atexit
from datetime import UTC, date, datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
import html
import json
import logging
import os
import tempfile
import threading
import time
from zoneinfo import ZoneInfo

from flask import current_app
from psycopg2.extras import execute_values

from .db_handler import find_primary_admin_user_id, get_site_setting
from .utils import get_smtp_from_address, open_smtp_connection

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

logger = logging.getLogger(__name__)

notification_lock = threading.Lock()
last_notification_sent = {}
scheduler = None
scheduler_initialized = False
scheduler_retry_attempted = False

_JOB_DEFAULTS = {'coalesce': True, 'max_instances': 1, 'misfire_grace_time': 300}


def _resolve_email_base_url(get_db_connection=None, release_db_connection=None):
    """Resolve email base URL with precedence: APP_BASE_URL > site_settings > default."""
    base_url = (os.environ.get('APP_BASE_URL') or '').strip()
    if base_url:
        return base_url.rstrip('/')
    if get_db_connection is not None and release_db_connection is not None:
        conn = None
        try:
            conn = get_db_connection()
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("SELECT value FROM site_settings WHERE key = 'email_base_url'")
                row = cur.fetchone()
                if row and row[0]:
                    return row[0].rstrip('/')
        except Exception as e:
            logger.error(f"Error fetching email_base_url from settings: {e}. Using default.")
        finally:
            if conn:
                release_db_connection(conn)
        return 'http://localhost:8080'
    return (get_site_setting('email_base_url', 'http://localhost:8080') or 'http://localhost:8080').rstrip('/')


def get_expiring_warranties(get_db_connection, release_db_connection):
    """Get active, non-lifetime warranties inside each user's expiring_soon_days window."""
    conn = None
    try:
        for attempt in range(3):
            try:
                conn = get_db_connection()
                conn.autocommit = True
                break
            except Exception as conn_error:
                logger.warning(f"DB connection attempt {attempt + 1} failed in get_expiring_warranties: {conn_error}")
                if conn:
                    try:
                        release_db_connection(conn)
                    except Exception:
                        pass
                conn = None
                if attempt < 2:
                    time.sleep(2)
                else:
                    return []

        today = date.today()
        max_window_date = today + timedelta(days=365)
        with conn.cursor() as cur:
            cur.execute("""
                SELECT u.id, u.email, u.first_name, w.id AS warranty_id,
                       w.product_name, w.expiration_date,
                       COALESCE(up.expiring_soon_days, 30) AS expiring_soon_days
                FROM warranties w
                JOIN users u ON w.user_id = u.id
                LEFT JOIN user_preferences up ON u.id = up.user_id
                WHERE w.is_lifetime = FALSE
                  AND w.expiration_date >= %s
                  AND w.expiration_date <= %s
                  AND w.expiration_date <= (%s::date + (COALESCE(up.expiring_soon_days, 30) || ' days')::interval)::date
                  AND w.archived_at IS NULL
                  AND w.voided_at IS NULL
                  AND u.is_active = TRUE;
            """, (today, max_window_date, today))
            return [
                {
                    'user_id': row[0],
                    'email': row[1],
                    'first_name': row[2] or 'User',
                    'warranty_id': row[3],
                    'product_name': row[4],
                    'expiration_date': row[5].strftime('%Y-%m-%d'),
                }
                for row in cur.fetchall()
            ]
    except Exception as e:
        logger.error(f"Error retrieving expiring warranties: {e}")
        return []
    finally:
        if conn:
            release_db_connection(conn)


def format_expiration_email(user, warranties, get_db_connection, release_db_connection, email_base_url=None):
    """Build a multipart text+HTML expiration reminder email (escaping HTML values per EMAIL-01)."""
    base_url = (
        email_base_url.rstrip('/')
        if email_base_url is not None
        else _resolve_email_base_url(get_db_connection, release_db_connection)
    )
    first_name_html = html.escape(str(user['first_name']))
    base_url_html = html.escape(base_url, quote=True)

    text_lines = [f"Hello {user['first_name']},", "", "The following warranties are expiring soon:", ""]
    html_rows = []
    for warranty in warranties:
        text_lines.append(f"- {warranty['product_name']} (expires on {warranty['expiration_date']})")
        html_rows.append(
            f'<tr><td style="padding: 8px;">{html.escape(str(warranty["product_name"]))}</td>'
            f'<td style="padding: 8px;">{warranty["expiration_date"]}</td></tr>'
        )
    text_lines.extend([
        "",
        "Log in to Warracker to view details:",
        base_url,
        "",
        "Manage your notification settings:",
        f"{base_url}/settings-new.html",
    ])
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
            {''.join(html_rows)}
          </tbody>
        </table>
        <p>Log in to <a href="{base_url_html}">Warracker</a> to view details.</p>
        <p>Manage your notification settings <a href="{base_url_html}/settings-new.html">here</a>.</p>
      </body>
    </html>
    """

    msg = MIMEMultipart('alternative')
    msg['Subject'] = "Warracker: Upcoming Warranty Expirations"
    msg['From'] = get_smtp_from_address()
    msg['To'] = user['email']
    msg.attach(MIMEText("\n".join(text_lines), 'plain'))
    msg.attach(MIMEText(html_body, 'html'))
    return msg


def is_notification_due(utc_now, notification_time, timezone, channel_name, user_id):
    """True when the user's configured local notification time falls within the last 2 minutes."""
    try:
        user_local_time = utc_now.replace(tzinfo=UTC).astimezone(ZoneInfo(timezone or 'UTC'))
        time_hour, time_minute = map(int, notification_time.split(':'))
        time_diff = (user_local_time.hour * 60 + user_local_time.minute) - (time_hour * 60 + time_minute)
        if time_diff < -720:
            time_diff += 1440
        elif time_diff > 720:
            time_diff -= 1440

        if 0 <= time_diff <= 2:
            key = f"{channel_name}_{user_id}_{user_local_time.strftime('%Y-%m-%d')}"
            if key not in last_notification_sent:
                last_notification_sent[key] = True
                return True
    except Exception as e:
        logger.error(f"Error processing timezone for user {user_id}: {e}")
    return False


def process_email_notifications(all_warranties, eligible_user_ids, is_manual, get_db_connection, release_db_connection):
    """Group expiring warranties by user and send reminder emails via SMTP."""
    users_warranties = {}
    for warranty in all_warranties:
        uid = warranty['user_id']
        if not is_manual and uid not in eligible_user_ids:
            continue
        entry = users_warranties.setdefault(
            warranty['email'], {'user_id': uid, 'first_name': warranty['first_name'], 'warranties': []}
        )
        entry['warranties'].append(warranty)

    if not users_warranties:
        return

    email_enabled_users = set()
    if is_manual:
        conn_manual = None
        try:
            conn_manual = get_db_connection()
            with conn_manual.cursor() as cur:
                cur.execute(
                    "SELECT 1 FROM information_schema.columns "
                    "WHERE table_name='user_preferences' AND column_name='notification_channel'"
                )
                if cur.fetchone():
                    cur.execute(
                        "SELECT DISTINCT u.id FROM users u "
                        "JOIN user_preferences up ON u.id = up.user_id "
                        "WHERE u.is_active = TRUE AND up.notification_channel IN ('email', 'both')"
                    )
                    email_enabled_users = {row[0] for row in cur.fetchall()}
                else:
                    email_enabled_users = {u['user_id'] for u in users_warranties.values()}
        except Exception as e:
            logger.error(f"Error checking email preferences for manual trigger: {e}")
            email_enabled_users = {u['user_id'] for u in users_warranties.values()}
        finally:
            if conn_manual:
                release_db_connection(conn_manual)

    try:
        server, smtp_username = open_smtp_connection(starttls_default_on=False)
        timestamp = int(datetime.now(UTC).timestamp())
        resolved_base_url = _resolve_email_base_url(get_db_connection, release_db_connection)

        if len(last_notification_sent) > 500:
            cutoff_ts = timestamp - 86400
            for k in [k for k, v in last_notification_sent.items() if isinstance(v, (int, float)) and v < cutoff_ts]:
                last_notification_sent.pop(k, None)

        emails_sent = 0
        for email, user_data in users_warranties.items():
            if is_manual and user_data['user_id'] not in email_enabled_users:
                continue
            if is_manual and email in last_notification_sent and (timestamp - last_notification_sent[email] < 120):
                continue

            msg = format_expiration_email(
                {'first_name': user_data['first_name'], 'email': email},
                user_data['warranties'],
                get_db_connection,
                release_db_connection,
                email_base_url=resolved_base_url,
            )
            try:
                server.sendmail(smtp_username or msg['From'], email, msg.as_string())
                last_notification_sent[email] = timestamp
                emails_sent += 1
            except Exception as e:
                logger.error(f"Error sending email to {email}: {e}")

        logger.info(f"Email process completed. Sent {emails_sent} emails")
        server.quit()
    except Exception as e:
        logger.error(f"Error connecting to SMTP server: {e}")


def days_until_expiry(expiration_date):
    """Days from today until expiration, or None if unparseable."""
    try:
        if isinstance(expiration_date, str):
            exp_date = datetime.fromisoformat(expiration_date.replace('Z', '+00:00')).date()
        elif isinstance(expiration_date, datetime):
            exp_date = expiration_date.date()
        else:
            exp_date = expiration_date
        return (exp_date - date.today()).days
    except Exception:
        return None


def filter_to_due_thresholds(warranties, thresholds, channel, conn):
    """Keep warranties due for a threshold notification not yet logged (issue #188)."""
    if not thresholds or not warranties:
        return []
    sorted_thresholds = sorted({int(t) for t in thresholds})
    candidates = []
    for w in warranties:
        wid = w.get('warranty_id')
        days_left = days_until_expiry(w.get('expiration_date')) if wid else None
        if days_left is None or days_left < 0:
            continue
        hit = next((t for t in sorted_thresholds if days_left <= t), None)
        if hit is not None:
            candidates.append((w, wid, hit))
    if not candidates:
        return []

    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT warranty_id, days_before FROM notification_log "
                "WHERE channel = %s AND warranty_id = ANY(%s)",
                (channel, list({wid for _, wid, _ in candidates})),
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
    """Atomically claim due thresholds via INSERT ... ON CONFLICT DO NOTHING RETURNING (#299)."""
    if not due_pairs:
        return []
    try:
        rows = [(w.get('warranty_id'), threshold, channel) for w, threshold in due_pairs]
        with conn.cursor() as cur:
            inserted = execute_values(
                cur,
                "INSERT INTO notification_log (warranty_id, days_before, channel) "
                "VALUES %s ON CONFLICT DO NOTHING RETURNING warranty_id, days_before",
                rows,
                page_size=500,
                fetch=True,
            )
        conn.commit()
        inserted_set = set(inserted)
        claimed, seen = [], set()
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
    """Process and send scheduled Apprise expiration notifications."""
    handler = current_app.config.get('APPRISE_HANDLER')
    if not handler or is_manual:
        return

    claimed_pairs, recorded_pairs = [], []

    def _unclaim(pairs):
        if not pairs:
            return
        rc = None
        try:
            rc = get_db_connection()
            unclaim_thresholds(pairs, 'apprise', rc)
        except Exception as err:
            logger.error(f"Error releasing claimed notifications: {err}")
        finally:
            if rc:
                try:
                    release_db_connection(rc)
                except Exception:
                    pass

    try:
        handler.reload_configuration()
        if not handler.is_available() or not eligible_user_ids:
            return

        warranties_for_apprise = [w for w in all_warranties if w['user_id'] in eligible_user_ids]
        if not warranties_for_apprise:
            return

        notification_mode = get_site_setting('apprise_notification_mode', 'global')
        warranty_scope = get_site_setting('apprise_warranty_scope', 'all')

        # Scope lookup + threshold filtering + atomic claiming in a single DB checkout.
        conn = None
        try:
            conn = get_db_connection()
            if warranty_scope == 'admin':
                with conn.cursor() as cur:
                    admin_user_id = find_primary_admin_user_id(cur)
                if not admin_user_id:
                    logger.warning("apprise_warranty_scope='admin' but no primary admin user found; skipping Apprise send.")
                    return
                warranties_for_apprise = [w for w in warranties_for_apprise if w['user_id'] == admin_user_id]
                if not warranties_for_apprise:
                    return
            due_pairs = filter_to_due_thresholds(warranties_for_apprise, handler.expiration_days, 'apprise', conn)
            if not due_pairs:
                return
            claimed_pairs = claim_thresholds(due_pairs, 'apprise', conn)
        finally:
            if conn:
                try:
                    release_db_connection(conn)
                except Exception:
                    pass

        if not claimed_pairs:
            return

        due_pairs = claimed_pairs
        warranties_for_apprise = [w for w, _ in due_pairs]

        if notification_mode == 'global':
            if handler.send_global_expiration_notification(warranties_for_apprise):
                recorded_pairs.extend(due_pairs)
            else:
                _unclaim(due_pairs)
        elif notification_mode == 'individual':
            user_warranties, user_pairs = {}, {}
            for w, threshold in due_pairs:
                uid = w['user_id']
                user_warranties.setdefault(uid, []).append(w)
                user_pairs.setdefault(uid, []).append((w, threshold))
            for uid, warranties in user_warranties.items():
                try:
                    if handler.send_individual_expiration_notification(uid, warranties, get_db_connection, release_db_connection):
                        recorded_pairs.extend(user_pairs[uid])
                    else:
                        _unclaim(user_pairs[uid])
                except Exception as e:
                    logger.error(f"Error sending individual Apprise notification for user {uid}: {e}")
                    _unclaim(user_pairs[uid])
        else:
            logger.warning(f"Unknown Apprise notification mode: '{notification_mode}'")
            _unclaim(due_pairs)
    except Exception as e:
        logger.error(f"Error sending Apprise notifications: {e}")
        _unclaim([p for p in claimed_pairs if p not in recorded_pairs])


def send_expiration_notifications(manual_trigger=False, get_db_connection=None, release_db_connection=None):
    """Run one notification check cycle across email and Apprise channels."""
    if get_db_connection is None or release_db_connection is None:
        logger.error("Database connection functions not provided")
        return
    if not notification_lock.acquire(blocking=False):
        return

    conn = None
    try:
        conn = get_db_connection()
        users_to_notify_email, users_to_notify_apprise = set(), set()

        if not manual_trigger:
            with conn.cursor() as cur:
                utc_now = datetime.now(UTC)
                cur.execute(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name='user_preferences' "
                    "AND column_name IN ('notification_channel', 'apprise_notification_time', 'apprise_timezone')"
                )
                cols = {row[0] for row in cur.fetchall()}

                select_fields = [
                    "u.id", "u.email", "up.notification_time", "up.timezone", "up.notification_frequency",
                    "up.apprise_notification_time" if 'apprise_notification_time' in cols else "up.notification_time",
                    "up.apprise_timezone" if 'apprise_timezone' in cols else "up.timezone",
                    "up.notification_channel" if 'notification_channel' in cols else "'email'",
                ]
                where_extra = " AND up.notification_channel != 'none'" if 'notification_channel' in cols else ""
                cur.execute(
                    f"SELECT {', '.join(select_fields)} FROM users u "
                    f"JOIN user_preferences up ON u.id = up.user_id WHERE u.is_active = TRUE{where_extra}"
                )
                for user in cur.fetchall():
                    try:
                        user_id, _email, email_time, tz, frequency, apprise_time, apprise_tz, channel = user
                        if channel in ('email', 'both'):
                            user_local = utc_now.replace(tzinfo=UTC).astimezone(ZoneInfo(tz or 'UTC'))
                            freq_ok = (
                                frequency == 'daily'
                                or (frequency == 'weekly' and user_local.weekday() == 0)
                                or (frequency == 'monthly' and user_local.day == 1)
                            )
                            if freq_ok and is_notification_due(utc_now, email_time, tz, 'email', user_id):
                                users_to_notify_email.add(user_id)
                        if channel in ('apprise', 'both') and is_notification_due(
                            utc_now, apprise_time, apprise_tz or tz, 'apprise', user_id
                        ):
                            users_to_notify_apprise.add(user_id)
                    except Exception as e:
                        logger.error(f"Error processing user {user}: {e}")

        if not users_to_notify_email and not users_to_notify_apprise and not manual_trigger:
            return

        expiring_warranties = get_expiring_warranties(get_db_connection, release_db_connection)
        if not expiring_warranties:
            return

        if manual_trigger or users_to_notify_email:
            process_email_notifications(expiring_warranties, users_to_notify_email, manual_trigger, get_db_connection, release_db_connection)
        if manual_trigger or users_to_notify_apprise:
            process_apprise_notifications(expiring_warranties, users_to_notify_apprise, manual_trigger, get_db_connection, release_db_connection)
    except Exception as e:
        logger.error(f"Error in send_expiration_notifications: {e}")
    finally:
        if conn:
            release_db_connection(conn)
        notification_lock.release()


def should_run_scheduler():
    """True only in non-gunicorn single-process runs (gunicorn starts it in master via when_ready, #299)."""
    if os.environ.get('GUNICORN_WORKER_ID') is not None:
        return False
    if os.environ.get('WARRACKER_GUNICORN_MASTER'):
        return False
    return True


def _is_gunicorn_master_process():
    return bool(os.environ.get('WARRACKER_GUNICORN_MASTER')) and os.environ.get('GUNICORN_WORKER_ID') is None


def _master_scheduler_status_path(master_pid=None):
    """Path to the live scheduler status snapshot written by the gunicorn master."""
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
    if not (scheduler and hasattr(scheduler, 'get_jobs')):
        return False, []
    try:
        return bool(scheduler.running), [
            {
                'id': job.id,
                'next_run_time': job.next_run_time.isoformat() if job.next_run_time else None,
                'trigger': str(job.trigger),
            }
            for job in scheduler.get_jobs()
        ]
    except Exception as e:
        logger.error(f"Error getting scheduler jobs: {e}")
        return False, []


def _write_master_scheduler_status():
    """Publish the master's live scheduler status so gunicorn workers can read it (#299)."""
    if not _is_gunicorn_master_process():
        return
    try:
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
    if not _is_gunicorn_master_process():
        return
    try:
        path = _master_scheduler_status_path(os.getpid())
        if os.path.exists(path):
            os.remove(path)
    except Exception:
        pass


def _read_master_scheduler_status():
    master_pid_str = os.environ.get('WARRACKER_GUNICORN_MASTER_PID')
    if not master_pid_str:
        return None
    try:
        master_pid = int(master_pid_str)
        os.kill(master_pid, 0)
    except (ValueError, OSError):
        return None
    try:
        with open(_master_scheduler_status_path(master_pid), 'r', encoding='utf-8') as fh:
            data = json.load(fh)
        return data if data.get('master_pid') == master_pid else None
    except Exception:
        return None


def discard_inherited_scheduler():
    """Drop a scheduler inherited across a fork without shutting down the master's copy (#299)."""
    global scheduler, scheduler_initialized
    if scheduler is None:
        return
    old = scheduler
    for action in (
        lambda: old.remove_job('notification_job'),
        lambda: setattr(old, 'state', STATE_STOPPED),
        lambda: getattr(old, '_event', None) and old._event.set(),
        lambda: getattr(old, '_greenlet', None) and old._greenlet.kill(block=False),
    ):
        try:
            action()
        except Exception:
            pass
    scheduler = None
    scheduler_initialized = False


def _create_scheduler():
    worker_class = os.environ.get('GUNICORN_WORKER_CLASS', '')
    if GEVENT_SCHEDULER_AVAILABLE and worker_class == 'gevent':
        try:
            return GeventScheduler(job_defaults=_JOB_DEFAULTS)
        except Exception as e:
            logger.warning(f"Failed to initialize GeventScheduler ({e}); falling back to BackgroundScheduler")
    if BACKGROUND_SCHEDULER_AVAILABLE:
        return BackgroundScheduler(job_defaults=_JOB_DEFAULTS)
    logger.error("No APScheduler backend available")
    return None


def init_scheduler(app, get_db_connection, release_db_connection, force=False):
    """Initialize the single notification scheduler (idempotent if job already exists)."""
    global scheduler, scheduler_initialized
    if not force and not should_run_scheduler():
        scheduler_initialized = False
        return False

    try:
        if scheduler is None:
            scheduler = _create_scheduler()
            if scheduler is None:
                return False

        def notification_job_with_context():
            try:
                with app.app_context():
                    send_expiration_notifications(
                        manual_trigger=False,
                        get_db_connection=get_db_connection,
                        release_db_connection=release_db_connection,
                    )
            finally:
                _write_master_scheduler_status()

        if scheduler.get_job('notification_job') is None:
            scheduler.add_job(func=notification_job_with_context, trigger="interval", minutes=2, id='notification_job')
            if not scheduler.running:
                scheduler.start()

            def _shutdown_scheduler():
                _clear_master_scheduler_status()
                if scheduler is not None and scheduler.running:
                    scheduler.shutdown()

            atexit.register(_shutdown_scheduler)

        scheduler_initialized = True
        _write_master_scheduler_status()
        return True
    except Exception as e:
        logger.error(f"Failed to start scheduler: {e}")
        scheduler_initialized = False
        return False


def get_scheduler_status():
    """Get current scheduler status for admin diagnostics (including gunicorn master snapshot)."""
    scheduler_running, scheduler_jobs = _collect_local_scheduler_jobs()
    effective_initialized = scheduler_initialized
    scheduler_owner = 'current-process'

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
            'worker_id': os.environ.get('GUNICORN_WORKER_ID', 'unknown'),
            'worker_name': os.environ.get('GUNICORN_WORKER_PROCESS_NAME', 'unknown'),
            'worker_class': os.environ.get('GUNICORN_WORKER_CLASS', 'unknown'),
            'should_run_scheduler': should_run_scheduler(),
        },
        'environment_vars': {
            k: v for k, v in os.environ.items()
            if k.startswith('GUNICORN_') or k == 'WARRACKER_MEMORY_MODE'
        },
    }


def trigger_notifications_manually(get_db_connection, release_db_connection):
    """Manually trigger warranty expiration notifications."""
    try:
        send_expiration_notifications(
            manual_trigger=True,
            get_db_connection=get_db_connection,
            release_db_connection=release_db_connection,
        )
        return {'message': 'Notifications triggered successfully'}, 200
    except Exception as e:
        error_msg = f"Error triggering notifications: {e}"
        logger.error(error_msg)
        return {'message': 'Failed to trigger notifications', 'error': error_msg}, 500
