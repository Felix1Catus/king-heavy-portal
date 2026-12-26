"""Told when an address opts out, confirms or has an opt-out lifted, inside the transaction that
records it."""

from django.dispatch import Signal

# Sent with suppression=: the Suppression now standing (new or already there).
withdrawn = Signal()

# Sent with event=: the CONFIRMED ConsentEvent of an address that said yes to offers, and asked=:
# the REQUESTED event whose confirmation was answered.
confirmed = Signal()

# Sent with suppression=: the Suppression that was just ended.
lifted = Signal()
