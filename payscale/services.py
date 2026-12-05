import math
from decimal import Decimal
from decimal import InvalidOperation
from zipfile import BadZipFile

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from core.models import AuditLog

from .models import PayLevel, PayMatrix, PayScaleVersion


MATRIX_SHEET = 'Pay Matrix'
MATRIX_HEADERS = (
    'Level Code',
    'Cell Number',
    'Basic Pay',
    'Verification Status',
)
VERIFICATION_LABELS = {
    'to verify': PayMatrix.VerificationStatus.TO_VERIFY,
    'verified': PayMatrix.VerificationStatus.VERIFIED,
}


def _positive_integer(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    if not number.is_finite():
        return None
    if number != number.to_integral_value() or number <= 0:
        return None
    return int(number)


def validate_matrix_workbook(upload, version):
    errors = []
    rows = []
    try:
        upload.seek(0)
        workbook = load_workbook(upload, read_only=True, data_only=True)
    except (BadZipFile, InvalidFileException, OSError, ValueError) as exc:
        raise ValidationError('The uploaded file is not a readable Excel workbook.') from exc

    try:
        if workbook.sheetnames != [MATRIX_SHEET]:
            return [], [
                f'Workbook must contain only one sheet named "{MATRIX_SHEET}".'
            ]

        sheet = workbook[MATRIX_SHEET]
        header = tuple(cell.value for cell in sheet[1])
        if header != MATRIX_HEADERS:
            return [], [
                f'Row 1 headings must be exactly: {", ".join(MATRIX_HEADERS)}.'
            ]

        levels = {
            level.level_code: level
            for level in PayLevel.objects.filter(scale_version=version)
        }
        seen = set()
        for row_number, values in enumerate(
            sheet.iter_rows(min_row=2, values_only=True),
            start=2,
        ):
            if not any(value is not None for value in values):
                continue
            if len(values) != len(MATRIX_HEADERS):
                errors.append(f'Row {row_number}: expected four columns.')
                continue

            level_code, cell_value, basic_value, status_value = values
            if not isinstance(level_code, str) or level_code.strip() not in levels:
                errors.append(f'Row {row_number}: unknown level code.')
                continue
            level_code = level_code.strip()
            cell_number = _positive_integer(cell_value)
            basic_pay = _positive_integer(basic_value)
            if cell_number is None:
                errors.append(f'Row {row_number}: cell number must be a positive integer.')
            if basic_pay is None:
                errors.append(f'Row {row_number}: basic pay must be a positive integer.')
            if not isinstance(status_value, str):
                errors.append(f'Row {row_number}: verification status is required.')
                continue
            verification_status = VERIFICATION_LABELS.get(status_value.strip().casefold())
            if verification_status is None:
                errors.append(
                    f'Row {row_number}: status must be "To verify" or "Verified".'
                )
            if cell_number is None or basic_pay is None or verification_status is None:
                continue

            key = (level_code, cell_number)
            if key in seen:
                errors.append(f'Row {row_number}: duplicate level and cell number.')
                continue
            seen.add(key)
            rows.append({
                'level_id': levels[level_code].pk,
                'level_code': level_code,
                'cell_number': cell_number,
                'basic_pay': basic_pay,
                'verification_status': verification_status,
                'verification_status_label': (
                    'Verified'
                    if verification_status == PayMatrix.VerificationStatus.VERIFIED
                    else 'To verify'
                ),
            })

        if not rows:
            errors.append('Workbook has no valid pay matrix rows.')

        if rows and not errors:
            existing = set(
                PayMatrix.objects.filter(
                    level_id__in={row['level_id'] for row in rows},
                    cell_number__in={row['cell_number'] for row in rows},
                ).values_list('level_id', 'cell_number')
            )
            if any(
                (row['level_id'], row['cell_number']) in existing
                for row in rows
            ):
                errors.append(
                    'A cell already exists for this version. Create a new dated '
                    'version rather than changing an existing pay cell.'
                )
    finally:
        workbook.close()

    return rows, errors


@transaction.atomic
def save_matrix_rows(version, rows, actor):
    locked_version = PayScaleVersion.objects.select_for_update().get(pk=version.pk)
    if not rows:
        raise ValidationError('There are no matrix rows to import.')

    allowed_level_ids = set(
        PayLevel.objects.filter(scale_version=locked_version)
        .values_list('pk', flat=True)
    )
    row_keys = set()
    for row in rows:
        key = (row.get('level_id'), row.get('cell_number'))
        if row.get('level_id') not in allowed_level_ids:
            raise ValidationError('An imported level is outside the selected version.')
        if (
            not isinstance(row.get('cell_number'), int)
            or isinstance(row.get('cell_number'), bool)
            or row['cell_number'] < 1
            or not isinstance(row.get('basic_pay'), int)
            or isinstance(row.get('basic_pay'), bool)
            or row['basic_pay'] < 1
            or row.get('verification_status')
            not in PayMatrix.VerificationStatus.values
        ):
            raise ValidationError('An imported matrix row contains invalid values.')
        if key in row_keys:
            raise ValidationError('The import contains duplicate level and cell rows.')
        row_keys.add(key)

    level_ids = {row['level_id'] for row in rows}
    existing = set(
        PayMatrix.objects.filter(
            level_id__in=level_ids,
            cell_number__in={row['cell_number'] for row in rows},
        ).values_list('level_id', 'cell_number')
    )
    if any((row['level_id'], row['cell_number']) in existing for row in rows):
        raise ValidationError(
            'A cell already exists. Import into a new dated pay scale version.'
        )

    try:
        cells = PayMatrix.objects.bulk_create([
            PayMatrix(
                level_id=row['level_id'],
                cell_number=row['cell_number'],
                basic_pay=row['basic_pay'],
                verification_status=row['verification_status'],
            )
            for row in rows
        ])
    except IntegrityError as exc:
        raise ValidationError(
            'The matrix changed while importing; no cells were saved.'
        ) from exc

    AuditLog.objects.create(
        actor=actor,
        action='paymatrix.imported',
        app_label='payscale',
        object_id=str(locked_version.pk),
        details={
            'scale_version': locked_version.name,
            'imported_rows': len(cells),
        },
    )
    return cells
