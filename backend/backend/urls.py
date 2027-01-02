"""
URL configuration for backend project.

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
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.db import connection
from django.db.utils import OperationalError
from django.http import JsonResponse
from django.urls import include, path

from api.admin_login import admin_login


def health(request):
    """Polled by the hosting platform before cutting traffic over to a new
    deploy (see docs/deploy-runbook style health-check gating)."""

    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        db_ok = True
    except OperationalError:
        db_ok = False

    return JsonResponse(
        {"status": "ok" if db_ok else "error", "db": "ok" if db_ok else "error"},
        status=200 if db_ok else 503,
    )


urlpatterns = [
    path("health/", health, name="health"),
    # Before the admin's own addresses, so that this one answers for the login.
    path("admin/login/", admin_login),
    path("admin/", admin.site.urls),
    path("api/", include("api.urls")),
]

# Only relevant when AWS_STORAGE_BUCKET_NAME is unset (local dev/tests,
# see settings.py) -- with S3-compatible storage configured, uploaded
# files are served directly from the bucket, not through Django at all.
# Django's runserver doesn't serve MEDIA_URL on its own, unlike
# STATIC_URL/staticfiles (handled separately by whitenoise).
if settings.DEBUG and not settings.AWS_STORAGE_BUCKET_NAME:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
