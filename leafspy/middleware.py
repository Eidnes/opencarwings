"""Read-only public demo account (LEAFSPY_DEMO_USERNAME).

Every state-changing request from the demo session is refused, except
signing in and out. It's an allow-list, so new upstream POST views are
covered without changes here. The demo account also can't obtain API
tokens (JWT), so it has no way around the session check; it never has an
API key either, because creating one is itself a refused POST.
"""
import json

from django.conf import settings
from django.contrib import messages
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import redirect
from django.utils.http import url_has_allowed_host_and_scheme

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
ALLOWED_PATHS = ("/signin", "/signout")


def demo_username() -> str | None:
    return getattr(settings, "LEAFSPY_DEMO_USERNAME", None) or None


def is_demo(user) -> bool:
    name = demo_username()
    return bool(name and getattr(user, "is_authenticated", False) and user.username == name)


class DemoReadOnlyMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        name = demo_username()
        if name and request.method not in SAFE_METHODS:
            if request.path.startswith("/api/token/obtain") and self._login_name(request) == name:
                return JsonResponse({"detail": "The demo account can only be used in the browser."}, status=403)
            if is_demo(getattr(request, "user", None)) and not request.path.startswith(ALLOWED_PATHS):
                return self._refuse(request)
        return self.get_response(request)

    @staticmethod
    def _login_name(request) -> str | None:
        if request.content_type == "application/json":
            try:
                return json.loads(request.body or b"{}").get("username")
            except (ValueError, AttributeError):
                return None
        return request.POST.get("username")

    @staticmethod
    def _refuse(request):
        if request.path.startswith("/api/"):
            return JsonResponse({"detail": "The demo account is read-only."}, status=403)
        messages.warning(request, "The demo account is read-only.")
        back = request.META.get("HTTP_REFERER", "")
        if back and url_has_allowed_host_and_scheme(back, {request.get_host()}, request.is_secure()):
            return redirect(back)
        return HttpResponseForbidden("The demo account is read-only.")
