import math
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from zipfile import BadZipFile

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from core.models import AuditLog
from payscale.models import PayLevel, PayScaleVersion

from .models import (
    CASStageRule,
    IncrementRule,
    RuleStatus,
)


INCREMENT_SHEET = 'Increment Rules'
INCREMENT_HEADERS = (
    'Scheme',
    'Increment Dates',
    'Minimum Qualifying Service Months',
    'Probation Months',
    'First Increment On Probation Completion',
    'Effective From',
    'Effective To',
    'Order Reference',
    'Status',
)
CAS_SHEET = 'CAS Rules'
CAS_HEADERS = (
    'From Level',
    'To Level',
    'Qualification Category',
    'Minimum Service Years',
    'Effective From',
    'Effective To',
    'Order Reference',
    'Status',
)

_SCHEME_LABELS = {
    'ugc teaching': 'ugc_teaching',
    'ugc_teaching': 'ugc_teaching',
    'kerala state': 'kerala_state',
    'kerala_state': 'kerala_state',
}
_STATUS_LABELS = {
    'to be confirmed': RuleStatus.TO_CONFIRM,
    'to_confirm': RuleStatus.TO_CONFIRM,
    'confirmed': RuleStatus.CONFIRMED,
}
_QUALIFICATION_LABELS = {
    'phd': 'phd',
    'm.phil': 'mphil',
    'mphil': 'mphil',
    'neither m.phil nor phd': 'neither',
    'neither': 'neither',
}


def _read_workbook(upload, sheet_name, headers):
    try:
        upload.seek(0)
        workbook = load_workbook(upload, read_only=True, data_only=True)
    except (BadZipFile, InvalidFileException, OSError, ValueError) as exc:
        raise ValidationError(
            'The uploaded file is not a readable Excel workbook.'
        ) from exc
    if workbook.sheetnames != [sheet_name]:
        workbook.close()
        return None, None, [
            f'Workbook must contain only one sheet named "{sheet_name}".'
        ]
    sheet = workbook[sheet_name]
    header = tuple(cell.value for cell in sheet[1])
    if header != headers:
        workbook.close()
        return None, None, [
            f'Row 1 headings must be exactly: {", ".join(headers)}.'
        ]
    return workbook, sheet, []


def _optional_integer(value, row_number, field, errors):
    if value in (None, ''):
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        errors.append(f'Row {row_number}: {field} must be a whole number or blank.')
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        errors.append(f'Row {row_number}: {field} must be a whole number or blank.')
        return None
    if not number.is_finite() or number != number.to_integral_value() or number < 0:
        errors.append(f'Row {row_number}: {field} must be a non-negative whole number.')
        return None
    return int(number)


def _optional_date(value, row_number, field, errors):
    if value in (None, ''):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            pass
    errors.append(f'Row {row_number}: {field} must be a date or blank.')
    return None


def _status(value, row_number, errors):
    if value in (None, ''):
        return RuleStatus.TO_CONFIRM
    if not isinstance(value, str):
        errors.append(f'Row {row_number}: Status must be text.')
        return RuleStatus.TO_CONFIRM
    status = _STATUS_LABELS.get(value.strip().casefold())
    if status is None:
        errors.append(
            f'Row {row_number}: Status must be "To be confirmed" or "Confirmed".'
        )
        return RuleStatus.TO_CONFIRM
    return status


