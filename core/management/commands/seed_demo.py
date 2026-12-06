from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction


DEMO_START = date(2099, 4, 1)
DEMO_MONTHS = (
    date(2099, 4, 1),
    date(2099, 5, 1),
    date(2099, 6, 1),
)

DEMO_EMPLOYEES = (
    ('001', 'New Assistant Professor', 'mr', 'teaching', 'ugc', 10_000, date(2070, 5, 1)),
    ('002', 'Dr. CAS Due', 'dr', 'teaching', 'ugc', 12_000, date(2060, 8, 1)),
    ('003', 'Principal with Allowance', 'mr', 'teaching', 'ugc', 15_000, date(2050, 2, 1)),
    ('004', 'Warden with Allowance', 'mrs', 'teaching', 'ugc', 13_000, date(2065, 3, 1)),
    ('005', 'Ministerial Clerk', 'mr', 'ministerial', 'state', 8_000, date(2072, 4, 1)),
    ('006', 'Retiring Employee', 'mr', 'ministerial', 'state', 9_000, date(2034, 5, 1)),
    ('007', 'Employee on Leave Without Pay', 'mrs', 'teaching', 'ugc', 10_000, date(2070, 7, 1)),
    ('008', 'Employee with Loan', 'mr', 'teaching', 'ugc', 12_000, date(2068, 9, 1)),
    ('009', 'NPS Employee', 'mr', 'teaching', 'ugc', 11_000, date(2071, 6, 1)),
    ('010', 'NSS Officer', 'mrs', 'teaching', 'ugc', 11_000, date(2069, 11, 1)),
    ('011', 'Bursar', 'mr', 'ministerial', 'state', 14_000, date(2058, 10, 1)),
    ('012', 'Standard Employee', 'mr', 'teaching', 'ugc', 9_000, date(2074, 1, 1)),
)


