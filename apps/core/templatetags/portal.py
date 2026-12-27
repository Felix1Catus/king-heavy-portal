"""The trail above every staff page: Home, the section, the list, then the record or the action."""

from django import template
from django.urls import NoReverseMatch, reverse

from apps.core import navigation

register = template.Library()

# Django's pages about a record or a list, named after them in the trail.
ACTIONS = {"history": "History", "delete": "Delete", "export": "Export"}


def _link(name, *args):
    try:
        return reverse(f"admin:{name}", args=args)
    except NoReverseMatch:
        return ""


@register.simple_tag(takes_context=True)
def trail(context):
    """(title, address) pairs; the last one, the page itself, has no address."""
    home = reverse("admin:index")
    if context["request"].path == home:
        return [("Home", "")]
    parts = [("Home", home)]
    opts = context.get("opts")
    if not opts and (model_admin := context.get("model_admin")):
        opts = model_admin.model._meta
    record = context.get("original") or context.get("object")
    if getattr(context.get("view"), "own_menu_entry", False):
        section = navigation.section_of(opts)
        parts.append((navigation.SECTIONS[section], f"{home}#{section}"))
        opts = None
    if opts:
        section = navigation.section_of(opts)
        parts.append((navigation.SECTIONS[section], f"{home}#{section}"))
        base = f"{opts.app_label}_{opts.model_name}"
        parts.append((opts.verbose_name_plural, _link(f"{base}_changelist")))
        # Company settings is a single row: its record would only repeat the name.
        if record is not None and hasattr(record, "pk") and opts.model_name != "sitesettings":
            parts.append((str(record), _link(f"{base}_change", record.pk)))
        elif context.get("add"):
            parts.append(("Add", ""))
        page = context["request"].resolver_match.url_name.removeprefix(f"{base}_")
        if page in ACTIONS:
            parts.append((ACTIONS[page], ""))
    # A page of our own, or one with no model (change password): its title ends the trail.
    title = getattr(context.get("view"), "title", None) or (None if opts else context.get("title"))
    if title:
        parts.append((title, ""))
    parts[-1] = (parts[-1][0], "")
    return parts
