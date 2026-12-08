# Warracker test suite

API tests for the Flask backend, run with pytest. The suite boots the
real application against a dedicated PostgreSQL database that is
dropped and recreated on every run, with the production migrations
applied. The only fake is Paperless-ngx (`mock_paperless.py`).

## Running locally

You need a PostgreSQL server and a role that can create databases
(the suite creates and drops its own database).

```bash
pip install -r backend/requirements.txt
pip install pytest hypothesis

DB_HOST=127.0.0.1 DB_PORT=5432 \
DB_NAME=warranty_test_suite \
DB_USER=warranty_user DB_PASSWORD=<your-dev-password> \
python -m pytest
```

To run only the property-based suite (or run it with a deeper fuzzing budget):

```bash
python -m pytest tests/test_prop_*.py
HYPOTHESIS_PROFILE=deep python -m pytest tests/test_prop_*.py
```

Environment variables (defaults in `conftest.py`): `DB_HOST`,
`DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `HYPOTHESIS_PROFILE`
(`default`, `ci`, or `deep`). `SECRET_KEY` and `UPLOAD_FOLDER` are set
to throwaway test values automatically.

CI runs the same suite on every pull request
(`.github/workflows/tests.yml`).

## What's covered

- `test_smoke.py` — health endpoint, auth required, login, warranty
  create/read/update/delete.
- `test_validation_and_stats.py` — product-name length limit,
  expiration-before-purchase rejection (create and update),
  statistics bucket boundaries (expiring today is not expired),
  claim status validation, CSV import tag splitting, serial-number
  and tag-name limits, whitespace-only product name, passwords over
  72 characters rejected with a 400, claim-document file-type check,
  and the JSON 413 for oversized uploads (the suite caps uploads at
  1 MB via `MAX_UPLOAD_MB` so this stays fast).
- `test_file_access.py` — local file authorization (the
  GHSA-w3rm-8qhv-w3f5 IDOR surface): owner and admin get everything;
  other users get the global-view-shared types (photo, invoice,
  manual) but never "other documents" or claim documents; missing
  files return a JSON 404.
- `test_db_credentials_required.py` — required `DB_USER`/`DB_PASSWORD`
  (or `DATABASE_URL` with credentials) with zero built-in defaults (#221),
  optional paired `DB_ADMIN_USER`/`DB_ADMIN_PASSWORD`, and end-to-end
  `apply_migrations.py`, `fix_permissions.py`, and `Docker/entrypoint.sh`
  checks.
- `test_warranty_lifecycle_and_global_view.py` — archive/unarchive,
  void/unvoid, cross-user ownership boundaries (stranger vs admin),
  global view visibility modes (`global`, `global/archived`,
  `global-view-status`), `admin/warranties`, `timezones`, and `locales`.
- `test_warranty_expiry_history.py` — expiration date and lifetime
  change history (#209): recording transitions on edit with optional
  reason, length validation, `expiry_change_count` across list/debug/
  statistics endpoints, global-view access control, cascade/nullability,
  and XSS-safe DOM rendering.
- `test_claims_crud_and_access.py` — full claim CRUD lifecycle,
  `claim_status_summary` transitions, claim document upload/delete disk
  cleanup, and cross-user claim/document privacy under global view.
- `test_tags_crud.py` — tag create/update/delete validation, per-user
  uniqueness, non-owner 403 enforcement, and warranty-tag routes.
- `test_user_account_and_preferences.py` — user preferences validation
  and persistence, language preference, registration gate, self account
  deletion, admin user deletion protections, and audit trail.
- `test_frontend_and_locales.py` — `node --check` syntax checks across
  all frontend JS files and inline HTML scripts, pure JS date/currency
  helper tests, locale JSON completeness vs `SUPPORTED_LANGUAGES`, and
  frontend version-string lockstep.
- `docker_smoke_test.sh` — end-to-end container smoke tests run in
  `.github/workflows/docker-build.yml`: Compose config validation,
  default 4-var stack boot with gevent workers, nginx security headers
  and `Server` banner check, API CRUD + persisted `SECRET_KEY` across
  container recreation, `DATABASE_URL`-only boot, `DISABLE_NGINX=true`
  mode, and fail-closed missing/partial DB credential checks.
- `test_notifications.py` — notification selection: the expiring-soon
  query includes in-window warranties and excludes expired, lifetime,
  archived and voided ones, and honors each user's own
  expiring_soon_days preference.
- `test_migration_upgrade.py` — upgrade path: a database built with
  the pre-1.0.4 migration set (000-051) upgrades to the current
  schema with its data intact.
- `test_photo_url.py` — product photo by URL (#207): the server
  downloads the image once and stores it like an upload; redirects are
  followed, non-images are rejected, an uploaded file wins over a URL,
  and the SSRF guard rejects non-public hosts.
- `test_oidc_admin_group.py` — the OIDC callback reads the admin group
  from `oidc_admin_group` (the key the Settings page saves) for new and
  existing users, `OIDC_ADMIN_GROUP` still wins, and migration 058
  moves an `admin_oidc_group` value there and drops that key.
- `test_statistics.py` — void status drops a warranty out of Total
  Value and the active counts and into the voided count (#250);
  Total Value counts no-currency and NULL-currency rows as the
  user's currency and excludes foreign-currency rows (#192).
- `test_paperless_security.py` — the Paperless-ngx access-control
  battery from GHSA-fv62-3hrm-gf83 / GHSA-3h89-rqfj-5674: cross-user
  search/download/link blocking, claim-document privacy, first-linker
  ownership, admin access, global-view rules (viewing shared,
  linking never).
- `test_oidc_env_overrides.py` — OIDC settings set by environment
  variables (#314): the settings GET lists the overridden keys, their
  variable names and the values they apply, never the client secret;
  the settings PUT ignores and reports them, keeping the stored values.
- `test_backup_export.py` — Backup ZIP export and import (#182):
  owner-scoped export of CSV, local documents, claims, and `manifest.json`;
  high-precision and `$0` price preservation; archived/voided/URL/tag
  round-trips with bounded filenames and non-ASCII extension retention;
  Zip Slip, duplicate-member, corrupt-CRC, manifest amplification, and
  spoofed-size budget enforcement; Paperless link ownership checks;
  `SAVEPOINT` rollback isolation; and locale translation coverage across
  all 20 languages.
- `test_single_warranty_export.py` — single-warranty PDF, Excel, CSV,
  ZIP, QR code, and `?warranty=<id>` deep links (#152): ReportLab XML
  escaping, Excel formula neutralization and illegal-char stripping,
  portrait/EXIF photo scaling, single `Status` row parity, Global View
  privacy redaction (`other_document`, claims, and claim documents
  withheld from non-owners), non-localhost base URL preference, and
  `auth-redirect.js` deep-link preservation across login.
- `test_invoice_ocr.py` — invoice OCR scan-to-prefill parsing and API
  endpoints (`/api/warranties/ocr/status`, `/api/warranties/ocr/invoice`):
  US/EU date & comma-decimal currency parsing, labelled date preference,
  product-name retention for card/tip items, Subtotal vs Total under
  discounts, multi-serial extraction, strict extension/corrupt-image
  rejection, non-ASCII PDF `pdftoppm` routing, and real Tesseract + EXIF
  orientation end-to-end verification.
- `test_import_merge.py` — interactive CSV and Backup ZIP duplicate
  detection and merging (#179): `POST /api/warranties/import/preview`
  read-only existing/intra-file conflict detection, `keep_existing` /
  `overwrite` / per-field `merge` / `keep_both` resolutions, atomic
  `warranty_coverage` expiry history logging, Backup ZIP selective merge
  and claim deduplication, cross-user IDOR rejection, Node.js verification
  of frontend merge helpers, and 20-locale translation coverage.
- `property_helpers.py` — shared Hypothesis profiles (`default`, `ci`,
  `deep`), adversarial strategies (dates, Unicode whitespace, XSS
  payloads, CSV formulas, IPv4/IPv6 SSRF wrappers, multi-byte >72-byte
  passwords), and `NodePropertyBridge` (a persistent Node.js RPC worker
  that runs real shipped frontend JS modules directly under Hypothesis).
- `test_prop_validation_and_dates.py` — Hypothesis properties for
  unambiguous date parsing (CSV-04), 72-byte UTF-8 bcrypt limits, URL
  scheme validation, pure-Python `_add_warranty_duration` vs
  `relativedelta` equivalence, expiry-before-purchase rejection,
  whitespace/length limits, per-user tag isolation, claims optional
  fields & void blocking, expiry history transitions, currency
  preservation on edit, and team notes sorting/permissions.
- `test_prop_ssrf_and_files.py` — Hypothesis properties for IPv4/IPv6
  SSRF translation wrappers (IPv4-mapped, NAT64 RFC 6052/8215, SIIT,
  6to4, Teredo), single-lookup DNS pinning & dual-stack IPv4 preference
  (GHSA-7rwc-pg49-r48w), magic-byte image sniffing, upload path/symlink
  containment, MIME/CSP/CRLF safe serving headers, exhaustive file
  authorization lattice across `/api/files/uploads/` and
  `/api/secure-file/` (GHSA-w3rm-8qhv-w3f5), reference-counted deletion,
  JSON 413 handling, and uploaded-photo precedence over URL.
- `test_prop_csv_roundtrip.py` — Hypothesis properties for CSV formula
  neutralization parity in real `importExport.js`/`status.js`, 17-column
  export→import round-tripping (formulas, `#`, comma-bearing tags and
  serials), BOM/case/whitespace header normalization, short/overlong/128KB+
  row handling, batched chunk savepoints with per-row fallback, linear
  duplicate suffixing, and default currency fallback.
