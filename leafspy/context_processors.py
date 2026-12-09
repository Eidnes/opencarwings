from . import conf


def leafspy(request):
    """Lets upstream templates show the LeafSpy links only when the feature is on."""
    return {"LEAFSPY_UPLOAD_ENABLED": conf.enabled()}
