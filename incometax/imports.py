from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import hashlib
from io import BytesIO
from pathlib import Path
from zipfile import BadZipFile

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.exceptions import ValidationError
from django.http import Http404, HttpResponse
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from core.models import AuditLog

from .models import TaxAgeGroup, TaxRegime, TaxRuleImport, TaxRuleRowStatus


READ_SHEETS = (
    'Rule Set',
    'Slabs New',
    'Slabs Old',
    'Parameters',
    'Surcharge',
    'Deductions',
    'Forms',
)
IGNORED_SHEETS = ('READ ME', 'Test Tax')
SHEET_HEADERS = {
    'Rule Set': ('Field', 'Value', 'Notes'),
    'Slabs New': (
        'From (rupees)',
        'To (rupees)',
        'Rate',
        'Check (auto)',
        'Tax at test income (auto)',
        'Status',
        'Source / notes',
    ),
    'Slabs Old': (
        'Age group',
        'From (rupees)',
        'To (rupees)',
        'Rate',
        'Check (auto)',
        'Tax at test income (auto)',
        'Status',
        'Source / notes',
    ),
    'Parameters': (
        'Code',
        'Description',
        'Regime',
        'Value',
        'Unit',
        'Status',
        'Source / notes',
    ),
    'Surcharge': (
        'Regime',
        'Income above (rupees)',
        'Surcharge rate',
        'Status',
        'Source / notes',
    ),
    'Deductions': (
        'Code',
        'Name',
        'Section in earlier Act',
        'Section in Income-tax Act 2025',
        'Allowed in old regime',
        'Allowed in new regime',
        'Limit',
        'Limit type',
        'Status',
        'Notes',
    ),
    'Forms': (
        'Purpose',
        'Earlier name',
        'Name under Income-tax Act 2025',
        'Applies from',
        'Status',
        'Notes',
    ),
}

_FIELD_NAMES = {
    'Rule set name': 'name',
    'Tax year start': 'start_date',
    'Tax year end': 'end_date',
    'Effective from': 'effective_from',
    'Applicable Act': 'applicable_act',
    'Source of rules': 'source',
    'Verified on': 'verified_on',
    'Verified by': 'verified_by',
    'Remarks': 'remarks',
}
_REGIMES = {
    'new': TaxRegime.NEW,
    'old': TaxRegime.OLD,
    'both': TaxRegime.BOTH,
}
_AGE_GROUPS = {
    label.casefold(): value
    for value, label in TaxAgeGroup.choices
}
_STATUS = {
    'to verify': TaxRuleRowStatus.TO_VERIFY,
    'to_verify': TaxRuleRowStatus.TO_VERIFY,
    'verified': TaxRuleRowStatus.VERIFIED,
}


def _read_workbook(upload):
    try:
        upload.seek(0)
        workbook = load_workbook(upload, read_only=True, data_only=True)
    except (BadZipFile, InvalidFileException, OSError, ValueError) as exc:
        raise ValidationError(
            'The uploaded file is not a readable Excel workbook.'
        ) from exc
    expected_names = set(READ_SHEETS) | set(IGNORED_SHEETS)
    actual_names = set(workbook.sheetnames)
    errors = []
    for name in READ_SHEETS:
        if name not in actual_names:
            errors.append(f'Sheet {name}: required sheet is missing.')
    for name in sorted(actual_names - expected_names):
        errors.append(f'Sheet {name}: unexpected sheet.')
    if errors:
        workbook.close()
        return None, errors

    for name in READ_SHEETS:
        sheet = workbook[name]
        expected = SHEET_HEADERS[name]
        actual = tuple(cell.value for cell in sheet[1])
        if actual[:len(expected)] != expected:
            errors.append(
                f'Sheet {name} row 1: headings must be exactly '
                f'{", ".join(expected)}.'
            )
            continue
        trailing = [value for value in actual[len(expected):] if value is not None]
        if name == 'Slabs New':
            trailing = [
                value for value in trailing
                if not (
                    isinstance(value, str)
                    and value.startswith('Add more rows below the last one')
                )
            ]
        if trailing:
            errors.append(f'Sheet {name} row 1: unexpected extra headings.')
    if errors:
        workbook.close()
        return None, errors
    return workbook, []