- `test_prop_statistics_and_lifecycle.py` — stateful
  `RuleBasedStateMachine` (`WarrantyLifecycleMachine`) verifying
  personal/global statistics partition invariants, expiry-today validity,
  Total Value currency/void/archive rules, and `?include_archived=true`,
  plus properties for all 89 currencies, notification scheduling windows
  and deduplication, HTML email XSS escaping, Apprise bool coercion &
  secret redaction, and audit masking.
- `test_prop_auth_security_and_config.py` — Hypothesis properties for
  bounded auth rate limiting, SHA-256 single-use password reset tokens
  (naive/aware timestamps), JWT revocation & Bearer-only transport, OIDC
  subject/group/only-mode/redirect-URI/env-override (#314, #315)
  invariants, proxy-header trust & Gunicorn `forwarded_allow_ips`, CORS,
  API security headers, 64-case DB config truth table, SMTP From
  precedence, SQL identifier quoting, settings allowlist & boolean
  read/write parity, admin protections, Global View redaction, and
  Paperless API v9/v10 task/pagination/existence/ownership invariants.
- `test_prop_frontend_js_and_invariants.py` — Hypothesis properties
  driving real frontend JS modules via `NodePropertyBridge` (`escapeHtml`,
  `sanitizeUrl`, `formatCurrencyHTML`, `dates.js`, `processWarrantyData`,
  `filterWarrantiesForExport`, scope-switch rendering defense-in-depth,
  `auth-redirect.js`, `secureFilePath`, document-link visibility) plus
  universal structural invariants across all 20 locales, HTML pages,
  Service Worker, CSS, SQL migrations, Docker Compose, Nginx,
  supervisord, and `backend/requirements.txt`.

## Notes

- Tests within `test_paperless_security.py` share a module-scoped
  scenario (users, uploads, links) and run in file order, like the
  script they were ported from.
- Everything else uses a fresh registered user per test, so tests
  stay independent and statistics counts stay isolated.
- Add tests with the feature: a fix for a bug should land with the
  test that would have caught it.
