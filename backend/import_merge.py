"""Pure helpers for CSV and Backup ZIP import conflict detection and merging (issue #179).

Kept free of Flask/DB imports so conflict matching, field diffing, resolution
validation, and merge calculation can be unit tested directly.
"""

from datetime import date, datetime
from decimal import Decimal
import json
import math

VALID_RESOLUTION_ACTIONS = frozenset({
    'keep_existing',
    'overwrite',
    'merge',
    'keep_both',
})

VALID_DEFAULT_DUPLICATE_ACTIONS = frozenset({
    'keep_both',
    'keep_existing',
    'overwrite',
})

CSV_MERGEABLE_FIELDS = (
    'product_name',
    'warranty_coverage',
    'purchase_price',
    'currency',
    'vendor',
    'warranty_type',
    'model_number',
    'serial_numbers',
    'tags',
    'product_url',
    'notes',
)

BACKUP_EXTRA_MERGEABLE_FIELDS = (
    'status_flags',
    'attachments',
)

ALL_MERGEABLE_FIELDS = CSV_MERGEABLE_FIELDS + BACKUP_EXTRA_MERGEABLE_FIELDS


def _iso_date(value):
    if value is None or value == '':
        return ''
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)[:10]


def _normalize_price(value):
    if value is None or value == '':
        return None
    if isinstance(value, bool):
        return None
    try:
        num = float(value) if not isinstance(value, Decimal) else float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    return round(num, 6)


def _normalize_text(value):
    if value is None:
        return ''
    return str(value).strip()


def _normalize_str_list(values):
    if not values:
        return []
    result = []
    seen = set()
    for item in values:
        text = str(item or '').strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def normalize_warranty_snapshot(data, *, include_backup_extras=False):
    """Build a canonical, JSON-serializable warranty snapshot for diffing and preview."""
    coverage_src = data.get('warranty_coverage') if isinstance(data.get('warranty_coverage'), dict) else data
    is_lifetime = bool(coverage_src.get('is_lifetime', False))
    years = 0 if is_lifetime else int(coverage_src.get('warranty_duration_years') or 0)
    months = 0 if is_lifetime else int(coverage_src.get('warranty_duration_months') or 0)
    days = 0 if is_lifetime else int(coverage_src.get('warranty_duration_days') or 0)
    expiration_date = '' if is_lifetime else _iso_date(coverage_src.get('expiration_date'))

    snapshot = {
        'id': data.get('id'),
        'product_name': _normalize_text(data.get('product_name')),
        'purchase_date': _iso_date(data.get('purchase_date')),
        'warranty_coverage': {
            'is_lifetime': is_lifetime,
            'warranty_duration_years': years,
            'warranty_duration_months': months,
            'warranty_duration_days': days,
            'expiration_date': expiration_date,
        },
        'purchase_price': _normalize_price(data.get('purchase_price')),
        'currency': _normalize_text(data.get('currency')).upper(),
        'vendor': _normalize_text(data.get('vendor')),
        'warranty_type': _normalize_text(data.get('warranty_type')),
        'model_number': _normalize_text(data.get('model_number')),
        'serial_numbers': _normalize_str_list(data.get('serial_numbers')),
        'tags': _normalize_str_list(data.get('tags')),
        'product_url': _normalize_text(data.get('product_url')),
        'notes': _normalize_text(data.get('notes')),
    }

    if include_backup_extras:
        status_src = data.get('status_flags') if isinstance(data.get('status_flags'), dict) else data
        attach_src = data.get('attachments') if isinstance(data.get('attachments'), dict) else {}
        snapshot['status_flags'] = {
            'is_archived': bool(status_src.get('is_archived') or status_src.get('archived_at')),
            'is_voided': bool(status_src.get('is_voided') or status_src.get('voided_at')),
        }
        snapshot['attachments'] = {
            'documents': int(attach_src.get('documents') or 0),
            'claims': int(attach_src.get('claims') or 0),
            'document_urls': int(attach_src.get('document_urls') or 0),
            'paperless_links': int(attach_src.get('paperless_links') or 0),
        }

    return snapshot


