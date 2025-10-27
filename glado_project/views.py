from django.shortcuts import render
from django.views.generic.base import TemplateView
from django.conf import settings

def home(request):
    user = request.user
    if user.is_authenticated:
        username = (user.get_full_name() or
                    user.first_name or
                    user.last_name or
                    user.username or
                    None)
    else:
        username = None
    return render(request, 'home.html', {'username': username})

class RobotsTxtView(TemplateView):
    template_name = "robots.txt"
    content_type = "text/plain"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # Используем DOMAIN_NAME из settings или fallback на хост запроса
        context["domain"] = getattr(settings, 'DOMAIN_NAME', self.request.get_host())
        return context
    
class SitemapXmlView(TemplateView):
    template_name = "sitemap.xml"
    content_type = "application/xml"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # Используем DOMAIN_NAME из settings или fallback на хост запроса
        context["domain"] = getattr(settings, 'DOMAIN_NAME', self.request.get_host())
        return context