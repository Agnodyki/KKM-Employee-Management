from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from zipfile import BadZipFile

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from core.models import AuditLog
from employee.models import EmployeeOption

from .models import LeaveRuleSet, LeaveType, RuleStatus


LEAVE_RULE_SHEET = 'Leave Rules'
LEAVE_RULE_HEADERS = (
    'Code',
    'Name',
    'Effective From',
    'Effective To',
    'Order Reference',
    'Applicable Categories',
    'Applicable Sexes',
    'Unit',
    'Holidays Between Count',
    'Balance Tracked',
    'Credit Rule',
    'Credit Amount',
    'Credit Dates',
    'Duty Days Required',
    'Maximum Balance',
    'Maximum at a Time',
    'Maximum Whole Service',
    'Carry Forward Rule',
    'Maximum Carry Forward',
    'Pay Effect',
    'Half Pay Basis',
    'Qualifying for Increment',
    'Qualifying for Career Advancement',
    'Qualifying for Probation',
    'Debit Account Code',
    'Debit Ratio',
    'Certificate Required',
    'Minimum Days per Application',
    'Maximum Days per Application',
    'Encashable',
    'Encashment Limit',
)


def _cell_date(value, label, row_number, *, required=False):
    if value in (None, ''):
        if required:
            raise ValueError(f'Row {row_number}: {label} is required.')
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
    raise ValueError(f'Row {row_number}: {label} must be a date.')


def _cell_decimal(value, label, row_number, *, required=False):
    if value in (None, ''):
        if required:
            raise ValueError(f'Row {row_number}: {label} is required.')
        return None
    if isinstance(value, bool):
        raise ValueError(f'Row {row_number}: {label} must be numeric.')
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f'Row {row_number}: {label} must be numeric.') from None
    if not result.is_finite():
        raise ValueError(f'Row {row_number}: {label} must be finite.')
    return result


def _cell_bool(value, label, row_number):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        choices = {
            'yes': True,
            'true': True,
            'no': False,
            'false': False,
        }
        result = choices.get(value.strip().casefold())
        if result is not None:
            return result
    raise ValueError(f'Row {row_number}: {label} must be Yes or No.')


def _choice(value, choices, label, row_number):
    if not isinstance(value, str):
        raise ValueError(f'Row {row_number}: {label} is required.')
    result = value.strip().casefold()
    if result not in choices:
        raise ValueError(
            f'Row {row_number}: {label} must be one of {", ".join(choices)}.'
        )
    return result


def _code_list(value, label, row_number):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'Row {row_number}: {label} is required.')
    return [item.strip().casefold() for item in value.split(',') if item.strip()]


def _credit_dates(value, row_number):
    if value in (None, ''):
        return []
    if not isinstance(value, str):
        raise ValueError(
            f'Row {row_number}: Credit Dates must be comma-separated MM-DD values.'
        )
    return [item.strip() for item in value.split(',') if item.strip()]


