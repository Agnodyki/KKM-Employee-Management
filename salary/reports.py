from io import BytesIO
from xml.sax.saxutils import escape

from django.core.exceptions import ValidationError
from django.conf import settings
from django.http import HttpResponse
from openpyxl import Workbook
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfgen import canvas
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .models import SalaryConfiguration, SalaryLine, SalaryMonth
from .services import amount_in_words, get_month_totals, get_processed_employees


def _require_processed(month):
    if month.status == SalaryMonth.Status.DRAFT:
        raise ValidationError('Process the salary month before exporting reports.')
    if month.processing_issues:
        raise ValidationError(
            'Resolve all processing issues before exporting final salary reports.'
        )


def _institution_name():
    configuration = SalaryConfiguration.objects.filter(pk=1).first()
    if configuration is None:
        raise ValidationError('Configure the institution name before printing reports.')
    return configuration.institution_name


def _configuration():
    configuration = SalaryConfiguration.objects.filter(pk=1).first()
    if configuration is None:
        raise ValidationError('Configure the institution before printing reports.')
    return configuration


def _month_employee_data(month):
    employees = get_processed_employees(month)
    if not employees.exists():
        raise ValidationError('There are no successfully processed employees to report.')

    data = []
    for employee in employees:
        lines = list(
            SalaryLine.objects.filter(
                salary_month=month,
                employee=employee,
            ).order_by('side', 'head_order', 'head_name')
        )
        basic_line = next(
            (
                line for line in lines
                if line.side == SalaryLine.Side.CREDIT
                and line.head_name == 'Basic Pay'
            ),
            None,
        )
        if basic_line is None:
            raise ValidationError(
                f'No basic pay snapshot is available for {employee.employee_code}.'
            )
        totals = get_month_totals(month, employee.pk)
        data.append({
            'employee': employee,
            'lines': lines,
            'totals': totals,
            'snapshot': basic_line.calculation_snapshot,
        })
    return data


def _format_money(amount):
    return f'{amount:,}'


def _response(content, content_type, filename):
    response = HttpResponse(content, content_type=content_type)
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


