"""
URL configuration for salarysoftware project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import include, path
from django.contrib.auth import get_user_model
from django.shortcuts import redirect

from core.views import (
    FirstLoginPasswordChangeView,
    InitialOfficerSetupView,
    about_view,
    version_history_view,
)

admin.site.site_header = 'Kerala Kalamandalam'
admin.site.site_title = 'Kerala Kalamandalam'
admin.site.index_title = 'Employee and payroll administration'


def entrypoint(request):
    if not get_user_model().objects.filter(is_staff=True).exists():
        return redirect('initial_officer_setup')
    return redirect('admin:index')


urlpatterns = [
    path('', entrypoint, name='entrypoint'),
    path('setup/', InitialOfficerSetupView.as_view(), name='initial_officer_setup'),
    path('about/', about_view, name='about'),
    path('version-history/', version_history_view, name='version_history'),
    path('admin/', admin.site.urls),
    path(
        'accounts/password_change/',
        FirstLoginPasswordChangeView.as_view(),
        name='password_change',
    ),
    path('accounts/', include('django.contrib.auth.urls')),
]
