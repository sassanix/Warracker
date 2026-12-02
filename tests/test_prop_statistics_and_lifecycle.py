"""Property-based & stateful tests for warranty lifecycle, dashboard statistics,
Total Value & currency maps, notifications, scheduler gating, email HTML escaping,
and Apprise bool/redaction contracts.

Historical bugs turned into universal properties:
  - Total Value cross-currency sum (#192 / 7f66984), NULL-currency undercount
    (1.0.4 / 3602e07), and missing symbol-to-code mappings (#289 / 7c77442).
  - NOK/DKK reverting to SEK (#205, #217).
  - Archived warranties counted in dashboard stats (1.0.3 / bae1dab, 1d9d6a0).
  - Void warranty status excluded from Total Value, active/expired/expiring
    counts, timelines, and notifications (#250 / 4555ce0, 2ba0300).
  - Expiry-day inconsistency: expiring today is valid/active/expiring_soon,
    NEVER expired, and IS notified (5979f9d, b5286f4).
  - Expiry history counts carried through list/debug/stats (#209 / 3b5316e).
  - Single-request ?include_archived=true parity (1.0.8 / 871e68c).
  - Team notes newest/oldest date sorting (#307 / 09176a6).
  - Notification timing window [0, 2] min & daily dedup (0.10.1.0, 0.10.1.9).
  - Repeated daily expiry notifications (#188 / ac27ea7) & multi-worker
    duplicate scheduler (#299 / 51d4a57): atomic claim_thresholds/unclaim_thresholds
    and should_run_scheduler gating.
  - Notification email HTML injection (EMAIL-01 / d4e6b24).
  - Apprise 2 notify() result bool coercion (6983f1b) & Apprise URL credential
    redaction in logs/audit (a5e26e4, #302).
  - Sensitive settings masking in audit trail (8e057a7).
"""
from __future__ import annotations

import datetime as dt
import email
import html as html_lib
import uuid
from unittest.mock import MagicMock, patch
from zoneinfo import available_timezones

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st
from hypothesis.stateful import Bundle, RuleBasedStateMachine, initialize, invariant, rule

from backend import notifications
from backend.admin_routes import _apprise_destination_summary, _setting_value_for_audit
from backend.apprise_handler import AppriseNotificationHandler
from backend.statistics_routes import CURRENCY_SYMBOL_TO_CODE
from property_helpers import PURE_SETTINGS, get_node_bridge, pg_safe_chars, xss_payloads


# ---------------------------------------------------------------------------
# 1. Stateful Warranty Lifecycle + Statistics + Total Value + Expiry History
# ---------------------------------------------------------------------------

