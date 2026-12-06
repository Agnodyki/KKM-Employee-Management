from django.contrib.auth import get_user_model
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.views import PasswordChangeView
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse_lazy
from django.views.generic import CreateView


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
