from salary.models import SalaryMonth


class AnnualReport(SalaryMonth):
    class Meta:
        proxy = True
        app_label = 'annual'
        verbose_name = 'Annual salary report'
        verbose_name_plural = 'Annual salary reports'