def _parse_rule_row(values, row_number, rule_set, categories, sexes):
    if len(values) != len(LEAVE_RULE_HEADERS):
        raise ValueError(
            f'Row {row_number}: expected {len(LEAVE_RULE_HEADERS)} columns.'
        )
    (
        code,
        name,
        effective_from_value,
        effective_to_value,
        order_reference,
        category_value,
        sex_value,
        unit_value,
        holidays_value,
        balance_value,
        credit_rule_value,
        credit_amount_value,
        credit_dates_value,
        duty_days_value,
        maximum_balance_value,
        maximum_at_a_time_value,
        maximum_whole_service_value,
        carry_forward_value,
        maximum_carry_forward_value,
        pay_effect_value,
        half_pay_basis_value,
        qualifying_increment_value,
        qualifying_cas_value,
        qualifying_probation_value,
        debit_account_code_value,
        debit_ratio_value,
        certificate_value,
        minimum_days_value,
        maximum_days_value,
        encashable_value,
        encashment_limit_value,
    ) = values
    if not isinstance(code, str) or not code.strip():
        raise ValueError(f'Row {row_number}: Code is required.')
    code = code.strip().casefold()
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f'Row {row_number}: Name is required.')
    effective_from = _cell_date(
        effective_from_value,
        'Effective From',
        row_number,
        required=True,
    )
    effective_to = _cell_date(effective_to_value, 'Effective To', row_number)
    if effective_to and effective_to < effective_from:
        raise ValueError(f'Row {row_number}: Effective To precedes Effective From.')
    if effective_from < rule_set.effective_from:
        raise ValueError(
            f'Row {row_number}: Effective From is before the selected rule set.'
        )
    if rule_set.effective_to and effective_from > rule_set.effective_to:
        raise ValueError(
            f'Row {row_number}: Effective From is after the selected rule set.'
        )
    if not isinstance(order_reference, str) or not order_reference.strip():
        raise ValueError(f'Row {row_number}: Order Reference is required.')

    category_codes = _code_list(category_value, 'Applicable Categories', row_number)
    unknown_categories = set(category_codes) - set(categories)
    if unknown_categories:
        raise ValueError(
            f'Row {row_number}: unknown category code(s): '
            f'{", ".join(sorted(unknown_categories))}.'
        )
    if len(set(category_codes)) != len(category_codes):
        raise ValueError(f'Row {row_number}: duplicate applicable category code.')
    if not isinstance(sex_value, str) or not sex_value.strip():
        raise ValueError(f'Row {row_number}: Applicable Sexes is required.')
    if sex_value.strip().casefold() == 'all':
        all_sexes = True
        sex_codes = []
    else:
        all_sexes = False
        sex_codes = _code_list(sex_value, 'Applicable Sexes', row_number)
        unknown_sexes = set(sex_codes) - set(sexes)
        if unknown_sexes:
            raise ValueError(
                f'Row {row_number}: unknown sex code(s): '
                f'{", ".join(sorted(unknown_sexes))}.'
            )
        if len(set(sex_codes)) != len(sex_codes):
            raise ValueError(f'Row {row_number}: duplicate applicable sex code.')

    unit = _choice(value=unit_value, choices=LeaveType.Unit.values, label='Unit', row_number=row_number)
    credit_rule = _choice(
        credit_rule_value,
        LeaveType.CreditRule.values,
        'Credit Rule',
        row_number,
    )
    carry_forward_rule = _choice(
        carry_forward_value,
        LeaveType.CarryForward.values,
        'Carry Forward Rule',
        row_number,
    )
    pay_effect = _choice(
        pay_effect_value,
        LeaveType.PayEffect.values,
        'Pay Effect',
        row_number,
    )
    half_pay_basis = (
        _choice(
            half_pay_basis_value,
            LeaveType.HalfPayBasis.values,
            'Half Pay Basis',
            row_number,
        )
        if half_pay_basis_value not in (None, '')
        else ''
    )
    if pay_effect == LeaveType.PayEffect.HALF_PAY and not half_pay_basis:
        raise ValueError(f'Row {row_number}: Half Pay Basis is required.')
    if pay_effect != LeaveType.PayEffect.HALF_PAY and half_pay_basis:
        raise ValueError(
            f'Row {row_number}: Half Pay Basis is only valid for half-pay leave.'
        )
    credit_dates = _credit_dates(credit_dates_value, row_number)
    duty_days_required = (
        int(duty_days_value)
        if duty_days_value not in (None, '')
        and not isinstance(duty_days_value, bool)
        and str(duty_days_value).isdigit()
        else None
    )
    if duty_days_value not in (None, '') and duty_days_required is None:
        raise ValueError(f'Row {row_number}: Duty Days Required must be an integer.')

    row = {
        'code': code,
        'name': name.strip(),
        'effective_from': effective_from.isoformat(),
        'effective_to': effective_to.isoformat() if effective_to else None,
        'order_reference': order_reference.strip(),
        'category_codes': category_codes,
        'sex_codes': sex_codes,
        'all_sexes': all_sexes,
        'unit': unit,
        'holidays_between_count': _cell_bool(
            holidays_value,
            'Holidays Between Count',
            row_number,
        ),
        'balance_tracked': _cell_bool(
            balance_value,
            'Balance Tracked',
            row_number,
        ),
        'credit_rule': credit_rule,
        'credit_amount': _cell_decimal(
            credit_amount_value,
            'Credit Amount',
            row_number,
        ),
        'credit_dates': credit_dates,
        'duty_days_required': duty_days_required,
        'maximum_balance': _cell_decimal(
            maximum_balance_value,
            'Maximum Balance',
            row_number,
        ),
        'maximum_at_a_time': _cell_decimal(
            maximum_at_a_time_value,
            'Maximum at a Time',
            row_number,
        ),
        'maximum_whole_service': _cell_decimal(
            maximum_whole_service_value,
            'Maximum Whole Service',
            row_number,
        ),
        'carry_forward_rule': carry_forward_rule,
        'maximum_carry_forward': _cell_decimal(
            maximum_carry_forward_value,
            'Maximum Carry Forward',
            row_number,
        ),
        'pay_effect': pay_effect,
        'half_pay_basis': half_pay_basis,
        'qualifying_for_increment': _cell_bool(
            qualifying_increment_value,
            'Qualifying for Increment',
            row_number,
        ),
        'qualifying_for_career_advancement': _cell_bool(
            qualifying_cas_value,
            'Qualifying for Career Advancement',
            row_number,
        ),
        'qualifying_for_probation': _cell_bool(
            qualifying_probation_value,
            'Qualifying for Probation',
            row_number,
        ),
        'debit_account_code': (
            debit_account_code_value.strip().casefold()
            if isinstance(debit_account_code_value, str)
            and debit_account_code_value.strip()
            else None
        ),
        'debit_ratio': _cell_decimal(
            debit_ratio_value,
            'Debit Ratio',
            row_number,
        ),
        'certificate_required': _cell_bool(
            certificate_value,
            'Certificate Required',
            row_number,
        ),
        'minimum_days_per_application': _cell_decimal(
            minimum_days_value,
            'Minimum Days per Application',
            row_number,
            required=True,
        ),
        'maximum_days_per_application': _cell_decimal(
            maximum_days_value,
            'Maximum Days per Application',
            row_number,
            required=True,
        ),
        'encashable': _cell_bool(encashable_value, 'Encashable', row_number),
        'encashment_limit': _cell_decimal(
            encashment_limit_value,
            'Encashment Limit',
            row_number,
        ),
    }
    if not row['all_sexes'] and not row['sex_codes']:
        raise ValueError(f'Row {row_number}: select applicable sex codes or All.')
    if credit_rule == LeaveType.CreditRule.DUTY_DAYS and not duty_days_required:
        raise ValueError(f'Row {row_number}: Duty Days Required is required.')
    if credit_rule != LeaveType.CreditRule.DUTY_DAYS and duty_days_required is not None:
        raise ValueError(
            f'Row {row_number}: Duty Days Required is only valid for a duty-days rule.'
        )
    if credit_rule in {
        LeaveType.CreditRule.FIXED_CALENDAR_YEAR,
        LeaveType.CreditRule.FIXED_FINANCIAL_YEAR,
    } and not credit_dates:
        raise ValueError(f'Row {row_number}: Credit Dates are required.')
    if credit_rule == LeaveType.CreditRule.NONE:
        if (
            row['credit_amount'] is not None
            or credit_dates
            or duty_days_required is not None
        ):
            raise ValueError(
                f'Row {row_number}: a no-credit rule cannot contain credit values.'
            )
    elif row['credit_amount'] is None or row['credit_amount'] <= 0:
        raise ValueError(f'Row {row_number}: Credit Amount must be positive.')
    elif not row['balance_tracked']:
        raise ValueError(
            f'Row {row_number}: automatic leave credits require a tracked balance.'
        )
    if row['balance_tracked'] and (
        not row['debit_account_code'] or row['debit_ratio'] is None
    ):
        raise ValueError(
            f'Row {row_number}: tracked balances require a debit account code and ratio.'
        )
    if not row['balance_tracked'] and (
        row['debit_account_code'] or row['debit_ratio'] is not None
    ):
        raise ValueError(
            f'Row {row_number}: untracked leave cannot specify a debit account or ratio.'
        )
    if row['encashable'] and row['encashment_limit'] is None:
        raise ValueError(f'Row {row_number}: Encashment Limit is required.')
    if (
        row['minimum_days_per_application']
        > row['maximum_days_per_application']
    ):
        raise ValueError(
            f'Row {row_number}: maximum days cannot be less than minimum days.'
        )
    return row


