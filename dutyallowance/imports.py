from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from zipfile import BadZipFile

from django.core.exceptions import ValidationError
from django.db import transaction
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from core.models import AuditLog

from .models import DutyType


SHEET_NAME = 'Duty Types'
HEADERS = (
    'Name',
    'Calculation Type',
    'Amount or Percentage',
    'Taxable',
    'Effective From',
    'Order Reference',
    'Active',
)

_CALCULATION_TYPES = {
    'fixed amount': DutyType.CalculationType.FIXED,
    'fixed': DutyType.CalculationType.FIXED,
    'percentage of basic': DutyType.CalculationType.PERCENTAGE_BASIC,
    'percentage_basic': DutyType.CalculationType.PERCENTAGE_BASIC,
    'slab amount by basic pay': DutyType.CalculationType.SLAB,
    'slab': DutyType.CalculationType.SLAB,
}


def _read_workbook(upload):
    try:
        upload.seek(0)
        workbook = load_workbook(upload, read_only=True, data_only=True)
    except (BadZipFile, InvalidFileException, OSError, ValueError) as exc:
        raise ValidationError(
            'The uploaded file is not a readable Excel workbook.'
        ) from exc
    if workbook.sheetnames != [SHEET_NAME]:
        workbook.close()
        return None, None, [
            f'Workbook must contain only one sheet named "{SHEET_NAME}".'
        ]
    sheet = workbook[SHEET_NAME]
    if tuple(cell.value for cell in sheet[1]) != HEADERS:
        workbook.close()
        return None, None, [
            f'Row 1 headings must be exactly: {", ".join(HEADERS)}.'
        ]
    return workbook, sheet, []


def _optional_date(value, row_number, errors):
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
    errors.append(f'Row {row_number}: Effective From must be a date or blank.')
    return None


def _yes_no(value, row_number, field, errors, default=None):
    if value in (None, ''):
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().casefold()
        if normalized in ('yes', 'true'):
            return True
        if normalized in ('no', 'false'):
            return False
    errors.append(f'Row {row_number}: {field} must be Yes, No, or blank.')
    return default


def validate_duty_type_workbook(upload):
    workbook, sheet, errors = _read_workbook(upload)
    if errors:
        return [], errors
    rows = []
    seen_names = set()
    try:
        for row_number, values in enumerate(
            sheet.iter_rows(min_row=2, values_only=True),
            start=2,
        ):
            if not any(value is not None for value in values):
                continue
            row_errors = []
            if len(values) != len(HEADERS):
                errors.append(f'Row {row_number}: expected seven columns.')
                continue
            (
                name_value,
                calculation_value,
                rate_value,
                taxable_value,
                effective_from_value,
                order_reference_value,
                active_value,
            ) = values
            if not isinstance(name_value, str) or not name_value.strip():
                errors.append(f'Row {row_number}: Name is required.')
                continue
            name = name_value.strip()
            name_key = name.casefold()
            if name_key in seen_names:
                row_errors.append(f'Row {row_number}: Duplicate name in workbook.')
            seen_names.add(name_key)
            if DutyType.objects.filter(name__iexact=name).exists():
                row_errors.append(
                    f'Row {row_number}: A duty type named "{name}" already exists.'
                )

            if calculation_value in (None, ''):
                calculation_type = ''
            elif isinstance(calculation_value, str):
                calculation_type = _CALCULATION_TYPES.get(
                    calculation_value.strip().casefold()
                )
                if calculation_type is None:
                    row_errors.append(
                        f'Row {row_number}: Calculation Type must be Fixed amount, '
                        'Percentage of basic, or Slab amount by basic pay.'
                    )
                    calculation_type = ''
            else:
                row_errors.append(f'Row {row_number}: Calculation Type must be text.')
                calculation_type = ''

            rate = None
            if rate_value not in (None, ''):
                try:
                    if isinstance(rate_value, bool):
                        raise InvalidOperation
                    rate = Decimal(str(rate_value))
                except (InvalidOperation, TypeError, ValueError):
                    row_errors.append(
                        f'Row {row_number}: Amount or Percentage must be numeric or blank.'
                    )
                else:
                    if not rate.is_finite() or rate <= 0:
                        row_errors.append(
                            f'Row {row_number}: Amount or Percentage must be greater than zero.'
                        )
                    if calculation_type == DutyType.CalculationType.SLAB:
                        row_errors.append(
                            f'Row {row_number}: Slab types use the editable slab table, '
                            'not Amount or Percentage.'
                        )

            taxable = _yes_no(
                taxable_value,
                row_number,
                'Taxable',
                row_errors,
            )
            effective_from = _optional_date(
                effective_from_value,
                row_number,
                row_errors,
            )
            if order_reference_value not in (None, '') and not isinstance(
                order_reference_value,
                str,
            ):
                row_errors.append(f'Row {row_number}: Order Reference must be text.')
            order_reference = (
                order_reference_value.strip()
                if isinstance(order_reference_value, str)
                else ''
            )
            active = _yes_no(
                active_value,
                row_number,
                'Active',
                row_errors,
                default=True,
            )
            confirmed = bool(
                calculation_type
                and calculation_type != DutyType.CalculationType.SLAB
                and effective_from
                and order_reference
                and taxable is not None
                and rate is not None
            )
            item = DutyType(
                name=name,
                calculation_type=calculation_type,
                rate=rate,
                taxable=taxable,
                effective_from=effective_from,
                order_reference=order_reference,
                rate_status=(
                    DutyType.RateStatus.CONFIRMED
                    if confirmed
                    else DutyType.RateStatus.TO_CONFIRM
                ),
                active=active,
            )
            try:
                item.full_clean(validate_unique=False, validate_constraints=False)
            except ValidationError as exc:
                row_errors.extend(
                    f'Row {row_number}: {message}'
                    for messages in exc.message_dict.values()
                    for message in messages
                )
            if row_errors:
                errors.extend(row_errors)
                continue
            rows.append({
                'name': name,
                'calculation_type': calculation_type,
                'rate': str(rate) if rate is not None else '',
                'taxable': taxable,
                'effective_from': effective_from.isoformat() if effective_from else '',
                'order_reference': order_reference,
                'rate_status': (
                    DutyType.RateStatus.CONFIRMED
                    if confirmed
                    else DutyType.RateStatus.TO_CONFIRM
                ),
                'active': active,
            })
        if not rows and not errors:
            errors.append('Workbook has no valid duty type rows.')
    finally:
        workbook.close()
    return rows, errors


@transaction.atomic
def save_duty_type_rows(rows, actor):
    if not rows:
        raise ValidationError('There are no duty types to import.')
    created = []
    for row in rows:
        duty_type = DutyType(
            name=row['name'],
            calculation_type=row['calculation_type'],
            rate=Decimal(row['rate']) if row['rate'] else None,
            taxable=row['taxable'],
            effective_from=date.fromisoformat(row['effective_from'])
            if row['effective_from']
            else None,
            order_reference=row['order_reference'],
            rate_status=row['rate_status'],
            active=row['active'],
        )
        duty_type.full_clean()
        duty_type.save()
        created.append(duty_type)
        AuditLog.objects.create(
            actor=actor,
            action='dutytype.imported',
            app_label='dutyallowance',
            object_id=str(duty_type.pk),
            details={
                'name': duty_type.name,
                'rate_status': duty_type.rate_status,
            },
        )
    return created