def payslips_pdf(month):
    _require_processed(month)
    configuration = _configuration()
    institution = configuration.institution_name
    data = _month_employee_data(month)
    buffer = BytesIO()
    one_up = configuration.payslip_layout == SalaryConfiguration.PayslipLayout.A4_ONE_UP
    page_size = A4 if one_up else landscape(A4)
    pdf = canvas.Canvas(buffer, pagesize=page_size)
    page_width, page_height = page_size
    panel_width = page_width if one_up else page_width / 2

    def draw_payslip(item, offset_x, width, height):
        employee = item['employee']
        snapshot = item['snapshot']
        totals = item['totals']
        lines = item['lines']
        credits = [line for line in lines if line.side == SalaryLine.Side.CREDIT]
        debits = [line for line in lines if line.side == SalaryLine.Side.DEBIT]

        margin = 20
        y = height - 24
        logo_path = (
            configuration.logo.path
            if configuration.logo
            else settings.BASE_DIR / 'static/admin/images/kalamandalam-logo.png'
        )
        if logo_path:
            try:
                pdf.drawImage(
                    ImageReader(logo_path),
                    offset_x + margin,
                    y - 30,
                    width=30,
                    height=30,
                    preserveAspectRatio=True,
                    mask='auto',
                )
            except (OSError, ValueError):
                pass
        text_x = offset_x + margin + 36
        header_width = width - (text_x - offset_x) - margin
        pdf.setFont('Helvetica-Bold', 13)
        for header_line in simpleSplit(
            institution,
            'Helvetica-Bold',
            13,
            header_width,
        ):
            pdf.drawCentredString(text_x + header_width / 2, y, header_line)
            y -= 15
        if configuration.institution_address:
            pdf.setFont('Helvetica', 7)
            for address_line in simpleSplit(
                configuration.institution_address.replace('\n', ', '),
                'Helvetica',
                7,
                header_width,
            ):
                pdf.drawCentredString(text_x + header_width / 2, y, address_line)
                y -= 9
        y -= 2
        pdf.setFont('Helvetica-Bold', 11)
        pdf.drawCentredString(offset_x + width / 2, y, configuration.salary_slip_title)
        y -= 16
        pdf.setFont('Helvetica', 9)
        pdf.drawCentredString(offset_x + width / 2, y, month.month.strftime('%B %Y'))
        y -= 23

        salutation = f'{employee.salutation.label} ' if employee.salutation_id else ''
        details = [
            f'Employee: {salutation}{employee.name}',
            f'Employee code: {employee.employee_code}',
            f'Designation: {snapshot.get("designation", "Not recorded")}',
            (
                f'Pay level: {snapshot.get("level_code", "Not recorded")}  '
                f'Cell: {snapshot.get("cell_number", "Not recorded")}'
            ),
            (
                f'Bank: {employee.bank_name or "Not recorded"}  '
                f'Account: {employee.account_number or "Not recorded"}'
            ),
        ]
        pdf.setFont('Helvetica', 8)
        for detail in details:
            for detail_line in simpleSplit(
                detail,
                'Helvetica',
                8,
                width - 2 * margin,
            ):
                pdf.drawString(offset_x + margin, y, detail_line)
                y -= 10

        y -= 9
        column_gap = 14
        column_width = (width - 2 * margin - column_gap) / 2
        left_x = offset_x + margin
        right_x = margin + column_width + column_gap
        right_x += offset_x
        amount_width = 56
        head_width = column_width - amount_width - 10
        pdf.setFont('Helvetica-Bold', 9)
        pdf.drawString(left_x, y, 'CREDITS')
        pdf.drawString(right_x, y, 'DEBITS')
        y -= 14
        pdf.line(left_x, y, left_x + column_width, y)
        pdf.line(right_x, y, right_x + column_width, y)
        y -= 13

        def display_rows(entries):
            rows = []
            for entry in entries:
                wrapped_head = simpleSplit(
                    entry.head_name,
                    'Helvetica',
                    8,
                    head_width,
                )
                for index, head_line in enumerate(wrapped_head or ['']):
                    rows.append((
                        head_line,
                        entry.amount if index == 0 else None,
                    ))
            return rows

        credit_rows = display_rows(credits)
        debit_rows = display_rows(debits)
        max_rows = max(len(credit_rows), len(debit_rows))
        row_height = 13
        totals_top = 78
        if y - max_rows * row_height < totals_top:
            raise ValidationError(
                f'{employee.employee_code} has too many salary lines for one payslip page.'
            )

        pdf.setFont('Helvetica', 8)
        for index in range(max_rows):
            for x, entries in ((left_x, credit_rows), (right_x, debit_rows)):
                if index >= len(entries):
                    continue
                head, amount = entries[index]
                pdf.drawString(x, y, head)
                if amount is not None:
                    pdf.drawRightString(x + column_width, y, _format_money(amount))
            y -= row_height

        y = min(y - 4, totals_top + 15)
        pdf.line(left_x, y, left_x + column_width, y)
        pdf.line(right_x, y, right_x + column_width, y)
        y -= 14
        pdf.setFont('Helvetica-Bold', 8)
        pdf.drawString(left_x, y, 'Total credits')
        pdf.drawRightString(left_x + column_width, y, _format_money(totals['gross']))
        pdf.drawString(right_x, y, 'Total deductions')
        pdf.drawRightString(
            right_x + column_width,
            y,
            _format_money(totals['total_deductions']),
        )
        y -= 24
        pdf.setFont('Helvetica-Bold', 10)
        pdf.drawString(left_x, y, f'NET SALARY: {_format_money(totals["net"])}')
        pdf.setFont('Helvetica', 8)
        word_lines = simpleSplit(
            amount_in_words(totals['net']),
            'Helvetica',
            8,
            width - 2 * margin,
        )
        for line_number, word_line in enumerate(word_lines[:2]):
            pdf.drawString(left_x, y - 14 - (line_number * 10), word_line)
        if configuration.report_footer:
            pdf.setFont('Helvetica', 6)
            pdf.drawCentredString(offset_x + width / 2, 10, configuration.report_footer)

    for index, item in enumerate(data):
        if one_up:
            draw_payslip(item, 0, panel_width, page_height)
            pdf.showPage()
        elif index % 2 == 0:
            draw_payslip(item, 0, panel_width, page_height)
            if index == len(data) - 1:
                pdf.showPage()
        else:
            draw_payslip(item, panel_width, panel_width, page_height)
            pdf.showPage()

    pdf.save()
    return _response(
        buffer.getvalue(),
        'application/pdf',
        f'payslips-{month.month:%Y-%m}.pdf',
    )