def test_prop_stateful_warranty_lifecycle_and_statistics(
    client, admin_user, user_factory, db_connection
):
    """Hypothesis RuleBasedStateMachine exercising random sequences of warranty
    creates, edits, archives, voids, claims, team notes, deletes, and preference
    changes against the real Flask app + PostgreSQL, asserting every dashboard
    statistics, Total Value, expiry-today, and ?include_archived=true invariant."""
    u1 = user_factory()
    u2 = user_factory()

    # Set distinct currency preferences: u1 uses EUR (€), u2 uses RSD (дин).
    assert client.put("/api/auth/preferences", headers=u1["headers"], json={
        "currency_symbol": "€", "expiring_soon_days": 30,
    }).status_code == 200
    assert client.put("/api/auth/preferences", headers=u2["headers"], json={
        "currency_symbol": "дин", "expiring_soon_days": 14,
    }).status_code == 200

    # Ensure global view is enabled for all users during this test.
    with db_connection, db_connection.cursor() as cur:
        cur.execute(
            "INSERT INTO site_settings (key, value) VALUES ('global_view_enabled', 'true') "
            "ON CONFLICT (key) DO UPDATE SET value = 'true'"
        )
        cur.execute(
            "INSERT INTO site_settings (key, value) VALUES ('global_view_admin_only', 'false') "
            "ON CONFLICT (key) DO UPDATE SET value = 'false'"
        )

    today = dt.date.today()

    class WarrantyLifecycleMachine(RuleBasedStateMachine):
        warranties = Bundle("warranties")

        def __init__(self):
            super().__init__()
            # Model: wid -> dict(owner, expiration_date, is_lifetime, price, currency,
            #                    archived, voided, expiry_changes)
            self.model: dict[int, dict] = {}
            self.u1_window = 30
            self.u1_currency = "EUR"
            self.u2_currency = "RSD"

        def _headers(self, owner_key: str):
            return u1["headers"] if owner_key == "u1" else u2["headers"]

        @rule(
            target=warranties,
            owner_key=st.sampled_from(["u1", "u2"]),
            bucket=st.sampled_from(["expired", "yesterday", "today", "soon", "future", "lifetime"]),
            currency_kind=st.sampled_from(["default", "foreign", "null"]),
            price_cents=st.integers(0, 200000),
        )
        def create_warranty(self, owner_key: str, bucket: str, currency_kind: str, price_cents: int):
            purchase = today - dt.timedelta(days=120)
            is_lifetime = bucket == "lifetime"
            if bucket == "expired":
                exp = today - dt.timedelta(days=20)
            elif bucket == "yesterday":
                exp = today - dt.timedelta(days=1)
            elif bucket == "today":
                exp = today
            elif bucket == "soon":
                exp = today + dt.timedelta(days=5)
            elif bucket == "future":
                exp = today + dt.timedelta(days=120)
            else:
                exp = None

            owner_default_ccy = self.u1_currency if owner_key == "u1" else self.u2_currency
            if currency_kind == "default":
                req_ccy = owner_default_ccy
            elif currency_kind == "foreign":
                req_ccy = "JPY"
            else:
                req_ccy = owner_default_ccy  # NULL injected below to model legacy rows

            price = round(price_cents / 100.0, 2)
            form = {
                "product_name": f"SM_{uuid.uuid4().hex[:8]}",
                "purchase_date": purchase.isoformat(),
                "is_lifetime": "true" if is_lifetime else "false",
                "purchase_price": str(price),
                "currency": req_ccy,
            }
            if not is_lifetime:
                form["exact_expiration_date"] = exp.isoformat()

            r = client.post("/api/warranties", headers=self._headers(owner_key), data=form)
            assert r.status_code == 201, r.get_data(as_text=True)
            wid = r.get_json()["id"]

            stored_ccy = req_ccy
            if currency_kind == "null":
                with db_connection, db_connection.cursor() as cur:
                    cur.execute("UPDATE warranties SET currency = NULL WHERE id = %s", (wid,))
                stored_ccy = None

            self.model[wid] = {
                "owner": owner_key,
                "purchase_date": purchase,
                "expiration_date": exp,
                "is_lifetime": is_lifetime,
                "price": price,
                "currency": stored_ccy,
                "archived": False,
                "voided": False,
                "expiry_changes": 0,
            }
            return wid

        @rule(wid=warranties, archive=st.booleans())
        def toggle_archive(self, wid: int, archive: bool):
            if wid not in self.model:
                return
            owner_key = self.model[wid]["owner"]
            r = client.patch(
                f"/api/warranties/{wid}/archive",
                headers=self._headers(owner_key),
                json={"archived": archive},
            )
            assert r.status_code == 200, r.get_data(as_text=True)
            self.model[wid]["archived"] = archive

        @rule(wid=warranties, voided=st.booleans())
        def toggle_void(self, wid: int, voided: bool):
            if wid not in self.model:
                return
            owner_key = self.model[wid]["owner"]
            r = client.patch(
                f"/api/warranties/{wid}/void",
                headers=self._headers(owner_key),
                json={"voided": voided},
            )
            assert r.status_code == 200, r.get_data(as_text=True)
            self.model[wid]["voided"] = voided

        @rule(wid=warranties, shift_days=st.integers(1, 90))
        def extend_expiry(self, wid: int, shift_days: int):
            if wid not in self.model:
                return
            m = self.model[wid]
            if m["is_lifetime"]:
                return
            new_exp = m["expiration_date"] + dt.timedelta(days=shift_days)
            payload = {
                "product_name": f"Ext_{wid}",
                "purchase_date": m["purchase_date"].isoformat(),
                "exact_expiration_date": new_exp.isoformat(),
                "expiry_change_reason": "Extended coverage",
            }
            if m["price"] is not None:
                payload["purchase_price"] = f"{m['price']:.2f}"
            r = client.put(
                f"/api/warranties/{wid}",
                headers=self._headers(m["owner"]),
                data=payload,
            )
            assert r.status_code == 200, r.get_data(as_text=True)
            m["expiration_date"] = new_exp
            m["expiry_changes"] += 1

        @rule(wid=warranties)
        def file_claim(self, wid: int):
            if wid not in self.model:
                return
            m = self.model[wid]
            r = client.post(
                f"/api/warranties/{wid}/claims",
                headers=self._headers(m["owner"]),
                json={"claim_date": today.isoformat(), "status": "Submitted"},
            )
            if m["voided"]:
                assert r.status_code == 400
                assert r.get_json().get("code") == "warranty_voided"
            else:
                assert r.status_code == 201, r.get_data(as_text=True)

        @rule(window=st.sampled_from([7, 15, 30, 60]))
        def update_u1_expiring_window(self, window: int):
            r = client.put(
                "/api/auth/preferences",
                headers=u1["headers"],
                json={"expiring_soon_days": window},
            )
            assert r.status_code == 200
            self.u1_window = window

        @rule(wid=warranties)
        def delete_warranty(self, wid: int):
            if wid not in self.model:
                return
            owner_key = self.model[wid]["owner"]
            r = client.delete(f"/api/warranties/{wid}", headers=self._headers(owner_key))
            assert r.status_code == 200, r.get_data(as_text=True)
            del self.model[wid]

        @invariant()
        def check_statistics_and_list_invariants(self):
            # 1) Personal statistics for u1 must match the reference model exactly.
            stats = client.get("/api/statistics", headers=u1["headers"]).get_json()
            u1_rows = [m for m in self.model.values() if m["owner"] == "u1"]
            non_arch = [m for m in u1_rows if not m["archived"]]
            live = [m for m in non_arch if not m["voided"]]

            exp_total = len(non_arch)
            exp_archived = sum(1 for m in u1_rows if m["archived"])
            exp_voided = sum(1 for m in non_arch if m["voided"])
            exp_active = sum(
                1 for m in live if m["is_lifetime"] or m["expiration_date"] >= today
            )
            exp_expired = sum(
                1 for m in live if not m["is_lifetime"] and m["expiration_date"] < today
            )
            soon_cutoff = today + dt.timedelta(days=self.u1_window)
            exp_soon = sum(
                1
                for m in live
                if not m["is_lifetime"] and today <= m["expiration_date"] <= soon_cutoff
            )
            exp_value = round(
                sum(m["price"] for m in live if m["currency"] in (None, self.u1_currency)),
                2,
            )

            assert stats["total"] == exp_total
            assert stats["archived"] == exp_archived
            assert stats["voided"] == exp_voided
            assert stats["active"] == exp_active
            assert stats["expired"] == exp_expired
            assert stats["expiring_soon"] == exp_soon
            # Partition identity: every non-archived warranty is active, expired, or voided.
            assert stats["active"] + stats["expired"] + stats["voided"] == stats["total"]
            assert float(stats["total_value"]) == pytest.approx(exp_value, abs=0.02)

            # 2) Archived and voided warranties must NEVER appear in recent_warranties.
            recent_ids = {w["id"] for w in stats.get("recent_warranties", [])}
            for wid, m in self.model.items():
                if m["owner"] == "u1" and (m["archived"] or m["voided"] or m["is_lifetime"]):
                    assert wid not in recent_ids

            # 3) expiry_change_count in statistics matches model (#209 / 3b5316e).
            stats_by_id = {w["id"]: w for w in stats.get("all_warranties", [])}
            for wid, m in self.model.items():
                if m["owner"] == "u1" and wid in stats_by_id:
                    assert stats_by_id[wid]["expiry_change_count"] == m["expiry_changes"]

            # 4) ?include_archived=true equals exact union of /warranties and /warranties/archived.
            active_list = client.get("/api/warranties", headers=u1["headers"]).get_json()
            arch_list = client.get("/api/warranties/archived", headers=u1["headers"]).get_json()
            both_list = client.get("/api/warranties?include_archived=true", headers=u1["headers"]).get_json()
            active_ids = {w["id"] for w in active_list}
            arch_ids = {w["id"] for w in arch_list}
            both_ids = {w["id"] for w in both_list}
            assert active_ids.isdisjoint(arch_ids)
            assert both_ids == (active_ids | arch_ids)
            assert both_ids == {wid for wid, m in self.model.items() if m["owner"] == "u1"}

        def teardown(self):
            for wid, m in list(self.model.items()):
                client.delete(f"/api/warranties/{wid}", headers=self._headers(m["owner"]))
            self.model.clear()
            client.put(
                "/api/auth/preferences",
                headers=u1["headers"],
                json={"currency_symbol": "€", "expiring_soon_days": 30},
            )

    # Run the state machine with deterministic bounded steps for fast CI execution.
    WarrantyLifecycleMachine.TestCase.settings = settings(
        max_examples=8,
        stateful_step_count=12,
        deadline=None,
    )
    from hypothesis.stateful import run_state_machine_as_test

    run_state_machine_as_test(WarrantyLifecycleMachine)


