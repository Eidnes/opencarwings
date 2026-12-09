import hashlib
import hmac
import secrets

from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from db.models import Car


def hash_secret(secret: str) -> str:
    """The device secret is random and server-generated, so a fast hash is
    enough (no PBKDF2 on every reading, which can arrive every 5 s)."""
    return hashlib.sha256(secret.encode()).hexdigest()


class LeafSpyDevice(models.Model):
    car = models.OneToOneField(Car, on_delete=models.CASCADE, related_name="leafspy_device")
    secret_hash = models.CharField(max_length=64)
    enabled = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    rotated_at = models.DateTimeField(default=timezone.now)
    last_seen_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = _("LeafSpy device")

    def __str__(self):
        return f"LeafSpy device for {self.car.vin}"

    def set_new_secret(self) -> str:
        """Generate, store (hashed) and return a new secret. The plain secret
        is shown to the owner once and never stored."""
        secret = secrets.token_urlsafe(18)
        self.secret_hash = hash_secret(secret)
        self.rotated_at = timezone.now()
        return secret

    def check_secret(self, secret: str) -> bool:
        return hmac.compare_digest(self.secret_hash, hash_secret(secret or ""))


class LeafSpyReading(models.Model):
    car = models.ForeignKey(Car, on_delete=models.CASCADE, related_name="leafspy_readings")
    # LeafSpy sends no timestamp, so the server's receive time is used.
    received_at = models.DateTimeField(default=timezone.now, db_index=True)
    lat = models.FloatField(null=True, blank=True)
    lon = models.FloatField(null=True, blank=True)
    elevation_m = models.FloatField(null=True, blank=True)
    speed_mps = models.FloatField(null=True, blank=True)
    soc = models.FloatField(null=True, blank=True)
    gids = models.IntegerField(null=True, blank=True)
    odo_km = models.FloatField(null=True, blank=True)
    trip_number = models.IntegerField(null=True, blank=True)
    seq = models.IntegerField(null=True, blank=True)
    power_sw = models.IntegerField(null=True, blank=True)
    bat_temp_c = models.FloatField(null=True, blank=True)
    amb_temp_c = models.FloatField(null=True, blank=True)

    class Meta:
        verbose_name = _("LeafSpy reading")
        indexes = [models.Index(fields=["car", "received_at"])]
        ordering = ["received_at", "id"]