class Command(BaseCommand):
    help = 'Create twelve clearly marked invented DEMO employees and sample rules.'

    @transaction.atomic
    def handle(self, *args, **options):
        from deductions.models import DeductionType, EmployeeDeduction, LoanAccount
        from dutyallowance.models import DutyAssignment, DutyType
        from employee.models import (
            Department,
            Designation as EmployeeDesignation,
            Employee,
            EmployeeOption,
            RetirementAgeRule,
        )
        from increment.models import CASRecord, CASStageRule, QualificationCategory
        from leave.models import (
            LeaveApplication,
            LeaveLedger,
            LeaveRuleSet,
            LeaveType,
            RuleStatus,
        )
        from payscale.models import (
            DARate,
            Designation as PayDesignation,
            EmployeePayAssignment,
            PayLevel,
            PayMatrix,
            PayScaleVersion,
            PayScheme,
        )
        from salary.models import (
            SalaryConfiguration,
            SalaryEmployeeInput,
            SalaryMonth,
        )

        if Employee.objects.filter(is_demo=False).exists():
            raise CommandError(
                'Refusing to seed DEMO data because real employees exist. '
                'Use an empty development database.',
            )
        if Employee.objects.filter(is_demo=True).exists():
            raise CommandError(
                'DEMO employees already exist; seed_demo will not duplicate or alter them.',
            )
        if SalaryMonth.objects.filter(month__in=DEMO_MONTHS).exists():
            raise CommandError(
                'One or more reserved DEMO salary months already exist.',
            )

        actor, _created = get_user_model().objects.get_or_create(
            username='DEMO-seed-actor',
            defaults={'is_active': True},
        )
        if _created:
            actor.set_unusable_password()
            actor.save(update_fields=('password',))

        options_by_code = {}
        option_data = (
            ('salutation', 'mr', 'Mr.'),
            ('salutation', 'dr', 'Dr.'),
            ('salutation', 'mrs', 'Mrs.'),
            ('sex', 'other', 'Other'),
            ('category', 'teaching', 'Teaching'),
            ('category', 'ministerial', 'Ministerial'),
            ('status', 'active', 'Active'),
        )
        for kind, code, label in option_data:
            options_by_code[code], _created = EmployeeOption.objects.get_or_create(
                kind=kind,
                code=code,
                defaults={'label': f'DEMO {label}'},
            )

        RetirementAgeRule.objects.get_or_create(
            age_years=65,
            effective_from=date(2070, 1, 1),
            defaults={
                'order_reference': 'DEMO ONLY - invented retirement scenario',
            },
        )
        department, _created = Department.objects.get_or_create(
            name='DEMO College Department',
        )

        ugc_version, _created = PayScaleVersion.objects.get_or_create(
            name='DEMO UGC Scale',
            defaults={
                'scheme': PayScheme.UGC_TEACHING,
                'effective_from': date(2070, 1, 1),
                'order_reference': 'DEMO ONLY - invented scale',
            },
        )
        state_version, _created = PayScaleVersion.objects.get_or_create(
            name='DEMO State Scale',
            defaults={
                'scheme': PayScheme.KERALA_STATE,
                'effective_from': date(2070, 1, 1),
                'order_reference': 'DEMO ONLY - invented scale',
            },
        )
        ugc_level, _created = PayLevel.objects.get_or_create(
            scale_version=ugc_version,
            level_code='DEMO-UGC-1',
            defaults={'name': 'DEMO UGC level one'},
        )
        ugc_next_level, _created = PayLevel.objects.get_or_create(
            scale_version=ugc_version,
            level_code='DEMO-UGC-2',
            defaults={'name': 'DEMO UGC level two'},
        )
        state_level, _created = PayLevel.objects.get_or_create(
            scale_version=state_version,
            level_code='DEMO-STATE-1',
            defaults={'name': 'DEMO State level one'},
        )

        matrix_by_scheme_basic = {}
        next_cell_by_level = {ugc_level.pk: 0, state_level.pk: 0}
        for _code, _name, _salutation, category, scheme, basic, _dob in DEMO_EMPLOYEES:
            level = ugc_level if scheme == 'ugc' else state_level
            key = (level.pk, basic)
            if key not in matrix_by_scheme_basic:
                next_cell_by_level[level.pk] += 1
                matrix_by_scheme_basic[key] = PayMatrix.objects.create(
                    level=level,
                    cell_number=next_cell_by_level[level.pk],
                    basic_pay=basic,
                    verification_status=PayMatrix.VerificationStatus.VERIFIED,
                )
        PayMatrix.objects.create(
            level=ugc_next_level,
            cell_number=1,
            basic_pay=13_000,
            verification_status=PayMatrix.VerificationStatus.VERIFIED,
        )

        employees = {}
        for code, role, salutation, category, scheme, basic, dob in DEMO_EMPLOYEES:
            employee_category = options_by_code[category]
            employee_designation, _created = EmployeeDesignation.objects.get_or_create(
                name=f'DEMO {role}',
            )
            pay_level = ugc_level if scheme == 'ugc' else state_level
            pay_designation, _created = PayDesignation.objects.get_or_create(
                name=f'DEMO {role}',
                effective_from=date(2070, 1, 1),
                defaults={
                    'category': category,
                    'pay_level': pay_level,
                    'order_reference': 'DEMO ONLY - invented pay designation',
                },
            )
            employee = Employee(
                employee_code=f'DEMO-{code}',
                is_demo=True,
                salutation=options_by_code[salutation],
                name=f'DEMO {role}',
                date_of_birth=dob,
                sex=options_by_code['other'],
                date_of_joining=date(2075, 1, 1),
                category=employee_category,
                designation=employee_designation,
                department=department,
                status=options_by_code['active'],
            )
            employee.full_clean()
            employee.save()
            assignment = EmployeePayAssignment(
                employee=employee,
                designation=pay_designation,
                pay_level=pay_level,
                pay_matrix=matrix_by_scheme_basic[(pay_level.pk, basic)],
                effective_from=date(2075, 1, 1),
                order_reference='DEMO ONLY - invented employee assignment',
            )
            assignment.full_clean()
            assignment.save()
            employees[code] = employee

        cas_rule = CASStageRule(
            from_level=ugc_level,
            to_level=ugc_next_level,
            qualification_category=QualificationCategory.PHD,
            minimum_service_years=19,
            effective_from=date(2079, 1, 1),
            order_reference='DEMO ONLY - invented CAS example',
            status=RuleStatus.CONFIRMED,
        )
        cas_rule.full_clean()
        cas_rule.save()
        cas_record = CASRecord(
            employee=employees['002'],
            current_level=ugc_level,
            entered_current_level_date=date(2080, 1, 1),
            qualification_category=QualificationCategory.PHD,
            order_reference='DEMO ONLY - CAS due example',
        )
        cas_record.full_clean()
        cas_record.save()

        for scheme, percent in (
            (PayScheme.UGC_TEACHING, Decimal('10')),
            (PayScheme.KERALA_STATE, Decimal('8')),
        ):
            da_rate = DARate(
                scheme=scheme,
                percentage=percent,
                effective_from=DEMO_START,
                payable_from=DEMO_START,
                order_reference='DEMO ONLY - invented DA rate',
                notes='Invented sample data; not a real pay rate.',
            )
            da_rate.full_clean()
            da_rate.save()

        if not SalaryConfiguration.objects.filter(pk=1).exists():
            SalaryConfiguration.objects.create(
                pk=1,
                institution_name='DEMO Institution',
            )

        for role, amount in (
            ('Principal', Decimal('1000')),
            ('Warden', Decimal('800')),
            ('NSS Officer', Decimal('600')),
        ):
            duty_type = DutyType(
                name=f'DEMO {role} Duty',
                calculation_type=DutyType.CalculationType.FIXED,
                rate=amount,
                taxable=False,
                effective_from=date(2070, 1, 1),
                order_reference='DEMO ONLY - invented allowance',
                rate_status=DutyType.RateStatus.CONFIRMED,
            )
            duty_type.full_clean()
            duty_type.save()
            duty_employee = next(
                employee
                for code, employee in employees.items()
                if DEMO_EMPLOYEES[int(code) - 1][1].startswith(role)
            )
            duty_assignment = DutyAssignment(
                employee=duty_employee,
                duty_type=duty_type,
                from_date=date(2075, 1, 1),
                order_reference='DEMO ONLY - invented duty assignment',
            )
            duty_assignment.full_clean()
            duty_assignment.save()

        fixed_deduction = DeductionType(
            code='demo-recovery',
            name='DEMO Monthly Recovery',
            calculation_type=DeductionType.CalculationType.FIXED,
            rate=Decimal('100'),
            effective_from=DEMO_START,
            order_reference='DEMO ONLY - invented deduction',
            rate_status=DeductionType.RateStatus.CONFIRMED,
        )
        fixed_deduction.full_clean()
        fixed_deduction.save()
        nps_deduction = DeductionType(
            code='nps-employee',
            name='DEMO NPS Contribution',
            calculation_type=DeductionType.CalculationType.PERCENTAGE_BASIC_DA,
            rate=Decimal('5'),
            employer_rate=Decimal('5'),
            effective_from=DEMO_START,
            order_reference='DEMO ONLY - invented NPS rate',
            rate_status=DeductionType.RateStatus.CONFIRMED,
        )
        nps_deduction.full_clean()
        nps_deduction.save()
        for employee, deduction_type, reference in (
            (employees['008'], fixed_deduction, 'DEMO loan-related recovery'),
            (employees['009'], nps_deduction, 'DEMO NPS example'),
        ):
            enrollment = EmployeeDeduction(
                employee=employee,
                deduction_type=deduction_type,
                start_month=DEMO_START,
                reference_number=reference,
            )
            enrollment.full_clean()
            enrollment.save()

        loan = LoanAccount(
            employee=employees['008'],
            loan_type='DEMO Staff Loan',
            sanctioned_amount=1_500,
            installment_amount=500,
            number_of_installments=3,
            start_month=DEMO_START,
        )
        loan.full_clean()
        loan.save()

        leave_rule_set = LeaveRuleSet(
            name='DEMO Leave Rules',
            layer=LeaveRuleSet.Layer.KALAMANDALAM,
            priority_order=1,
            effective_from=DEMO_START,
            order_reference='DEMO ONLY - invented leave rule',
            status=RuleStatus.CONFIRMED,
        )
        leave_rule_set.full_clean()
        leave_rule_set.save()
        leave_type = LeaveType.objects.create(
            rule_set=leave_rule_set,
            code='demo-leave',
            name='DEMO Leave',
            unit=LeaveType.Unit.WHOLE,
            all_sexes=True,
            holidays_between_count=True,
            balance_tracked=True,
            credit_rule=LeaveType.CreditRule.NONE,
            carry_forward_rule=LeaveType.CarryForward.LAPSE,
            pay_effect=LeaveType.PayEffect.NO_PAY,
            qualifying_for_increment=False,
            qualifying_for_career_advancement=False,
            qualifying_for_probation=False,
            certificate_required=False,
            minimum_days_per_application=Decimal('1'),
            maximum_days_per_application=Decimal('20'),
            encashable=False,
            effective_from=DEMO_START,
            order_reference='DEMO ONLY - invented leave type',
        )
        leave_type.debit_account = leave_type
        leave_type.debit_ratio = Decimal('1')
        leave_type.status = RuleStatus.CONFIRMED
        leave_type.full_clean()
        leave_type.save()
        leave_type.applicable_categories.set(
            EmployeeOption.objects.filter(
                pk__in=[
                    options_by_code['teaching'].pk,
                    options_by_code['ministerial'].pk,
                ],
            ),
        )
        for employee in employees.values():
            LeaveLedger.objects.create(
                employee=employee,
                leave_type=leave_type,
                effective_date=DEMO_START,
                entry_type=LeaveLedger.EntryType.OPENING_BALANCE,
                amount=Decimal('20'),
                source_key=f'DEMO-opening-{employee.employee_code}',
                reason='DEMO ONLY - invented opening leave balance',
                created_by=actor,
            )

        LeaveApplication.objects.create(
            employee=employees['007'],
            leave_type=leave_type,
            from_date=date(2099, 5, 12),
            to_date=date(2099, 5, 13),
            reason='DEMO ONLY - sample unpaid leave',
        )

        for month in DEMO_MONTHS:
            SalaryMonth.objects.create(month=month)
        SalaryEmployeeInput.objects.create(
            salary_month=SalaryMonth.objects.get(month=date(2099, 5, 1)),
            employee=employees['007'],
            loss_of_pay_days=2,
        )

        self.stdout.write(self.style.SUCCESS(
            'Created 12 invented DEMO employees and DEMO-only rules. '
            'No modules were enabled and no real employee data was changed.',
        ))