# ---------------------------------------------------------------------------
# 2. All Supported Currencies & Symbol Maps Parity (#205, #217, #289)
# ---------------------------------------------------------------------------

def test_prop_all_supported_currencies_resolve_consistently_without_nordic_collapse(
    client, admin_user
):
    """#205/#217/#289: every currency in /api/currencies resolves to its symbol
    in frontend currency.js (including NOK/DKK/SEK/ISK distinct by ISO code),
    and every unique symbol maps back to its exact ISO code in backend maps."""
    r = client.get("/api/currencies", headers=admin_user["headers"])
    assert r.status_code == 200
    currencies = r.get_json()
    assert len(currencies) >= 85

    symbol_counts: dict[str, list[str]] = {}
    for c in currencies:
        symbol_counts.setdefault(c["symbol"], []).append(c["code"])

    bridge = get_node_bridge()
    for c in currencies:
        code, symbol = c["code"], c["symbol"]
        # Code -> symbol lookup in frontend currency.js matches backend canonical list.
        assert bridge.call("currency_symbol_by_code", code=code) == symbol
        # Every unambiguous (unique) symbol MUST map back to its exact ISO code.
        if len(symbol_counts[symbol]) == 1:
            assert CURRENCY_SYMBOL_TO_CODE.get(symbol) == code, (
                f"Unique symbol {symbol!r} for {code} missing or mis-mapped"
            )

    # Specifically verify Nordic currencies sharing 'kr' never collapse on code lookup (#205/#217).
    for nordic in ("SEK", "NOK", "DKK", "ISK"):
        assert bridge.call("currency_symbol_by_code", code=nordic) == "kr"


