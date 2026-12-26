from django.urls import path
from .views import (
    traffic_dashboard, 
    user_acquisition_dashboard,
    realtime_traffic,
    traffic_stats_api,
    realtime_traffic_api,
)

urlpatterns = [
    path('traffic-dashboard/', traffic_dashboard, name='traffic_dashboard'),
    path('user-acquisition/', user_acquisition_dashboard, name='user_acquisition_dashboard'),
    path('realtime-traffic/', realtime_traffic, name='realtime_traffic'),
    path('api/traffic-stats/', traffic_stats_api, name='traffic_stats_api'),
    path('api/realtime-traffic/', realtime_traffic_api, name='realtime_traffic_api'),
]