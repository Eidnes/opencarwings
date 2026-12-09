from django.contrib import admin

from .models import LeafSpyDevice, LeafSpyReading


@admin.register(LeafSpyDevice)
class LeafSpyDeviceAdmin(admin.ModelAdmin):
    list_display = ("car", "enabled", "rotated_at", "last_seen_at")
    readonly_fields = ("secret_hash", "created_at", "rotated_at", "last_seen_at")


@admin.register(LeafSpyReading)
class LeafSpyReadingAdmin(admin.ModelAdmin):
    list_display = ("car", "received_at", "lat", "lon", "soc", "speed_mps", "trip_number", "seq")
    list_filter = ("car",)