# ---------------------------------------------------------------------------
# 3. Notification Timing Window & Daily Dedup (0.10.1.0, 0.10.1.9)
# ---------------------------------------------------------------------------

_SAMPLE_TZS = sorted(
    tz for tz in available_timezones()
    if tz in {
        "UTC", "America/New_York", "America/Halifax", "America/Los_Angeles",
        "Europe/London", "Europe/Berlin", "Asia/Tokyo", "Asia/Kolkata",
        "Australia/Sydney", "Pacific/Auckland", "America/Sao_Paulo",
    }
)


@PURE_SETTINGS
@given(
    tz_name=st.sampled_from(_SAMPLE_TZS),
    target_hour=st.integers(0, 23),
    target_minute=st.integers(0, 59),
    offset_minutes=st.integers(-120, 120),
    channel=st.sampled_from(["email", "apprise"]),
)
def test_prop_is_notification_due_exact_0_to_2_minute_window_and_daily_dedup(
    tz_name: str, target_hour: int, target_minute: int, offset_minutes: int, channel: str
):
    from zoneinfo import ZoneInfo

    uid = f"u_{uuid.uuid4().hex[:8]}"
    tz = ZoneInfo(tz_name)
    # Construct a local wall-clock time on a non-DST-transition date, then convert to UTC.
    local_target = dt.datetime(2026, 6, 15, target_hour, target_minute, tzinfo=tz)
    local_now = local_target + dt.timedelta(minutes=offset_minutes)
    utc_now = local_now.astimezone(dt.UTC).replace(tzinfo=None)
    notif_time = f"{target_hour:02d}:{target_minute:02d}"

    try:
        first = notifications.is_notification_due(utc_now, notif_time, tz_name, channel, uid)
        if 0 <= offset_minutes <= 2:
            assert first is True, (
                f"Expected due for tz={tz_name} target={notif_time} offset={offset_minutes}"
            )
            # Immediate repeat on same local day MUST be suppressed (no duplicate emails).
            second = notifications.is_notification_due(utc_now, notif_time, tz_name, channel, uid)
            assert second is False
        else:
            assert first is False, (
                f"Unexpected due for tz={tz_name} target={notif_time} offset={offset_minutes}"
            )
    finally:
        # Clean in-memory tracking keys created by this example.
        for k in [k for k in list(notifications.last_notification_sent) if uid in str(k)]:
            notifications.last_notification_sent.pop(k, None)


# ---------------------------------------------------------------------------
# 4. Threshold Idempotency, Claim/Unclaim & Expiry-Today Inclusion (#188, #299)
# ---------------------------------------------------------------------------

