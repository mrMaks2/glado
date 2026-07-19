from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

from .views import HealthView, MetricsView, ReadinessView

urlpatterns = [
    path('admin/', admin.site.urls),
    path('health/', HealthView.as_view(), name='health'),
    path('readiness/', ReadinessView.as_view(), name='readiness'),
    path('metrics/', MetricsView.as_view(), name='metrics'),
    path('payments/', include(('payments.urls', 'payments'))),
    path('api/frontend/', include(('glado_project.frontend_api_urls', 'frontend_api'))),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
