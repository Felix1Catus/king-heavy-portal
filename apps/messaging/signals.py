"""Told whenever a message's fate changes, inside the transaction that records it."""

from django.dispatch import Signal

# Sent with message=: sent, delivered, failed, bounced, unknown or blocked.
settled = Signal()

# Sent with inbound=: every new InboundMessage, after it has been acted on (a STOP included).
replied = Signal()