def _table_rows(sheet, sheet_name, column_count, errors):
    rows = []
    blank_seen = False
    for row_number, values in enumerate(
        sheet.iter_rows(min_row=2, values_only=True),
        start=2,
    ):
        cells = tuple(values[:column_count])
        extras = values[column_count:]
        if any(value not in (None, '') for value in extras):
            errors.append(
                f'Sheet {sheet_name} row {row_number}: unexpected value '
                'outside the defined columns.'
            )
        if not any(value not in (None, '') for value in cells):
            blank_seen = True
            continue
        if blank_seen:
            errors.append(
                f'Sheet {sheet_name} row {row_number}: blank rows are not '
                'allowed between data rows.'
            )
        rows.append((row_number, cells))
    return rows


def _text(value, sheet, row, field, errors, required=True):
    if not isinstance(value, str) or (required and not value.strip()):
        if required:
            errors.append(f'Sheet {sheet} row {row}: {field} is required text.')
        elif value not in (None, '') and not isinstance(value, str):
            errors.append(f'Sheet {sheet} row {row}: {field} must be text.')
        return ''
    return value.strip()


def _date(value, sheet, row, field, errors, required=True):
    if value in (None, ''):
        if required:
            errors.append(f'Sheet {sheet} row {row}: {field} is required.')
        return ''
    if isinstance(value, datetime):
        parsed = value.date()
    elif isinstance(value, date):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = date.fromisoformat(value.strip())
        except ValueError:
            errors.append(f'Sheet {sheet} row {row}: {field} must be a valid date.')
            return ''
    else:
        errors.append(f'Sheet {sheet} row {row}: {field} must be a valid date.')
        return ''
    return parsed.isoformat()


def _number(value, sheet, row, field, errors, *, required=True, whole=False):
    if value in (None, ''):
        if required:
            errors.append(f'Sheet {sheet} row {row}: {field} is required.')
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        errors.append(f'Sheet {sheet} row {row}: {field} must be a number.')
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        errors.append(f'Sheet {sheet} row {row}: {field} must be a number.')
        return None
    if not number.is_finite():
        errors.append(f'Sheet {sheet} row {row}: {field} must be finite.')
        return None
    if whole and number != number.to_integral_value():
        errors.append(f'Sheet {sheet} row {row}: {field} must be a whole number.')
        return None
    if number < 0:
        errors.append(f'Sheet {sheet} row {row}: {field} cannot be negative.')
        return None
    return number


def _status(value, sheet, row, errors):
    if not isinstance(value, str):
        errors.append(
            f'Sheet {sheet} row {row}: Status must be To verify or Verified.'
        )
        return TaxRuleRowStatus.TO_VERIFY
    status = _STATUS.get(value.strip().casefold())
    if status is None:
        errors.append(
            f'Sheet {sheet} row {row}: Status must be To verify or Verified.'
        )
        return TaxRuleRowStatus.TO_VERIFY
    return status


def _regime(value, sheet, row, errors, *, allow_both=False):
    if not isinstance(value, str):
        errors.append(f'Sheet {sheet} row {row}: Regime is required text.')
        return ''
    regime = _REGIMES.get(value.strip().casefold())
    allowed = set(_REGIMES.values())
    if not allow_both:
        allowed.discard(TaxRegime.BOTH)
    if regime not in allowed:
        choices = 'New, Old, or Both' if allow_both else 'New or Old'
        errors.append(f'Sheet {sheet} row {row}: Regime must be {choices}.')
        return ''
    return regime


def _rate(value, sheet, row, field, errors):
    rate = _number(value, sheet, row, field, errors)
    if rate is not None and rate > Decimal('1'):
        errors.append(
            f'Sheet {sheet} row {row}: {field} must be between 0 and 100 percent.'
        )
        return None
    return rate


def _parse_rule_set(sheet, errors):
    fields = {}
    seen = set()
    for row, values in _table_rows(sheet, 'Rule Set', 3, errors):
        label = _text(values[0], 'Rule Set', row, 'Field', errors)
        value = values[1]
        if label in seen:
            errors.append(f'Sheet Rule Set row {row}: duplicate field "{label}".')
        seen.add(label)
        key = _FIELD_NAMES.get(label)
        if key is None:
            errors.append(f'Sheet Rule Set row {row}: unknown field "{label}".')
            continue
        if key in {'start_date', 'end_date', 'effective_from', 'verified_on'}:
            fields[key] = _date(
                value,
                'Rule Set',
                row,
                label,
                errors,
                required=key != 'verified_on',
            )
        else:
            fields[key] = _text(
                value,
                'Rule Set',
                row,
                label,
                errors,
                required=key not in {'verified_by', 'remarks'},
            )
    missing = set(_FIELD_NAMES) - seen
    for label in sorted(missing):
        errors.append(f'Sheet Rule Set row 1: required field "{label}" is missing.')
    if fields.get('start_date') and fields.get('end_date'):
        start = date.fromisoformat(fields['start_date'])
        end = date.fromisoformat(fields['end_date'])
        if (start.month, start.day) != (4, 1):
            errors.append('Sheet Rule Set row 1: Tax year start must be 1 April.')
        if end != date(start.year + 1, 3, 31):
            errors.append(
                'Sheet Rule Set row 1: Tax year end must be 31 March of the next year.'
            )
        if fields.get('effective_from'):
            effective = date.fromisoformat(fields['effective_from'])
            if not start <= effective <= end:
                errors.append(
                    'Sheet Rule Set row 1: Effective from must fall within the tax year.'
                )
    return fields


