from django import template

from .. import conf
from ..models import LeafSpyReading
from ..trips import compute_trips

register = template.Library()


@register.inclusion_tag("leafspy/_journal_trips.html")
def leafspy_journal_trips(car, limit=5):
    """The latest LeafSpy trips, for the Vehicle journal's Trips tab. That tab
    otherwise only lists TCU (CRM) trips, so a car without a TCU online shows
    nothing there. Callers already require read_probe, like the trip pages."""
    if not conf.enabled():
        return {"trips": []}
    readings = list(LeafSpyReading.objects.filter(car=car).order_by("received_at", "id"))
    trips = list(reversed(compute_trips(readings)))
    return {"car": car, "trips": trips[:limit], "count": len(trips)}
