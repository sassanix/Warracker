"""Apprise notification handler for warranty expirations and custom alerts.

Apprise 2 returns an AppriseResult from notify(); every notify() result below is
coerced with bool() so handler methods preserve their bool contract (#256).
"""
from datetime import datetime, timedelta
import logging
import os
from typing import Dict, List, Optional
from urllib.parse import urlparse

from .db_handler import get_expiring_warranties, get_site_setting, get_site_settings
from .utils import validate_apprise_url_safe

logger = logging.getLogger(__name__)

APPRISE_AVAILABLE = False
apprise = None
try:
    import apprise
    APPRISE_AVAILABLE = True
except Exception as e:
    logger.warning(f"Failed to import apprise ({e}); Apprise notifications will be disabled")

_CONFIG_SPEC = (
    ('apprise_enabled', 'APPRISE_ENABLED', 'false'),
    ('apprise_urls', 'APPRISE_URLS', ''),
    ('apprise_expiration_days', 'APPRISE_EXPIRATION_DAYS', '7,30'),
    ('apprise_notification_time', 'APPRISE_NOTIFICATION_TIME', '09:00'),
    ('apprise_title_prefix', 'APPRISE_TITLE_PREFIX', '[Warracker]'),
)


class AppriseNotificationHandler:
    def __init__(self):
        self.apprise_obj = None
        self.enabled = False
        self.notification_urls: List[str] = []
        self.expiration_days: List[int] = [7, 30]
        self.notification_time = "09:00"
        self.title_prefix = "[Warracker]"
        self._last_config_version: Optional[str] = None

        if APPRISE_AVAILABLE:
            try:
                self._load_configuration()
            except Exception as e:
                logger.error(f"Failed to initialize Apprise notification handler: {e}")
                self.enabled = False
        else:
            logger.warning("Apprise not available - notifications disabled")

    def _ensure_config_current(self):
        """Reload process-local Apprise configuration if another worker bumped apprise_config_version."""
        if not APPRISE_AVAILABLE or not hasattr(self, '_last_config_version'):
            return
        try:
            db_version = get_site_setting('apprise_config_version', '')
        except Exception:
            return
        if db_version and db_version != self._last_config_version:
            self._load_configuration()

    def _load_configuration(self):
        """Load Apprise configuration with precedence: Environment > DB > Default."""
        if not APPRISE_AVAILABLE:
            return
        try:
            env_vals = {db_key: os.getenv(env_var) for db_key, env_var, _ in _CONFIG_SPEC}
            defaults = {db_key: default for db_key, _, default in _CONFIG_SPEC}
            needed = [k for k, v in env_vals.items() if v is None]
            fetch_keys = list(needed) + ['apprise_config_version']
            db_vals = get_site_settings(fetch_keys, defaults)
            if db_vals.get('apprise_config_version'):
                self._last_config_version = db_vals['apprise_config_version']
            resolved = {
                db_key: (env_vals[db_key] if env_vals[db_key] is not None else db_vals.get(db_key, default))
                for db_key, _, default in _CONFIG_SPEC
            }

            self.enabled = resolved['apprise_enabled'].lower() == 'true'
            self.notification_urls = [u.strip() for u in resolved['apprise_urls'].split(',') if u.strip()]
            try:
                days_str = resolved['apprise_expiration_days']
                if days_str:
                    self.expiration_days = [int(d.strip()) for d in days_str.split(',') if d.strip()]
            except ValueError:
                logger.warning(f"Invalid expiration days format: {resolved['apprise_expiration_days']}, using defaults")
                self.expiration_days = [7, 30]
            self.notification_time = resolved['apprise_notification_time']
            self.title_prefix = resolved['apprise_title_prefix']

            if self.enabled and self.notification_urls:
                self._initialize_apprise()
            else:
                self.apprise_obj = None

            logger.info(f"Apprise config loaded: enabled={self.enabled}, urls={len(self.notification_urls)}")
        except Exception as e:
            logger.error(f"Error loading Apprise configuration: {e}")
            self.enabled = False

    def _initialize_apprise(self):
        if not APPRISE_AVAILABLE:
            return
        try:
            self.apprise_obj = apprise.Apprise()
            for url in self.notification_urls:
                if url:
                    scheme = self._safe_url_scheme(url)
                    try:
                        validate_apprise_url_safe(url)
                    except ValueError as err:
                        logger.warning(f"Skipping blocked Apprise URL (scheme: {scheme}): {err}")
                        continue
                    if self.apprise_obj.add(url):
                        logger.info(f"Added Apprise URL (scheme: {scheme})")
                    else:
                        logger.error(f"Failed to add Apprise URL (scheme: {scheme})")
            if len(self.apprise_obj) == 0:
                logger.warning("No valid Apprise URLs configured")
                self.enabled = False
        except Exception as e:
            logger.error(f"Error initializing Apprise: {e}")
            self.enabled = False

    @staticmethod
    def _safe_url_scheme(url: str) -> str:
        """Extract only the scheme from an Apprise URL so credentials are never logged."""
        try:
            return urlparse(str(url)).scheme or 'unknown'
        except Exception:
            return 'unknown'

    def is_available(self) -> bool:
        return APPRISE_AVAILABLE and self.enabled and self.apprise_obj is not None

    def get_status(self) -> Dict:
        self._ensure_config_current()
        if not APPRISE_AVAILABLE:
            return {
                "available": False,
                "error": "Apprise library not installed or import failed",
                "urls_configured": 0,
                "enabled": False,
            }
        return {
            "available": True,
            "enabled": self.enabled,
            "urls_configured": len(self.notification_urls),
            "apprise_object_ready": self.apprise_obj is not None,
            "notification_time": self.notification_time,
            "expiration_days": self.expiration_days,
        }

    def reload_configuration(self):
        if APPRISE_AVAILABLE:
            self._load_configuration()

    def send_test_notification(self, test_url: Optional[str] = None) -> bool:
        if not APPRISE_AVAILABLE:
            return False
        self._ensure_config_current()
        title = f"{self.title_prefix} Test Notification"
        body = "This is a test notification from Warracker to verify your Apprise configuration is working correctly."
        try:
            if test_url:
                validate_apprise_url_safe(test_url)
                target = apprise.Apprise()
                if not target.add(test_url):
                    logger.error(f"Failed to add test Apprise URL (scheme: {self._safe_url_scheme(test_url)})")
                    return False
                return bool(target.notify(title=title, body=body))
            if self.enabled and self.apprise_obj:
                return bool(self.apprise_obj.notify(title=title, body=body))
            return False
        except Exception as e:
            logger.error(f"Error sending test notification: {e}")
            return False

    def send_expiration_notifications(self, eligible_user_ids: Optional[List[int]] = None) -> Dict[str, int]:
        """Send notifications for warranties expiring within configured day thresholds."""
        self._ensure_config_current()
        if not self.is_available():
            return {"sent": 0, "errors": 0}

        results = {"sent": 0, "errors": 0}
        try:
            eligible_set = set(eligible_user_ids) if eligible_user_ids is not None else None
            if self.expiration_days:
                today = datetime.now().date()
                all_expiring = get_expiring_warranties(max(self.expiration_days))
                if eligible_set is not None:
                    all_expiring = [w for w in all_expiring if w.get('user_id') in eligible_set]
                for days in self.expiration_days:
                    cutoff_iso = (today + timedelta(days=days)).isoformat()
                    batch = [w for w in all_expiring if w.get('expiration_date') and w['expiration_date'] <= cutoff_iso]
                    if batch:
                        if self._send_expiration_batch(batch, days):
                            results["sent"] += 1
                        else:
                            results["errors"] += 1
        except Exception as e:
            logger.error(f"Error in send_expiration_notifications: {e}")
            results["errors"] += 1
        return results

    def _send_expiration_batch(self, warranties: List[Dict], days: int) -> bool:
        """Send notification for a batch of warranties expiring in `days` days."""
        if not self.is_available():
            return False
        try:
            if days == 1:
                title = f"{self.title_prefix} Warranties Expiring Tomorrow!"
                urgency = "🚨 URGENT: "
            elif days <= 7:
                title = f"{self.title_prefix} Warranties Expiring in {days} Days"
                urgency = "⚠️ IMPORTANT: "
            else:
                title = f"{self.title_prefix} Warranties Expiring in {days} Days"
                urgency = "📅 REMINDER: "

            body_lines = [f"{urgency}You have {len(warranties)} warranty(ies) expiring in {days} day(s):", ""]
            for warranty in warranties[:10]:
                expiry = warranty.get('expiration_date', 'Unknown')
                if isinstance(expiry, str):
                    try:
                        expiry = datetime.fromisoformat(expiry.replace('Z', '+00:00')).strftime('%Y-%m-%d')
                    except Exception:
                        pass
                body_lines.append(f"• {warranty.get('product_name', 'Unknown Product')} (expires: {expiry})")

            if len(warranties) > 10:
                body_lines.append(f"... and {len(warranties) - 10} more")

            body_lines.extend([
                "",
                "Please review your warranties and take necessary action.",
                "",
                "Visit your Warracker dashboard to view details and manage your warranties.",
            ])
            return bool(self.apprise_obj.notify(title=title, body="\n".join(body_lines)))
        except Exception as e:
            logger.error(f"Error sending expiration batch notification: {e}")
            return False

    def send_custom_notification(self, title: str, message: str, urls: Optional[List[str]] = None) -> bool:
        if not APPRISE_AVAILABLE:
            return False
        self._ensure_config_current()
        full_title = f"{self.title_prefix} {title}"
        try:
            if urls:
                target = apprise.Apprise()
                for url in urls:
                    validate_apprise_url_safe(url)
                    target.add(url)
                if len(target) == 0:
                    return False
                return bool(target.notify(title=full_title, body=message))
            if self.is_available():
                return bool(self.apprise_obj.notify(title=full_title, body=message))
            return False
        except Exception as e:
            logger.error(f"Error sending custom notification: {e}")
            return False

    def validate_url(self, url: str) -> bool:
        if not APPRISE_AVAILABLE:
            return False
        try:
            validate_apprise_url_safe(url)
            return apprise.Apprise().add(url)
        except Exception as e:
            logger.error(f"Error validating URL: {e}")
            return False

    def get_supported_services(self) -> List[str]:
        if not APPRISE_AVAILABLE:
            return []
        return [
            "Discord", "Slack", "Microsoft Teams", "Telegram", "Signal",
            "Email (SMTP)", "Gmail", "Outlook", "Yahoo Mail",
            "Pushover", "Pushbullet", "Gotify", "ntfy",
            "AWS SNS", "Twilio", "SMS", "WhatsApp",
            "Matrix", "Rocket.Chat", "Mattermost",
            "And 60+ more services...",
        ]

    def _send_grouped_expirations(self, warranties: List[Dict]) -> bool:
        """Group warranties by days-until-expiry and send one batch per day group."""
        if not self.is_available() or not warranties:
            return False
        try:
            today = datetime.now().date()
            by_days: Dict[int, List[Dict]] = {}
            for w in warranties:
                expiry = w.get('expiration_date')
                if not expiry:
                    continue
                try:
                    parsed = datetime.fromisoformat(expiry.replace('Z', '+00:00')) if isinstance(expiry, str) else expiry
                    days = (parsed.date() - today).days
                except Exception as e:
                    logger.warning(f"Error parsing expiration date {expiry}: {e}")
                    days = 365
                by_days.setdefault(days, []).append(w)

            success = True
            for days, day_warranties in by_days.items():
                if not self._send_expiration_batch(day_warranties, days):
                    success = False
            return success
        except Exception as e:
            logger.error(f"Error sending grouped expiration notification: {e}")
            return False

    def send_global_expiration_notification(self, warranties: List[Dict]) -> bool:
        """Send consolidated notifications grouped by days until expiration."""
        return self._send_grouped_expirations(warranties)

    def send_individual_expiration_notification(
        self, user_id: int, warranties: List[Dict], get_db_connection, release_db_connection
    ) -> bool:
        """Send per-user expiration notifications grouped by days until expiration."""
        return self._send_grouped_expirations(warranties)


apprise_handler = AppriseNotificationHandler()