def validate_increment_workbook(upload):
    workbook, sheet, errors = _read_workbook(
        upload,
        INCREMENT_SHEET,
        INCREMENT_HEADERS,
    )
    if errors:
        return [], errors
    rows = []
    seen = set()
    try:
        for row_number, values in enumerate(
            sheet.iter_rows(min_row=2, values_only=True),
            start=2,
        ):
            if not any(value is not None for value in values):
                continue
            row_errors = []
            if len(values) != len(INCREMENT_HEADERS):
                errors.append(f'Row {row_number}: expected nine columns.')
                continue
            (
                scheme_value,
                dates_value,
                minimum_months_value,
                probation_months_value,
                probation_increment_value,
                effective_from_value,
                effective_to_value,
                order_reference_value,
                status_value,
            ) = values
            if not isinstance(scheme_value, str):
                errors.append(f'Row {row_number}: Scheme is required.')
                continue
            scheme = _SCHEME_LABELS.get(scheme_value.strip().casefold())
            if scheme is None:
                errors.append(
                    f'Row {row_number}: Scheme must be UGC teaching or Kerala State.'
                )
                continue
            if dates_value in (None, ''):
                increment_dates = []
            elif isinstance(dates_value, str):
                increment_dates = [
                    item.strip() for item in dates_value.split(',') if item.strip()
                ]
            else:
                row_errors.append(
                    f'Row {row_number}: Increment Dates must be comma-separated MM-DD values.'
                )
                increment_dates = []
            minimum_months = _optional_integer(
                minimum_months_value,
                row_number,
                'Minimum Qualifying Service Months',
                row_errors,
            )
            probation_months = _optional_integer(
                probation_months_value,
                row_number,
                'Probation Months',
                row_errors,
            )
            first_on_probation = None
            if probation_increment_value not in (None, ''):
                if isinstance(probation_increment_value, bool):
                    first_on_probation = probation_increment_value
                elif isinstance(probation_increment_value, str):
                    value = probation_increment_value.strip().casefold()
                    if value in ('yes', 'true'):
                        first_on_probation = True
                    elif value in ('no', 'false'):
                        first_on_probation = False
                    else:
                        row_errors.append(
                            f'Row {row_number}: First Increment On Probation Completion '
                            'must be Yes, No, or blank.'
                        )
                else:
                    row_errors.append(
                        f'Row {row_number}: First Increment On Probation Completion '
                        'must be Yes, No, or blank.'
                    )
            effective_from = _optional_date(
                effective_from_value, row_number, 'Effective From', row_errors
            )
            effective_to = _optional_date(
                effective_to_value, row_number, 'Effective To', row_errors
            )
            if order_reference_value not in (None, '') and not isinstance(
                order_reference_value, str,
            ):
                row_errors.append(f'Row {row_number}: Order Reference must be text.')
            order_reference = (
                order_reference_value.strip()
                if isinstance(order_reference_value, str)
                else ''
            )
            status = _status(status_value, row_number, row_errors)
            instance = IncrementRule(
                scheme=scheme,
                increment_dates=increment_dates,
                minimum_qualifying_service_months=minimum_months,
                probation_months=probation_months,
                first_increment_on_probation_completion=first_on_probation,
                effective_from=effective_from,
                effective_to=effective_to,
                order_reference=order_reference,
                status=status,
            )
            try:
                instance.full_clean(validate_unique=False, validate_constraints=False)
            except ValidationError as exc:
                row_errors.extend(
                    f'Row {row_number}: {message}'
                    for messages in exc.message_dict.values()
                    for message in messages
                )
            key = (scheme, effective_from)
            if effective_from and key in seen:
                row_errors.append(f'Row {row_number}: Duplicate scheme and effective date.')
            if effective_from:
                seen.add(key)
                if IncrementRule.objects.filter(
                    scheme=scheme,
                    effective_from=effective_from,
                ).exists():
                    row_errors.append(
                        f'Row {row_number}: A rule already exists for this scheme and date.'
                    )
            if row_errors:
                errors.extend(row_errors)
                continue
            rows.append({
                'scheme': scheme,
                'increment_dates': increment_dates,
                'minimum_qualifying_service_months': minimum_months,
                'probation_months': probation_months,
                'first_increment_on_probation_completion': first_on_probation,
                'effective_from': effective_from.isoformat() if effective_from else '',
                'effective_to': effective_to.isoformat() if effective_to else '',
                'order_reference': order_reference,
                'status': status,
            })
        if not rows and not errors:
            errors.append('Workbook has no valid increment rule rows.')
    finally:
        workbook.close()
    return rows, errors


