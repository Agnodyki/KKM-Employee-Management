from django.contrib.auth.views import PasswordChangeView
from django.urls import reverse_lazy


class FirstLoginPasswordChangeView(PasswordChangeView):
    template_name = 'registration/password_change_form.html'
    success_url = reverse_lazy('admin:index')

    def form_valid(self, form):
        response = super().form_valid(form)
        profile = self.request.user.account_profile
        profile.must_change_password = False
        profile.save(update_fields=('must_change_password',))
        return response
