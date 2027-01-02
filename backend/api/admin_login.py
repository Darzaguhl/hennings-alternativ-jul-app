from django.contrib import admin
from django.http import HttpResponse

from .throttling import AdminLoginRateThrottle


def admin_login(request):
    """Django's own admin login, with a limit on attempts: the rate limits of the API do not reach it."""
    if request.method == "POST":
        throttle = AdminLoginRateThrottle()
        if not throttle.allow_request(request, None):
            return HttpResponse(
                "For mange forsøk. Vent en stund og prøv igjen.",
                status=429,
                content_type="text/plain; charset=utf-8",
                headers={"Retry-After": str(int(throttle.wait() or 3600))},
            )
    return admin.site.login(request)
