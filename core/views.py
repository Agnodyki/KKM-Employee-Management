from django.contrib.auth import get_user_model
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.views import PasswordChangeView
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.views.generic import CreateView

from salarysoftware import __version__


VERSION_HISTORY = (
    ('0.1.13', 'Current release', 'Configurable Kerala HRA defaults, station-class calculation, and pay designation and level selection during employee setup.'),
    ('0.1.12', 'Previous release', 'Shared date handling, reporting templates, admin navigation, roles, and employee grouping improvements.'),
    ('0.1.11', 'Previous release', 'Salary administration, leave, payroll, tax, increment, and reporting modules.'),
    ('0.1.0', 'Initial release', 'Core employee and salary administration workflow.'),
)


class InitialOfficerSetupView(CreateView):
    """Create the first officer account during a new installation only."""

    form_class = UserCreationForm
    template_name = 'registration/initial_officer_setup.html'
    success_url = reverse_lazy('admin:login')

    def dispatch(self, request, *args, **kwargs):
        user_model = get_user_model()
        if user_model.objects.filter(is_staff=True).exists():
            raise Http404
        return super().dispatch(request, *args, **kwargs)

    @transaction.atomic
    def form_valid(self, form):
        if get_user_model().objects.filter(is_staff=True).exists():
            raise Http404
        user = form.save(commit=False)
        user.is_staff = True
        user.is_superuser = True
        user.is_active = True
        user.save()
        form.save_m2m()
        return redirect(self.success_url)


class FirstLoginPasswordChangeView(PasswordChangeView):
    template_name = 'registration/password_change_form.html'
    success_url = reverse_lazy('admin:index')

    def form_valid(self, form):
        response = super().form_valid(form)
        profile = self.request.user.account_profile
        profile.must_change_password = False
        profile.save(update_fields=('must_change_password',))
        return response


def about_view(request):
    if not request.user.is_authenticated or not request.user.is_staff:
        from django.contrib.auth.views import redirect_to_login
        return redirect_to_login(request.get_full_path())
    return render(request, 'admin/about.html', {
        'title': 'About Kerala Kalamandalam Employee and Payroll Administration',
        'version': __version__,
    })


def version_history_view(request):
    if not request.user.is_authenticated or not request.user.is_staff:
        from django.contrib.auth.views import redirect_to_login
        return redirect_to_login(request.get_full_path())
    return render(request, 'admin/version_history.html', {
        'title': 'Version history',
        'version_history': VERSION_HISTORY,
    })
