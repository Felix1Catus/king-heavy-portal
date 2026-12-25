"""Consent jobs."""

from procrastinate.contrib.django import app

from . import services


@app.task(name="consent.send_confirmation")
def send_confirmation(event_id):
    """Task D1 sends the confirmation here. Until then none can go, which is a failed one."""
    services.confirmation_failed(event_id)
