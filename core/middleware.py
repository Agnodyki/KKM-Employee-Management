from django.http import HttpResponse

from .models import Module


class ModuleEnabledMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path_segments = request.path.strip('/').split('/')
        if path_segments and path_segments[0] == 'admin':
            path_segments = path_segments[1:2]
        module = Module.objects.filter(app_label__in=path_segments).first()
        if module and not module.enabled:
            return HttpResponse(
                module.disabled_message,
                status=503,
                content_type='text/plain',
            )
        return self.get_response(request)