def validate_leave_workbook(upload, rule_set):
    errors = []
    rows = []
    if rule_set.status != RuleStatus.CONFIRMED or not rule_set.effective_from:
        return [], ['Select a confirmed and effective leave rule set.']
    try:
        upload.seek(0)
        workbook = load_workbook(upload, read_only=True, data_only=True)
    except (BadZipFile, InvalidFileException, OSError, ValueError) as exc:
        raise ValidationError(
            'The uploaded file is not a readable Excel workbook.'
        ) from exc
    try:
        if workbook.sheetnames != [LEAVE_RULE_SHEET]:
            return [], [
                f'Workbook must contain only one sheet named "{LEAVE_RULE_SHEET}".'
            ]
        sheet = workbook[LEAVE_RULE_SHEET]
        header = tuple(cell.value for cell in sheet[1])
        if header != LEAVE_RULE_HEADERS:
            return [], [
                'Row 1 headings must be exactly: '
                f'{", ".join(LEAVE_RULE_HEADERS)}.'
            ]
        categories = dict(
            EmployeeOption.objects.filter(kind=EmployeeOption.Kind.CATEGORY)
            .values_list('code', 'pk')
        )
        sexes = dict(
            EmployeeOption.objects.filter(kind=EmployeeOption.Kind.SEX)
            .values_list('code', 'pk')
        )
        seen = set()
        for row_number, values in enumerate(
            sheet.iter_rows(min_row=2, values_only=True),
            start=2,
        ):
            if not any(value is not None for value in values):
                continue
            try:
                row = _parse_rule_row(
                    values,
                    row_number,
                    rule_set,
                    categories,
                    sexes,
                )
            except (ValueError, ValidationError) as exc:
                messages = (
                    exc.messages if isinstance(exc, ValidationError) else [str(exc)]
                )
                errors.extend(messages)
                continue
            key = (row['code'], row['effective_from'])
            if key in seen:
                errors.append(f'Row {row_number}: duplicate code and effective date.')
                continue
            seen.add(key)
            start = date.fromisoformat(row['effective_from'])
            if LeaveType.objects.filter(
                rule_set=rule_set,
                code=row['code'],
                effective_from=start,
            ).exists():
                errors.append(
                    f'Row {row_number}: this rule version already exists; '
                    'use a new effective-from date.'
                )
                continue
            rule = LeaveType(
                rule_set=rule_set,
                code=row['code'],
                name=row['name'],
                unit=row['unit'],
                holidays_between_count=row['holidays_between_count'],
                balance_tracked=row['balance_tracked'],
                credit_rule=row['credit_rule'],
                credit_amount=row['credit_amount'],
                credit_dates=row['credit_dates'],
                duty_days_required=row['duty_days_required'],
                maximum_balance=row['maximum_balance'],
                maximum_at_a_time=row['maximum_at_a_time'],
                maximum_whole_service=row['maximum_whole_service'],
                carry_forward_rule=row['carry_forward_rule'],
                maximum_carry_forward=row['maximum_carry_forward'],
                pay_effect=row['pay_effect'],
                half_pay_basis=row['half_pay_basis'],
                qualifying_for_increment=row['qualifying_for_increment'],
                qualifying_for_career_advancement=(
                    row['qualifying_for_career_advancement']
                ),
                qualifying_for_probation=row['qualifying_for_probation'],
                debit_ratio=None,
                certificate_required=row['certificate_required'],
                minimum_days_per_application=row['minimum_days_per_application'],
                maximum_days_per_application=row['maximum_days_per_application'],
                encashable=row['encashable'],
                encashment_limit=row['encashment_limit'],
                effective_from=start,
                effective_to=(
                    date.fromisoformat(row['effective_to'])
                    if row['effective_to']
                    else None
                ),
                order_reference=row['order_reference'],
                status=RuleStatus.TO_CONFIRM,
            )
            try:
                rule.full_clean()
            except ValidationError as exc:
                errors.extend(
                    f'Row {row_number}: {message}'
                    for message in exc.messages
                )
                continue
            rows.append(row)
            if len(rows) > 1000:
                errors.append('A workbook may contain at most 1,000 leave rules.')
                break
    finally:
        workbook.close()
    if not rows:
        errors.append('Workbook has no valid leave rule rows.')
    if errors:
        return [], errors
    return rows, []


