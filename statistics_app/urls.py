from django.urls import path

from .views import statistics_list_view

urlpatterns = [
    path('statistics/', statistics_list_view, name='statistics_list'),
]