def sample_payslip_pdf():
    """Return a printable sample salary slip using the current branding."""
    configuration = _configuration()
    buffer = BytesIO()
    page_size = A4 if configuration.payslip_layout == SalaryConfiguration.PayslipLayout.A4_ONE_UP else landscape(A4)
    page_width, page_height = page_size
    panel_width = page_width if configuration.payslip_layout == SalaryConfiguration.PayslipLayout.A4_ONE_UP else page_width / 2
    pdf = canvas.Canvas(buffer, pagesize=page_size)

    def draw_sample(offset_x, width):
        margin = 20
        y = page_height - 24
        text_x = offset_x + margin + 36
        header_width = width - (text_x - offset_x) - margin
        logo_path = (
            configuration.logo.path
            if configuration.logo
            else settings.BASE_DIR / 'static/admin/images/kalamandalam-logo.png'
        )
        try:
            pdf.drawImage(ImageReader(logo_path), offset_x + margin, y - 30, width=30, height=30, preserveAspectRatio=True, mask='auto')
        except (OSError, ValueError):
            pass
        pdf.setFont('Helvetica-Bold', 13)
        for line in simpleSplit(configuration.institution_name, 'Helvetica-Bold', 13, header_width):
            pdf.drawCentredString(text_x + header_width / 2, y, line)
            y -= 15
        if configuration.institution_address:
            pdf.setFont('Helvetica', 7)
            for line in simpleSplit(configuration.institution_address.replace('\n', ', '), 'Helvetica', 7, header_width):
                pdf.drawCentredString(text_x + header_width / 2, y, line)
                y -= 9
        y -= 2
        pdf.setFont('Helvetica-Bold', 11)
        pdf.drawCentredString(offset_x + width / 2, y, configuration.salary_slip_title)
        y -= 16
        pdf.setFont('Helvetica', 9)
        pdf.drawCentredString(offset_x + width / 2, y, 'December 2026')
        y -= 23
        pdf.setFont('Helvetica', 8)
        details = [
            'Employee: Sample Employee',
            'Employee code: SAMPLE-001',
            'Designation: Assistant Professor',
            'Pay level: 10  Cell: 1',
            'Bank: Sample Bank  Account: XXXX-1234',
        ]
        for detail in details:
            pdf.drawString(offset_x + margin, y, detail)
            y -= 10
        y -= 9
        column_gap = 14
        column_width = (width - 2 * margin - column_gap) / 2
        left_x = offset_x + margin
        right_x = offset_x + margin + column_width + column_gap
        pdf.setFont('Helvetica-Bold', 9)
        pdf.drawString(left_x, y, 'CREDITS')
        pdf.drawString(right_x, y, 'DEBITS')
        y -= 14
        pdf.line(left_x, y, left_x + column_width, y)
        pdf.line(right_x, y, right_x + column_width, y)
        y -= 13
        pdf.setFont('Helvetica', 8)
        for label, amount in (('Basic Pay', '60,000'), ('Dearness Allowance', '24,000'), ('House Rent Allowance', '7,200')):
            pdf.drawString(left_x, y, label)
            pdf.drawRightString(left_x + column_width, y, amount)
            y -= 13
        for label, amount in (('NPS Contribution', '6,000'), ('Income Tax', '5,000')):
            pdf.drawString(right_x, y + 26, label)
            pdf.drawRightString(right_x + column_width, y + 26, amount)
            y -= 13
        pdf.line(left_x, y + 15, left_x + column_width, y + 15)
        pdf.line(right_x, y + 15, right_x + column_width, y + 15)
        pdf.setFont('Helvetica-Bold', 8)
        pdf.drawString(left_x, y, 'Total credits')
        pdf.drawRightString(left_x + column_width, y, '91,200')
        pdf.drawString(right_x, y, 'Total deductions')
        pdf.drawRightString(right_x + column_width, y, '11,000')
        y -= 24
        pdf.setFont('Helvetica-Bold', 10)
        pdf.drawString(left_x, y, 'NET SALARY: 80,200')
        if configuration.report_footer:
            pdf.setFont('Helvetica', 6)
            pdf.drawCentredString(offset_x + width / 2, 10, configuration.report_footer)

    draw_sample(0, panel_width)
    if configuration.payslip_layout == SalaryConfiguration.PayslipLayout.A5_TWO_UP:
        draw_sample(panel_width, panel_width)
    pdf.showPage()
    pdf.save()
    return _response(buffer.getvalue(), 'application/pdf', 'sample-salary-slip.pdf')


