"""LeafSpy upload: accept readings from the LeafSpy phone app's built-in
"Server" option and show them as GPS-tracked trips.

LeafSpy can't be changed, so the ingest endpoint speaks its existing REST
format (an HTTP GET with user/pass/VIN and ~27 readings, answered with
"status":"0"). Each car gets its own server-generated device secret, which
only the owner can enable, regenerate or disable, and which is cleared when
the car changes owner. Everything is off unless LEAFSPY_UPLOAD_ENABLED is set.

Kept in its own app (own models and migrations) so it touches as few
upstream files as possible.
"""