def _parse_slabs(workbook, errors):
    slabs = []
    series = {}
    new_rows = _table_rows(workbook['Slabs New'], 'Slabs New', 7, errors)
    for row, values in new_rows:
        start = _number(values[0], 'Slabs New', row, 'From', errors, whole=True)
        end = _number(values[1], 'Slabs New', row, 'To', errors, required=False, whole=True)
        rate = _rate(values[2], 'Slabs New', row, 'Rate', errors)
        status = _status(values[5], 'Slabs New', row, errors)
        source = _text(values[6], 'Slabs New', row, 'Source / notes', errors, required=False)
        if start is not None:
            band = {
                'regime': TaxRegime.NEW,
                'age_group': '',
                'from_amount': int(start),
                'to_amount': int(end) if end is not None else None,
                'rate': str(rate) if rate is not None else '',
                'status': status,
                'source_notes': source,
            }
            slabs.append(band)
            series.setdefault((TaxRegime.NEW, ''), []).append((row, band))

    old_rows = _table_rows(workbook['Slabs Old'], 'Slabs Old', 8, errors)
    for row, values in old_rows:
        age_value = values[0]
        age_group = (
            _AGE_GROUPS.get(age_value.strip().casefold())
            if isinstance(age_value, str)
            else None
        )
        if age_group is None:
            errors.append(
                f'Sheet Slabs Old row {row}: Age group must be one of '
                'Below 60, 60 to 79, or 80 and above.'
            )
            continue
        start = _number(values[1], 'Slabs Old', row, 'From', errors, whole=True)
        end = _number(values[2], 'Slabs Old', row, 'To', errors, required=False, whole=True)
        rate = _rate(values[3], 'Slabs Old', row, 'Rate', errors)
        status = _status(values[6], 'Slabs Old', row, errors)
        source = _text(values[7], 'Slabs Old', row, 'Source / notes', errors, required=False)
        if start is not None:
            band = {
                'regime': TaxRegime.OLD,
                'age_group': age_group,
                'from_amount': int(start),
                'to_amount': int(end) if end is not None else None,
                'rate': str(rate) if rate is not None else '',
                'status': status,
                'source_notes': source,
            }
            slabs.append(band)
            series.setdefault((TaxRegime.OLD, age_group), []).append((row, band))

    required_series = [(TaxRegime.NEW, '')] + [
        (TaxRegime.OLD, age)
        for age in TaxAgeGroup.values
    ]
    for key in required_series:
        bands = series.get(key, [])
        label = 'new regime' if key[0] == TaxRegime.NEW else (
            f'old regime, {dict(TaxAgeGroup.choices)[key[1]]}'
        )
        if not bands:
            errors.append(f'Sheet {"Slabs New" if key[0] == TaxRegime.NEW else "Slabs Old"} row 1: {label} has no slabs.')
            continue
        if bands[0][1]['from_amount'] != 0:
            errors.append(
                f'Sheet {"Slabs New" if key[0] == TaxRegime.NEW else "Slabs Old"} '
                f'row {bands[0][0]}: {label} must start at 0.'
            )
        for index, (row, band) in enumerate(bands):
            last = index == len(bands) - 1
            if last and band['to_amount'] is not None:
                errors.append(
                    f'Sheet {"Slabs New" if key[0] == TaxRegime.NEW else "Slabs Old"} '
                    f'row {row}: only the last slab may have an empty To.'
                )
            if not last:
                next_row, next_band = bands[index + 1]
                if band['to_amount'] is None:
                    errors.append(
                        f'Sheet {"Slabs New" if key[0] == TaxRegime.NEW else "Slabs Old"} '
                        f'row {row}: only the last slab may have an empty To.'
                    )
                elif next_band['from_amount'] != band['to_amount']:
                    errors.append(
                        f'Sheet {"Slabs New" if key[0] == TaxRegime.NEW else "Slabs Old"} '
                        f'row {next_row}: From must equal the previous slab To; '
                        'slabs cannot have gaps or overlaps.'
                    )
    return slabs