@transaction.atomic
def save_leave_rules(rule_set, rows, actor, filename=''):
    locked_rule_set = LeaveRuleSet.objects.select_for_update().get(pk=rule_set.pk)
    if locked_rule_set.status != RuleStatus.CONFIRMED:
        raise ValidationError('The selected rule set is not confirmed.')
    if not rows:
        raise ValidationError('There are no leave rules to import.')

    category_map = {
        item.code: item
        for item in EmployeeOption.objects.filter(
            kind=EmployeeOption.Kind.CATEGORY,
        )
    }
    sex_map = {
        item.code: item
        for item in EmployeeOption.objects.filter(kind=EmployeeOption.Kind.SEX)
    }
    row_keys = [
        (row['code'], row['effective_from'])
        for row in rows
    ]
    if len(row_keys) != len(set(row_keys)):
        raise ValidationError(
            'A workbook cannot contain duplicate leave code and effective date rows.'
        )
    if any(
        LeaveType.objects.filter(
            rule_set=locked_rule_set,
            code=code,
            effective_from=date.fromisoformat(effective_from),
        ).exists()
        for code, effective_from in row_keys
    ):
        raise ValidationError(
            'An imported leave rule version already exists; use a new '
            'effective-from date.'
        )

    created = {}
    try:
        for row in rows:
            values = dict(row)
            category_codes = values.pop('category_codes')
            sex_codes = values.pop('sex_codes')
            values.pop('debit_account_code', None)
            values['debit_ratio'] = None
            values['effective_from'] = date.fromisoformat(values['effective_from'])
            values['effective_to'] = (
                date.fromisoformat(values['effective_to'])
                if values['effective_to']
                else None
            )
            rule = LeaveType(
                rule_set=locked_rule_set,
                status=RuleStatus.TO_CONFIRM,
                **values,
            )
            rule.full_clean()
            rule.save()
            rule.applicable_categories.set(
                [category_map[code] for code in category_codes]
            )
            rule.applicable_sexes.set([sex_map[code] for code in sex_codes])
            created[(rule.code, row['effective_from'])] = (rule, row)

        for rule, row in created.values():
            account_code = row.get('debit_account_code')
            if account_code:
                account_candidates = [
                    candidate
                    for (candidate_code, _effective), (candidate, _row) in created.items()
                    if candidate_code == account_code
                    and candidate.effective_from <= rule.effective_from
                    and (
                        candidate.effective_to is None
                        or candidate.effective_to >= rule.effective_from
                    )
                ]
                if account_candidates:
                    account = max(
                        account_candidates,
                        key=lambda candidate: candidate.effective_from,
                    )
                else:
                    account = (
                        LeaveType.objects.filter(
                            rule_set=locked_rule_set,
                            code=account_code,
                            status=RuleStatus.CONFIRMED,
                            effective_from__lte=rule.effective_from,
                        )
                        .filter(
                            Q(effective_to__isnull=True)
                            | Q(effective_to__gte=rule.effective_from)
                        )
                        .order_by('-effective_from', '-pk')
                        .first()
                    )
                if not account:
                    raise ValidationError(
                        f'{rule.code}: debit account {account_code} is not '
                        'available in the selected rule set or workbook.'
                    )
                rule.debit_account = account
                rule.debit_ratio = row['debit_ratio']
            rule.status = RuleStatus.CONFIRMED
            rule.full_clean()
            if not rule.applicable_categories.exists():
                raise ValidationError(
                    f'{rule.code}: select applicable employee categories.'
                )
            if rule.all_sexes is False and not rule.applicable_sexes.exists():
                raise ValidationError(
                    f'{rule.code}: select applicable sexes or set All.'
                )
            rule.save()
    except IntegrityError as exc:
        raise ValidationError(
            'The rule set changed during import; no rules were saved.'
        ) from exc

    AuditLog.objects.create(
        actor=actor,
        action='leavetype.imported',
        app_label='leave',
        object_id=str(locked_rule_set.pk),
        details={
            'rule_set': locked_rule_set.name,
            'filename': filename,
            'imported_rows': len(created),
        },
    )
    return [item[0] for item in created.values()]
