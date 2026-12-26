"""Consent jobs: the confirmation an offers tick asks for, and the welcome after a YES."""

from procrastinate.contrib.django import app

from . import confirmations


@app.task(name="consent.send_confirmation")
def send_confirmation(event_id):
    """Safe to run again: one message for one tick."""
    confirmations.send_for(event_id)