def _field_equal(field, existing_val, incoming_val):
    if field == 'warranty_coverage':
        e_life = bool(existing_val.get('is_lifetime'))
        i_life = bool(incoming_val.get('is_lifetime'))
        if e_life and i_life:
            return True
        if e_life != i_life:
            return False
        return (
            existing_val.get('expiration_date') == incoming_val.get('expiration_date')
            and int(existing_val.get('warranty_duration_years') or 0) == int(incoming_val.get('warranty_duration_years') or 0)
            and int(existing_val.get('warranty_duration_months') or 0) == int(incoming_val.get('warranty_duration_months') or 0)
            and int(existing_val.get('warranty_duration_days') or 0) == int(incoming_val.get('warranty_duration_days') or 0)
        )
    if field == 'purchase_price':
        if existing_val is None and incoming_val is None:
            return True
        if existing_val is None or incoming_val is None:
            return False
        return abs(float(existing_val) - float(incoming_val)) < 1e-6
    if field == 'serial_numbers':
        return sorted(existing_val or []) == sorted(incoming_val or [])
    if field == 'tags':
        return sorted({t.lower() for t in (existing_val or [])}) == sorted({t.lower() for t in (incoming_val or [])})
    if field == 'status_flags':
        return (
            bool(existing_val.get('is_archived')) == bool(incoming_val.get('is_archived'))
            and bool(existing_val.get('is_voided')) == bool(incoming_val.get('is_voided'))
        )
    if field == 'attachments':
        # Only flag attachments as actionable when the incoming Backup ZIP carries
        # documents, URLs, Paperless links, or claims that can be applied.
        incoming_total = sum(int(incoming_val.get(k) or 0) for k in ('documents', 'claims', 'document_urls', 'paperless_links'))
        return incoming_total == 0
    return existing_val == incoming_val


def compute_differing_fields(existing, incoming, *, include_backup_extras=False):
    """Return the ordered list of fields whose values differ between existing and incoming."""
    fields = ALL_MERGEABLE_FIELDS if include_backup_extras else CSV_MERGEABLE_FIELDS
    differing = []
    for field in fields:
        if not _field_equal(field, existing.get(field), incoming.get(field)):
            differing.append(field)
    return differing


def match_existing_warranty(product_name, purchase_date, existing_by_exact, existing_by_lower):
    """Find a matching existing warranty by exact (name, date) first, then case-insensitive."""
    date_iso = _iso_date(purchase_date)
    clean_name = _normalize_text(product_name)
    exact = existing_by_exact.get((clean_name, date_iso))
    if exact is not None:
        return exact
    return existing_by_lower.get((clean_name.lower(), date_iso))


def parse_default_duplicate_action(raw_value):
    """Validate optional default_duplicate_action form field (defaults to keep_both)."""
    if raw_value is None or str(raw_value).strip() == '':
        return 'keep_both'
    cleaned = str(raw_value).strip().lower()
    if cleaned not in VALID_DEFAULT_DUPLICATE_ACTIONS:
        raise ValueError(
            f"Invalid default_duplicate_action '{cleaned}'. Must be one of: {', '.join(sorted(VALID_DEFAULT_DUPLICATE_ACTIONS))}."
        )
    return cleaned


