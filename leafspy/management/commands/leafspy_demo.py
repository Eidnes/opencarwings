from django.conf import settings
from django.core.management.base import BaseCommand

from leafspy.demo import seed_demo


class Command(BaseCommand):
    help = "Create or reset the read-only demo account (LEAFSPY_DEMO_USERNAME) with LeafSpy demo trips."

    def handle(self, *args, **options):
        car = seed_demo()
        if car is None:
            self.stdout.write("LEAFSPY_DEMO_USERNAME is not set; no demo account.")
        else:
            self.stdout.write(f"Demo account '{settings.LEAFSPY_DEMO_USERNAME}' ready, car {car.vin}, "
                              f"{car.leafspy_readings.count()} readings.")