def _parse_parameters(workbook, errors, seen_codes):
    rows = []
    required_codes = {
        'STD_DED_NEW',
        'STD_DED_OLD',
        'REBATE_LIMIT_NEW',
        'REBATE_MAX_NEW',
        'REBATE_LIMIT_OLD',
        'REBATE_MAX_OLD',
        'CESS_RATE',
        'NPS_EMPLOYER_PCT_GOVT',
        'NPS_EMPLOYER_PCT_OTHER',
    }
    present_codes = set()
    for row, values in _table_rows(workbook['Parameters'], 'Parameters', 7, errors):
        code = _text(values[0], 'Parameters', row, 'Code', errors)
        description = _text(values[1], 'Parameters', row, 'Description', errors)
        regime = _regime(values[2], 'Parameters', row, errors, allow_both=True)
        unit = _text(values[4], 'Parameters', row, 'Unit', errors)
        status = _status(values[5], 'Parameters', row, errors)
        source = _text(values[6], 'Parameters', row, 'Source / notes', errors, required=False)
        if code:
            if code in seen_codes:
                errors.append(f'Sheet Parameters row {row}: duplicate Code "{code}".')
            seen_codes.add(code)
            present_codes.add(code)
        numeric_value = None
        text_value = ''
        if unit.casefold() == 'text':
            if values[3] not in (None, '') and not isinstance(values[3], str):
                errors.append(f'Sheet Parameters row {row}: Value must be text.')
            text_value = values[3].strip() if isinstance(values[3], str) else ''
        else:
            numeric_value = _number(
                values[3],
                'Parameters',
                row,
                'Value',
                errors,
            )
            if unit.casefold().startswith('percent') and numeric_value is not None:
                if numeric_value > Decimal('1'):
                    errors.append(
                        f'Sheet Parameters row {row}: percentage Value must be '
                        'between 0 and 100 percent.'
                    )
        rows.append({
            'code': code,
            'description': description,
            'regime': regime,
            'numeric_value': str(numeric_value) if numeric_value is not None else '',
            'text_value': text_value,
            'unit': unit,
            'status': status,
            'source_notes': source,
        })
    for code in sorted(required_codes - present_codes):
        errors.append(
            f'Sheet Parameters row 1: required parameter Code "{code}" is missing.'
        )
    return rows


def _parse_surcharges(workbook, errors):
    rows = []
    for row, values in _table_rows(workbook['Surcharge'], 'Surcharge', 5, errors):
        regime = _regime(values[0], 'Surcharge', row, errors)
        income_above = _number(
            values[1],
            'Surcharge',
            row,
            'Income above',
            errors,
            whole=True,
        )
        rate = _rate(values[2], 'Surcharge', row, 'Surcharge rate', errors)
        status = _status(values[3], 'Surcharge', row, errors)
        source = _text(values[4], 'Surcharge', row, 'Source / notes', errors, required=False)
        rows.append({
            'regime': regime,
            'income_above': int(income_above) if income_above is not None else None,
            'rate': str(rate) if rate is not None else '',
            'status': status,
            'source_notes': source,
        })
    return rows


def _yes_no(value, sheet, row, field, errors):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().casefold()
        if normalized in ('yes', 'true'):
            return True
        if normalized in ('no', 'false'):
            return False
    errors.append(f'Sheet {sheet} row {row}: {field} must be Yes or No.')
    return False


def _parse_deductions(workbook, errors, seen_codes):
    rows = []
    for row, values in _table_rows(workbook['Deductions'], 'Deductions', 10, errors):
        code = _text(values[0], 'Deductions', row, 'Code', errors)
        name = _text(values[1], 'Deductions', row, 'Name', errors)
        section_old = _text(values[2], 'Deductions', row, 'Section in earlier Act', errors, required=False)
        section_new = _text(values[3], 'Deductions', row, 'Section in Income-tax Act 2025', errors, required=False)
        allow_old = _yes_no(values[4], 'Deductions', row, 'Allowed in old regime', errors)
        allow_new = _yes_no(values[5], 'Deductions', row, 'Allowed in new regime', errors)
        limit = _number(values[6], 'Deductions', row, 'Limit', errors, required=False)
        limit_type = _text(values[7], 'Deductions', row, 'Limit type', errors)
        status = _status(values[8], 'Deductions', row, errors)
        notes = _text(values[9], 'Deductions', row, 'Notes', errors, required=False)
        if code:
            if code in seen_codes:
                errors.append(f'Sheet Deductions row {row}: duplicate Code "{code}".')
            seen_codes.add(code)
        rows.append({
            'code': code,
            'name': name,
            'section_earlier_act': section_old,
            'section_2025_act': section_new,
            'allowed_old': allow_old,
            'allowed_new': allow_new,
            'limit': str(limit) if limit is not None else '',
            'limit_type': limit_type,
            'status': status,
            'notes': notes,
        })
    return rows