def validate_cas_workbook(upload, scale_version):
    workbook, sheet, errors = _read_workbook(upload, CAS_SHEET, CAS_HEADERS)
    if errors:
        return [], errors
    rows = []
    seen = set()
    try:
        levels = {
            level.level_code: level
            for level in PayLevel.objects.filter(scale_version=scale_version)
        }
        for row_number, values in enumerate(
            sheet.iter_rows(min_row=2, values_only=True),
            start=2,
        ):
            if not any(value is not None for value in values):
                continue
            row_errors = []
            if len(values) != len(CAS_HEADERS):
                errors.append(f'Row {row_number}: expected eight columns.')
                continue
            (
                from_code,
                to_code,
                qualification_value,
                years_value,
                effective_from_value,
                effective_to_value,
                order_reference_value,
                status_value,
            ) = values
            if not isinstance(from_code, str) or from_code.strip() not in levels:
                errors.append(f'Row {row_number}: From Level is unknown in this version.')
                continue
            if not isinstance(to_code, str) or to_code.strip() not in levels:
                errors.append(f'Row {row_number}: To Level is unknown in this version.')
                continue
            if not isinstance(qualification_value, str):
                errors.append(f'Row {row_number}: Qualification Category is required.')
                continue
            qualification = _QUALIFICATION_LABELS.get(
                qualification_value.strip().casefold()
            )
            if qualification is None:
                errors.append(
                    f'Row {row_number}: Qualification Category must be PhD, M.Phil, '
                    'or Neither M.Phil nor PhD.'
                )
                continue
            years = _optional_integer(
                years_value, row_number, 'Minimum Service Years', row_errors
            )
            effective_from = _optional_date(
                effective_from_value, row_number, 'Effective From', row_errors
            )
            effective_to = _optional_date(
                effective_to_value, row_number, 'Effective To', row_errors
            )
            if order_reference_value not in (None, '') and not isinstance(
                order_reference_value, str,
            ):
                row_errors.append(f'Row {row_number}: Order Reference must be text.')
            order_reference = (
                order_reference_value.strip()
                if isinstance(order_reference_value, str)
                else ''
            )
            status = _status(status_value, row_number, row_errors)
            instance = CASStageRule(
                from_level=levels[from_code.strip()],
                to_level=levels[to_code.strip()],
                qualification_category=qualification,
                minimum_service_years=years,
                effective_from=effective_from,
                effective_to=effective_to,
                order_reference=order_reference,
                status=status,
            )
            try:
                instance.full_clean(validate_unique=False, validate_constraints=False)
            except ValidationError as exc:
                row_errors.extend(
                    f'Row {row_number}: {message}'
                    for messages in exc.message_dict.values()
                    for message in messages
                )
            key = (
                levels[from_code.strip()].pk,
                levels[to_code.strip()].pk,
                qualification,
                effective_from,
            )
            if effective_from and key in seen:
                row_errors.append(f'Row {row_number}: Duplicate CAS stage and effective date.')
            if effective_from:
                seen.add(key)
                if CASStageRule.objects.filter(
                    from_level_id=key[0],
                    to_level_id=key[1],
                    qualification_category=qualification,
                    effective_from=effective_from,
                ).exists():
                    row_errors.append(
                        f'Row {row_number}: A CAS rule already exists for this stage and date.'
                    )
            if row_errors:
                errors.extend(row_errors)
                continue
            rows.append({
                'from_level_id': key[0],
                'from_level_code': from_code.strip(),
                'to_level_id': key[1],
                'to_level_code': to_code.strip(),
                'qualification_category': qualification,
                'minimum_service_years': years,
                'effective_from': effective_from.isoformat() if effective_from else '',
                'effective_to': effective_to.isoformat() if effective_to else '',
                'order_reference': order_reference,
                'status': status,
            })
        if not rows and not errors:
            errors.append('Workbook has no valid CAS rule rows.')
    finally:
        workbook.close()
    return rows, errors


@transaction.atomic
def save_increment_rows(rows, actor):
    if not rows:
        raise ValidationError('There are no increment rules to import.')
    created = []
    for row in rows:
        rule = IncrementRule(
            scheme=row['scheme'],
            increment_dates=row['increment_dates'],
            minimum_qualifying_service_months=(
                row['minimum_qualifying_service_months']
            ),
            probation_months=row['probation_months'],
            first_increment_on_probation_completion=(
                row['first_increment_on_probation_completion']
            ),
            effective_from=date.fromisoformat(row['effective_from'])
            if row['effective_from']
            else None,
            effective_to=date.fromisoformat(row['effective_to'])
            if row['effective_to']
            else None,
            order_reference=row['order_reference'],
            status=row['status'],
        )
        rule.full_clean()
        rule.save()
        created.append(rule)
        AuditLog.objects.create(
            actor=actor,
            action='incrementrule.imported',
            app_label='increment',
            object_id=str(rule.pk),
            details={'scheme': rule.scheme, 'status': rule.status},
        )
    return created


@transaction.atomic
def save_cas_rows(rows, actor):
    if not rows:
        raise ValidationError('There are no CAS rules to import.')
    created = []
    for row in rows:
        rule = CASStageRule(
            from_level_id=row['from_level_id'],
            to_level_id=row['to_level_id'],
            qualification_category=row['qualification_category'],
            minimum_service_years=row['minimum_service_years'],
            effective_from=date.fromisoformat(row['effective_from'])
            if row['effective_from']
            else None,
            effective_to=date.fromisoformat(row['effective_to'])
            if row['effective_to']
            else None,
            order_reference=row['order_reference'],
            status=row['status'],
        )
        rule.full_clean()
        rule.save()
        created.append(rule)
        AuditLog.objects.create(
            actor=actor,
            action='casstagerule.imported',
            app_label='increment',
            object_id=str(rule.pk),
            details={
                'from_level_id': rule.from_level_id,
                'to_level_id': rule.to_level_id,
                'status': rule.status,
            },
        )
    return created