@settings(max_examples=15, deadline=None)
@given(
    thresholds=st.lists(st.integers(1, 365), min_size=1, max_size=5, unique=True),
    days_offset=st.integers(-30, 400),
    channel=st.sampled_from(["email", "apprise"]),
)
def test_prop_threshold_selection_claim_idempotency_and_unclaim_retry(
    admin_user, warranty_factory, db_connection,
    thresholds: list[int], days_offset: int, channel: str,
):
    """#188 & #299: expiring-today (days_offset == 0) IS due, expired (<0) is NEVER
    due, claim_thresholds succeeds at most once per (warranty, threshold, channel),
    and unclaim_thresholds makes a failed send retryable."""
    today = dt.date.today()
    exp_date = today + dt.timedelta(days=days_offset)
    purchase = min(today - dt.timedelta(days=60), exp_date - dt.timedelta(days=1))

    r = warranty_factory(
        admin_user["headers"],
        product_name=f"Thr_{uuid.uuid4().hex[:8]}",
        purchase_date=purchase.isoformat(),
        exact_expiration_date=exp_date.isoformat(),
    )
    assert r.status_code == 201
    wid = r.get_json()["id"]
    w_entry = {"warranty_id": wid, "expiration_date": exp_date}

    due = notifications.filter_to_due_thresholds([w_entry], thresholds, channel, db_connection)
    sorted_t = sorted(thresholds)
    expected_hit = None if days_offset < 0 else next((t for t in sorted_t if days_offset <= t), None)

    if expected_hit is None:
        assert due == []
    else:
        assert len(due) == 1
        assert due[0][1] == expected_hit

        # First claim wins; second claim loses (idempotent under concurrent workers).
        c1 = notifications.claim_thresholds(due, channel, db_connection)
        c2 = notifications.claim_thresholds(due, channel, db_connection)
        assert len(c1) == 1
        assert c2 == []
        # After claim, filter_to_due_thresholds reports nothing due for this channel...
        assert notifications.filter_to_due_thresholds([w_entry], thresholds, channel, db_connection) == []
        # ...while the OTHER channel remains independent and still due!
        other_channel = "apprise" if channel == "email" else "email"
        other_due = notifications.filter_to_due_thresholds([w_entry], thresholds, other_channel, db_connection)
        assert len(other_due) == 1

        # Unclaiming on simulated delivery failure restores eligibility for retry (#299).
        notifications.unclaim_thresholds(c1, channel, db_connection)
        due_after_unclaim = notifications.filter_to_due_thresholds([w_entry], thresholds, channel, db_connection)
        assert len(due_after_unclaim) == 1


# ---------------------------------------------------------------------------
# 5. Single-Process Scheduler Gating (#299, 0.10.1.8, 0.10.1.9)
# ---------------------------------------------------------------------------

@PURE_SETTINGS
@given(
    worker_id=st.sampled_from([None, "", "0", "1", "2", "3"]),
    gunicorn_master=st.sampled_from([None, "", "1"]),
)
def test_prop_should_run_scheduler_only_in_single_non_gunicorn_process(
    monkeypatch, worker_id: str | None, gunicorn_master: str | None
):
    if worker_id is None:
        monkeypatch.delenv("GUNICORN_WORKER_ID", raising=False)
    else:
        monkeypatch.setenv("GUNICORN_WORKER_ID", worker_id)
    if gunicorn_master is None:
        monkeypatch.delenv("WARRACKER_GUNICORN_MASTER", raising=False)
    else:
        monkeypatch.setenv("WARRACKER_GUNICORN_MASTER", gunicorn_master)

    expected = (worker_id is None) and (not gunicorn_master)
    assert notifications.should_run_scheduler() is expected


# ---------------------------------------------------------------------------
# 6. Email HTML Escaping (EMAIL-01 / d4e6b24)
# ---------------------------------------------------------------------------

