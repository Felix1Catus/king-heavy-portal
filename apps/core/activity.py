"""The activity log: logins, imports, sends, publishes and settings changes."""

import ipaddress

from django.conf import settings

from .models import ActivityEvent


def client_ip(request):
    """The visitor's address: what our own proxy added last, else the peer."""
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded and settings.ALLAUTH_TRUSTED_PROXY_COUNT:
        address = forwarded.split(",")[-1].strip()
    else:
        address = request.META.get("REMOTE_ADDR", "")
    try:
        return str(ipaddress.ip_address(address))
    except ValueError:
        return None


def log(verb, *, request=None, actor=None, obj=None, **data):
    """Record that `actor` (or the request's user) did `verb`, perhaps to `obj`.

    Never put a secret in `data`.
    """
    if actor is None and request is not None and request.user.is_authenticated:
        actor = request.user
    return ActivityEvent.objects.create(
        actor=actor,
        verb=verb,
        object_type=obj._meta.label_lower if obj is not None else "",
        object_id=str(obj.pk) if obj is not None else "",
        data=data,
        ip=client_ip(request) if request is not None else None,
    )


def hidden(value):
    """What the change history holds in place of a value it must not keep."""
    return "(blank)" if value in ("", "None", "[]") else "(hidden)"


def record_login(sender, request, user, **kwargs):
    """user_logged_in receiver. It fires once the second code, if any, has been accepted."""
    log("login", request=request, actor=user)
