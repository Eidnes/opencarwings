"""Clear the LeafSpy secret and readings when a car changes owner, so the
previous owner's phone can't keep adding data to the new owner's car and
the previous owner's GPS tracks don't pass to the new owner."""
from django.db.models.signals import pre_save
from django.dispatch import receiver

from db.models import Car


@receiver(pre_save, sender=Car)
def clear_leafspy_on_owner_change(sender, instance: Car, **kwargs):
    if instance.pk is None or kwargs.get("raw"):
        return
    previous_owner_id = Car.objects.filter(pk=instance.pk).values_list("owner_id", flat=True).first()
    if previous_owner_id is not None and previous_owner_id != instance.owner_id:
        from .models import LeafSpyDevice, LeafSpyReading
        LeafSpyDevice.objects.filter(car_id=instance.pk).delete()
        LeafSpyReading.objects.filter(car_id=instance.pk).delete()
