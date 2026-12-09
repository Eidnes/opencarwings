from django.urls import path

from . import views

urlpatterns = [
    path("api/leafspy/update/", views.ingest, name="leafspy_ingest"),
    path("car/<str:vin>/leafspy/", views.device_settings, name="leafspy_device"),
    path("car/<str:vin>/leafspy/trips/", views.trip_list, name="leafspy_trips"),
    path("car/<str:vin>/leafspy/trips/<int:trip_id>/", views.trip_detail, name="leafspy_trip"),
]