def parse_resolutions_payload(raw_value, *, allow_backup_fields=False):
    """Parse and strictly validate the per-row import resolutions JSON payload."""
    if raw_value is None or (isinstance(raw_value, str) and not raw_value.strip()):
        return {}
    if isinstance(raw_value, str):
        try:
            parsed = json.loads(raw_value)
        except (ValueError, TypeError) as exc:
            raise ValueError('Invalid import resolutions JSON') from exc
    elif isinstance(raw_value, dict):
        parsed = raw_value
    else:
        raise ValueError('Import resolutions must be a JSON object')

    if not isinstance(parsed, dict):
        raise ValueError('Import resolutions must be a JSON object')

    allowed_fields = frozenset(ALL_MERGEABLE_FIELDS if allow_backup_fields else CSV_MERGEABLE_FIELDS)
    validated = {}
    for raw_row, spec in parsed.items():
        if isinstance(raw_row, bool):
            raise ValueError('Invalid row number in import resolutions')
        try:
            row_num = int(str(raw_row).strip())
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid row number '{raw_row}' in import resolutions") from exc
        if row_num < 2:
            raise ValueError(f'Row number {row_num} in import resolutions must be >= 2')

        if not isinstance(spec, dict):
            raise ValueError(f'Resolution for row {row_num} must be an object')

        action = str(spec.get('action') or '').strip().lower()
        if action not in VALID_RESOLUTION_ACTIONS:
            raise ValueError(f"Invalid resolution action '{action}' for row {row_num}")

        entry = {'action': action}
        if action in ('overwrite', 'merge'):
            raw_target = spec.get('target_id')
            if isinstance(raw_target, bool) or raw_target is None or str(raw_target).strip() == '':
                raise ValueError(f'Resolution for row {row_num} requires a valid target_id')
            try:
                target_id = int(raw_target)
            except (TypeError, ValueError) as exc:
                raise ValueError(f'Invalid target_id for row {row_num}') from exc
            if target_id <= 0:
                raise ValueError(f'Invalid target_id for row {row_num}')
            entry['target_id'] = target_id

        if action == 'merge':
            raw_fields = spec.get('fields')
            if not isinstance(raw_fields, list):
                raise ValueError(f'Merge resolution for row {row_num} requires a fields list')
            selected = []
            seen = set()
            for field_name in raw_fields:
                if not isinstance(field_name, str) or field_name not in allowed_fields:
                    raise ValueError(f"Invalid merge field '{field_name}' for row {row_num}")
                if field_name not in seen:
                    seen.add(field_name)
                    selected.append(field_name)
            entry['fields'] = selected

        validated[row_num] = entry

    return validated


def build_merged_fields(existing, incoming, action, selected_fields=None, *, include_backup_extras=False):
    """Compute final warranty field values for an overwrite or field-level merge."""
    if action == 'overwrite':
        chosen = set(ALL_MERGEABLE_FIELDS if include_backup_extras else CSV_MERGEABLE_FIELDS)
    elif action == 'merge':
        chosen = set(selected_fields or ())
    else:
        raise ValueError(f'Unsupported merge action: {action}')

    def pick(field):
        return incoming[field] if field in chosen else existing[field]

    coverage = pick('warranty_coverage')
    existing_cov = existing['warranty_coverage']

    old_life = bool(existing_cov.get('is_lifetime'))
    new_life = bool(coverage.get('is_lifetime'))
    old_exp = existing_cov.get('expiration_date') or ''
    new_exp = coverage.get('expiration_date') or ''
    expiry_changed = (old_life != new_life) or (not old_life and not new_life and old_exp != new_exp)

    return {
        'product_name': pick('product_name'),
        'is_lifetime': new_life,
        'warranty_duration_years': 0 if new_life else int(coverage.get('warranty_duration_years') or 0),
        'warranty_duration_months': 0 if new_life else int(coverage.get('warranty_duration_months') or 0),
        'warranty_duration_days': 0 if new_life else int(coverage.get('warranty_duration_days') or 0),
        'expiration_date': None if new_life else (date.fromisoformat(new_exp) if new_exp else None),
        'purchase_price': pick('purchase_price'),
        'currency': pick('currency') or existing.get('currency') or 'USD',
        'vendor': pick('vendor'),
        'warranty_type': pick('warranty_type'),
        'model_number': pick('model_number') or None,
        'product_url': pick('product_url'),
        'notes': pick('notes') or None,
        'replace_serial_numbers': 'serial_numbers' in chosen,
        'serial_numbers': list(incoming.get('serial_numbers') or []) if 'serial_numbers' in chosen else list(existing.get('serial_numbers') or []),
        'replace_tags': 'tags' in chosen,
        'tags': list(incoming.get('tags') or []) if 'tags' in chosen else list(existing.get('tags') or []),
        'expiry_changed': expiry_changed,
        'apply_status_flags': include_backup_extras and ('status_flags' in chosen),
        'apply_attachments': include_backup_extras and ('attachments' in chosen),
    }