def _pay_bill_rows(month):
    _require_processed(month)
    rows = []
    for item in _month_employee_data(month):
        employee = item['employee']
        totals = item['totals']
        rows.append([
            employee.employee_code,
            employee.name,
            totals['gross'],
            totals['total_deductions'],
            totals['net'],
        ])
    return rows


def pay_bill_excel(month):
    institution = _institution_name()
    rows = _pay_bill_rows(month)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Pay Bill'
    sheet.append([institution])
    sheet.append([f'Salary month: {month.month:%B %Y}'])
    sheet.append([
        'Employee Code',
        'Employee Name',
        'Gross',
        'Total Deductions',
        'Net',
    ])
    for row in rows:
        sheet.append(row)
    totals = [sum(row[index] for row in rows) for index in range(2, 5)]
    sheet.append(['', 'Totals', *totals])
    buffer = BytesIO()
    workbook.save(buffer)
    return _response(
        buffer.getvalue(),
        'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        f'pay-bill-{month.month:%Y-%m}.xlsx',
    )


def pay_bill_pdf(month):
    institution = _institution_name()
    rows = _pay_bill_rows(month)
    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=16 * mm,
        leftMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
    )
    styles = getSampleStyleSheet()
    content = [
        Paragraph(escape(institution), styles['Title']),
        Paragraph(f'Salary pay bill - {month.month:%B %Y}', styles['Heading2']),
        Spacer(1, 8),
    ]
    table_rows = [[
        'Employee Code',
        'Employee Name',
        'Gross',
        'Deductions',
        'Net',
    ]]
    table_rows.extend([
        [
            Paragraph(escape(str(row[0])), styles['Normal']),
            Paragraph(escape(str(row[1])), styles['Normal']),
            _format_money(row[2]),
            _format_money(row[3]),
            _format_money(row[4]),
        ]
        for row in rows
    ])
    table_rows.append([
        '',
        'Totals',
        _format_money(sum(row[2] for row in rows)),
        _format_money(sum(row[3] for row in rows)),
        _format_money(sum(row[4] for row in rows)),
    ])
    table = Table(table_rows, repeatRows=1, hAlign='LEFT')
    table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.lightgrey),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTNAME', (0, -1), (-1, -1), 'Helvetica-Bold'),
        ('GRID', (0, 0), (-1, -1), 0.25, colors.grey),
        ('ALIGN', (2, 1), (-1, -1), 'RIGHT'),
        ('FONTSIZE', (0, 0), (-1, -1), 8),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
    ]))
    content.append(table)
    document.build(content)
    return _response(
        buffer.getvalue(),
        'application/pdf',
        f'pay-bill-{month.month:%Y-%m}.pdf',
    )


def bank_transfer_excel(month):
    _require_processed(month)
    institution = _institution_name()
    rows = []
    for item in _month_employee_data(month):
        employee = item['employee']
        rows.append([
            employee.employee_code,
            employee.name,
            employee.bank_name,
            employee.account_number,
            employee.ifsc,
            item['totals']['net'],
        ])

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Bank Transfers'
    sheet.append([institution])
    sheet.append([f'Salary month: {month.month:%B %Y}'])
    sheet.append(['Employee Code', 'Employee Name', 'Bank', 'Account', 'IFSC', 'Net'])
    for row in rows:
        sheet.append(row)
    buffer = BytesIO()
    workbook.save(buffer)
    return _response(
        buffer.getvalue(),
        'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        f'bank-transfers-{month.month:%Y-%m}.xlsx',
    )
