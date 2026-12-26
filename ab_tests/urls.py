from django.urls import path

from . import views


urlpatterns = [
    path("", views.ab_tests_api, name="ab_tests"),
    path("<int:test_id>/", views.ab_test_detail_api, name="ab_test_detail"),
    path("<int:test_id>/actions/", views.ab_test_action_api, name="ab_test_action"),
]

