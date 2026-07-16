"""
URL configuration for glado_project project.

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
from django.conf import settings
from django.conf.urls.static import static
from django.urls import path, include
from .views import home, RobotsTxtView, SitemapXmlView
from accounts.views import toggle_theme
from django.contrib.sitemaps.views import sitemap
from django.views.generic import TemplateView

urlpatterns = [
    path('admin/', admin.site.urls),
    path('', home, name='home'),
    path('robots.txt', RobotsTxtView.as_view(), name='robots_txt'),
    path('sitemap.xml', SitemapXmlView.as_view(), name='sitemap_xml'),
    path('google9553205ad399b767.html', TemplateView.as_view(template_name='google9553205ad399b767.html'), name='google_verification'),
    path('yandex_6ce16b4a35f4d662.html', TemplateView.as_view(template_name='yandex_6ce16b4a35f4d662.html'), name='yandex_verification'),
    path('accounts/', include(('accounts.urls', 'accounts'))),
    path('api_tokens/', include(('api_tokens.urls', 'api_tokens'))),
    path('statistics_app/', include(('statistics_app.urls', 'statistics_app'))),
    path('payments/', include(('payments.urls', 'payments'))),
    path('theme/toggle/', toggle_theme, name='toggle_theme'),
    path('leftovers/', include(('leftovers.urls', 'leftovers'))),
    path('trafic_statistic/', include(('trafic_statistic.urls', 'trafic_statistic'))),
    path('product_cards/', include(('product_cards.urls', 'product_cards'))),
    path('api/frontend/', include(('glado_project.frontend_api_urls', 'frontend_api'))),

    # Юридические документы
    path('polzovatelskoe-soglashenie/', TemplateView.as_view(template_name='polzovatelskoe_soglashenie.html'), name='polzovatelskoe_soglashenie'),
    path('politika-konfidencialnosti/', TemplateView.as_view(template_name='politica_konfidencialnosti.html'), name='politica_konfidencialnosti'),
    path('politika-oplati-i-vozvrata/', TemplateView.as_view(template_name='politica_oplati_i_vozvrata.html'), name='politica_oplati_i_vozvrata'),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
