"""What follows from a new authenticator app."""

from allauth.mfa.models import Authenticator
from django.contrib.sessions.models import Session

from apps.core import activity


def end_other_sessions(user, keep):
    """Sign `user` out everywhere but the session `keep`.

    Whoever got in with the password alone must not stay in once the app is asked for.
    """
    # Django keeps no index of sessions by person; a handful of staff makes reading them all cheap.
    for session in Session.objects.all().iterator():
        if session.session_key != keep and session.get_decoded().get("_auth_user_id") == str(
            user.pk
        ):
            session.delete()


def authenticator_added(sender, request, user, authenticator, **kwargs):
    """Ask again after a later removal, end other sessions, and leave a trace of who did it."""
    from apps.core.admin import tell_owner  # admin modules load after every app is ready

    if authenticator.type != Authenticator.Type.TOTP:  # also sent for the recovery codes
        return
    user.skipped_authenticator_at = None
    user.save(update_fields=["skipped_authenticator_at"])
    end_other_sessions(user, keep=request.session.session_key)
    activity.log("authenticator.added", request=request, obj=user)
    tell_owner(
        "An authenticator app was added",
        f"An authenticator app was added to the account {user.email}. If that was not expected, "
        "delete it under Authenticator apps and change that password.",
    )
