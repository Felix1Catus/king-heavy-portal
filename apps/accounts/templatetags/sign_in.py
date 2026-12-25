from django import template

from apps.accounts import middleware

register = template.Library()


@register.filter
def must_set_up(user):
    """True while the portal would send this person back to set up an authenticator app."""
    return user.is_authenticated and middleware.must_set_up(user)