def _parse_forms(workbook, errors):
    rows = []
    seen_purposes = set()
    for row, values in _table_rows(workbook['Forms'], 'Forms', 6, errors):
        purpose = _text(values[0], 'Forms', row, 'Purpose', errors)
        earlier_name = _text(values[1], 'Forms', row, 'Earlier name', errors, required=False)
        current_name = _text(values[2], 'Forms', row, 'Name under Income-tax Act 2025', errors)
        applies_from = _date(values[3], 'Forms', row, 'Applies from', errors)
        status = _status(values[4], 'Forms', row, errors)
        notes = _text(values[5], 'Forms', row, 'Notes', errors, required=False)
        if purpose in seen_purposes:
            errors.append(f'Sheet Forms row {row}: duplicate Purpose "{purpose}".')
        seen_purposes.add(purpose)
        rows.append({
            'purpose': purpose,
            'earlier_name': earlier_name,
            'current_name': current_name,
            'applies_from': applies_from,
            'status': status,
            'notes': notes,
        })
    return rows


def validate_tax_workbook(upload):
    workbook, errors = _read_workbook(upload)
    if errors:
        return None, errors
    try:
        rule_set = _parse_rule_set(workbook['Rule Set'], errors)
        seen_codes = set()
        slabs = _parse_slabs(workbook, errors)
        parameters = _parse_parameters(workbook, errors, seen_codes)
        surcharges = _parse_surcharges(workbook, errors)
        deductions = _parse_deductions(workbook, errors, seen_codes)
        forms = _parse_forms(workbook, errors)
    finally:
        workbook.close()
    payload = {
        'rule_set': rule_set,
        'slabs': slabs,
        'parameters': parameters,
        'surcharges': surcharges,
        'deductions': deductions,
        'forms': forms,
    }
    return (payload, []) if not errors else (None, errors)


def record_tax_import(upload, actor, payload, errors):
    upload.seek(0)
    content = upload.read()
    upload.seek(0)
    file_name = Path(upload.name or 'tax-rules.xlsx').name
    valid = not errors and payload is not None
    record = TaxRuleImport(
        file_name=file_name,
        file_sha256=hashlib.sha256(content).hexdigest(),
        validated_data=payload if valid else {},
        validation_errors=list(errors),
        imported_by=actor,
        status=(
            TaxRuleImport.Status.PREVIEWED
            if valid
            else TaxRuleImport.Status.INVALID
        ),
    )
    record.file.save(file_name, ContentFile(content), save=False)
    record.save()
    AuditLog.objects.create(
        actor=actor,
        action='taxrules.imported',
        app_label='incometax',
        object_id=str(record.pk),
        details={
            'file_name': record.file_name,
            'sha256': record.file_sha256,
            'valid': valid,
            'validation_error_count': len(errors),
        },
    )
    return record


def blank_template_response():
    template = Path(settings.BASE_DIR) / 'Tax_Rules_Template_TY2026-27.xlsx'
    if not template.is_file():
        raise Http404('The current tax rules template is unavailable.')
    workbook = load_workbook(template)
    for sheet_name in READ_SHEETS:
        sheet = workbook[sheet_name]
        if sheet_name == 'Rule Set':
            for row in sheet.iter_rows(min_row=2, min_col=2):
                for cell in row:
                    cell.value = None
            continue
        for row in sheet.iter_rows(min_row=2):
            for cell in row:
                cell.value = None
    content = BytesIO()
    workbook.save(content)
    workbook.close()
    response = HttpResponse(
        content.getvalue(),
        content_type=(
            'application/vnd.openxmlformats-officedocument.'
            'spreadsheetml.sheet'
        ),
    )
    response['Content-Disposition'] = (
        'attachment; filename="Tax_Rules_Template_blank.xlsx"'
    )
    return response