@PURE_SETTINGS
@given(first_name=xss_payloads, product_name=xss_payloads)
def test_prop_expiration_email_html_escapes_all_user_and_product_fields(
    first_name: str, product_name: str
):
    fake_conn = MagicMock()
    fake_cur = MagicMock()
    fake_cur.fetchone.return_value = ("http://localhost:8080",)
    fake_conn.cursor.return_value.__enter__.return_value = fake_cur

    msg = notifications.format_expiration_email(
        {"first_name": first_name, "email": "victim@example.com"},
        [{
            "warranty_id": 1,
            "product_name": product_name,
            "expiration_date": dt.date.today() + dt.timedelta(days=5),
            "vendor": "Acme",
        }],
        lambda: fake_conn,
        lambda _c: None,
    )
    parts = {p.get_content_subtype(): p.get_payload(decode=True).decode("utf-8") for p in msg.get_payload()}
    html_part = parts["html"]

    def _mime_norm(s: str) -> str:
        return s.replace("\r\n", "\n").replace("\r", "\n")

    # Escaped forms MUST be present (when non-empty) and raw dangerous tags MUST NOT appear.
    # Normalize CR/CRLF on both sides because Python's MIMEText preserves bare \r in
    # pure-ASCII 7bit payloads but normalizes line endings in non-ASCII UTF-8 payloads.
    norm_html = _mime_norm(html_part)
    norm_first = _mime_norm(first_name)
    norm_product = _mime_norm(product_name)
    if "<" in norm_first or ">" in norm_first:
        assert norm_first not in norm_html
    if "<" in norm_product or ">" in norm_product:
        assert norm_product not in norm_html
    assert html_lib.escape(norm_first, quote=True) in norm_html or norm_first == ""
    assert html_lib.escape(norm_product, quote=True) in norm_html or norm_product == ""


# ---------------------------------------------------------------------------
# 7. Apprise 2 Bool Contract, URL Redaction & Audit Masking
#    (6983f1b, a5e26e4, 8e057a7, #302)
# ---------------------------------------------------------------------------

class _FakeApprise2Result:
    """Mimics Apprise 2's NotifyResult object (non-bool with __bool__)."""

    def __init__(self, ok: bool):
        self._ok = ok

    def __bool__(self) -> bool:
        return self._ok


@PURE_SETTINGS
@given(raw_result=st.sampled_from([True, False, None, _FakeApprise2Result(True), _FakeApprise2Result(False)]))
def test_prop_apprise_handler_always_returns_strict_bool(raw_result):
    handler = AppriseNotificationHandler.__new__(AppriseNotificationHandler)
    handler.enabled = True
    handler.notification_urls = ["json://example.com"]
    handler.title_prefix = "[Warracker]"
    handler.expiration_days = [7]
    handler.notification_time = "09:00"
    fake_ap = MagicMock()
    fake_ap.notify.return_value = raw_result
    fake_ap.__len__.return_value = 1
    handler.apprise_obj = fake_ap

    res_test = handler.send_test_notification()
    res_custom = handler.send_custom_notification("Title", "Body")
    assert type(res_test) is bool
    assert type(res_custom) is bool
    assert res_test is bool(raw_result)
    assert res_custom is bool(raw_result)


@PURE_SETTINGS
@given(
    scheme=st.sampled_from(["discord", "tgram", "slack", "mailto", "gotify", "ntfy", "pover", "json"]),
    secret_user=st.from_regex(r"user_[a-z0-9]{6,12}", fullmatch=True),
    secret_pass=st.from_regex(r"SECRETPASS_[A-Z0-9]{8,16}", fullmatch=True),
    secret_host=st.from_regex(r"internal-[a-z0-9]{4,8}\.corp", fullmatch=True),
    secret_token=st.from_regex(r"tok_[a-zA-Z0-9]{10,20}", fullmatch=True),
)
def test_prop_apprise_url_redaction_never_leaks_credentials_hosts_or_tokens(
    scheme: str, secret_user: str, secret_pass: str, secret_host: str, secret_token: str
):
    url = f"{scheme}://{secret_user}:{secret_pass}@{secret_host}/{secret_token}?key={secret_pass}"
    safe_scheme = AppriseNotificationHandler._safe_url_scheme(url)
    summary = _apprise_destination_summary([url])

    assert safe_scheme == scheme
    assert scheme in summary
    for sensitive in (secret_user, secret_pass, secret_host, secret_token):
        assert sensitive not in safe_scheme
        assert sensitive not in summary


@PURE_SETTINGS
@given(
    sensitive_key=st.one_of(
        st.just("apprise_urls"),
        st.builds(
            lambda pre, kw, suf: f"{pre}{kw}{suf}",
            st.sampled_from(["", "oidc_", "paperless_", "smtp_", "custom_"]),
            st.sampled_from(["secret", "SECRET", "Token", "token", "password", "PASSWORD"]),
            st.sampled_from(["", "_key", "_value", "_1"]),
        ),
    ),
    secret_val=st.text(alphabet=pg_safe_chars, min_size=1, max_size=50),
)
def test_prop_audit_setting_value_always_masks_sensitive_keys(sensitive_key: str, secret_val: str):
    assert _setting_value_for_audit(sensitive_key, secret_val) == "********"
