"""The flow's actions: texts and emails attached to a button or a step (chat.md section 4).

The chat service records the `ActionRun` and defers `run_flow_action` in its own transaction, so
nothing is rendered or sent while a visitor waits, and nothing here can lose a lead or break a
chat. `create_lead` and `handover` are not here: the engine and the service do them at once.

Every message goes through `send.queue`, so test mode, opt-outs and the visitor rules of gate.py
apply. One that cannot be made is kept as a failed message with the reason.
"""

import logging
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from procrastinate.contrib.django import app

from apps.accounts.models import User
from apps.catalog.models import Attachment, Equipment
from apps.core import jobs, normalize
from apps.core.models import Channel, SiteSettings, TestAddress
from apps.leads import alerts
from apps.leads.models import Lead
from apps.messaging import send
from apps.messaging.models import Message, Template
from apps.messaging.render import MergeError, render, render_subject
from chatengine.graph import load_graph

from .models import ChatSession

logger = logging.getLogger(__name__)

SENDS = ("send_email", "send_sms", "notify_team")
HELD = "(Test mode is on, so only addresses on the test list would get it.)"
VISITOR_NAME = 40  # characters of a typed name that a message to a visitor may repeat
# What `notify_team` says when the action has no words of its own.
TEAM_SUBJECT = "Chat: {name|a visitor}"
TEAM_BODY = (
    "A chat reached a step that tells the team.\n\n"
    "Name: {name|not given}\nPhone: {phone|not given}\nMachine: {machine|not chosen}\n\n{lead_link}"
)


class NotSendable(Exception):
    """Why this message cannot be made, as the short reason kept on it."""


def find(graph, action_id):
    """(action, is it a quote end's own, so it runs after Confirm) or None."""
    for step in graph.steps.values():
        quote_end = step.kind == "end" and step.mode != "close"
        for action in step.actions:
            if action.id == action_id:
                return action, quote_end
        for button in step.buttons:
            for action in button.actions:
                if action.id == action_id:
                    return action, False
    return None


def run_action(session_id, action_id, lead_id=None):
    """Make the messages of one action of one chat. Safe to run again: each has its own key."""
    session = ChatSession.objects.select_related("flow_version").filter(pk=session_id).first()
    if session is None:
        return
    found = find(load_graph(session.flow_version.graph), action_id)
    if found is None or found[0].type not in SENDS:
        logger.error("chat %s: no sending action %s in its flow", session_id, action_id)
        return
    action, at_confirm = found
    lead = (
        Lead.objects.select_related("equipment")
        .prefetch_related("attachments")
        .filter(**({"pk": lead_id} if lead_id else {"chat_session": session}))
        .first()
    )
    site = SiteSettings.load()
    channel = Channel.SMS if action.type == "send_sms" else Channel.EMAIL
    to = action.to or {}
    kind = to.get("kind") or ("all_users" if action.type == "notify_team" else "")
    prefix = f"act:{session.pk}:{action.id}"
    if kind == "visitor":
        _tell_visitor(prefix, session, action, at_confirm, channel, lead, site)
    else:
        _tell_team(prefix, session, action, kind, to.get("value", ""), channel, lead, site)


def _values(session, lead, site):
    """What the merge fields are filled with: the lead, or before there is one, the answers."""
    if lead:
        return alerts._values(lead, site)
    answers = session.state.get("answers", {})
    name = answers.get("name", "")
    codes = answers.get("attachments", [])
    machine = Equipment.objects.filter(code=answers.get("machine", "")).first()

    def when(key):
        if not answers.get(key):
            return ""
        moment = datetime.fromisoformat(answers[key]).astimezone(ZoneInfo(site.business_tz))
        return moment.strftime("%a %b %-d, %-I:%M %p")

    return {
        "first_name": name.split()[0] if name.split() else "",
        "name": name,
        "phone": alerts._readable(answers.get("phone", "")),
        "email": answers.get("email", ""),
        "notes": answers.get("note", ""),
        "source": _source(session).label,
        "machine": machine.name if machine else "",
        "attachments": ", ".join(
            Attachment.objects.filter(code__in=codes).values_list("name", flat=True)
        ),
        "zip": answers.get("zip", ""),
        "start": when("start_at"),
        "end": when("return_at"),
        "operator": {"yes": "Yes", "no": "No"}.get(
            answers.get("operator"), answers.get("operator", "")
        ),
        "delivery": dict(Lead.Fulfilment.choices).get(answers.get("delivery"), ""),
    }


def _source(session):
    """Where this chat's lead comes from. The editor's test chat passes no channel."""
    messenger = getattr(session, "channel", "") == ChatSession.Channel.MESSENGER
    return Lead.Source.MESSENGER if messenger else Lead.Source.CHAT


def _words(channel, subject, body, values):
    if not body.strip():
        raise NotSendable("empty_message")
    try:
        text = render(body, values)
        if channel == Channel.SMS:
            return "", text
        return render_subject(subject, values) or "King Heavy Equipment", text
    except MergeError:
        raise NotSendable("bad_field") from None


def _deliver(channel, category, address, key, words, refused="", **links):
    """Queue one message, or keep it as failed. One failure never stops the others."""
    try:
        if refused:
            raise NotSendable(refused)
        with transaction.atomic():
            subject, body = words()
            send.queue(channel, category, address, key, body, subject=subject, **links)
    except Exception as error:  # whatever it is, the others must still be told
        reason = str(error) if isinstance(error, NotSendable) else type(error).__name__
        logger.warning("action message %s failed: %s", key.rsplit(":", 1)[0], reason)
        send.refuse(channel, category, address, key, reason, **links)


def _tell_visitor(prefix, session, action, at_confirm, channel, lead, site):
    """An Admin's visitor template to the number or address given in this chat, after Confirm.

    The gate then asks for the quote box of this chat (texts), and applies the caps and opt-outs.
    """
    answers = session.state.get("answers", {})
    address = answers.get("phone" if channel == Channel.SMS else "email", "")
    pk = str(action.template)
    template = (
        Template.objects.filter(
            pk=int(pk), category=Template.Category.VISITOR, channel=channel
        ).first()
        if pk.isdecimal()
        else None
    )
    refused = ""
    if not (at_confirm and session.status == ChatSession.Status.CONFIRMED):
        refused = "not_confirmed"
    elif not address:
        refused = "no_address"
    elif template is None:
        refused = "no_template"

    def words():
        values = _for_visitor(_values(session, lead, site))
        return _words(channel, template.subject, template.body, values)

    _deliver(
        channel,
        Message.Category.VISITOR,
        address,
        f"{prefix}:{address or 'visitor'}",
        words,
        refused,
        contact=lead.contact if lead else None,
        chat_session=session,
    )


def _for_visitor(values):
    """What may be filled into a message to a visitor.

    The number or address is whatever was typed, so it may be a stranger's: typed words must not
    travel to it from our own domain. The note is left out, and a name keeps letters only, which
    cannot make a link or an address. The link to the lead is for our own people.
    """
    name = "".join(c if c.isalpha() or c in " '\u2019-" else " " for c in values.get("name", ""))
    name = " ".join(name.split())[:VISITOR_NAME].strip()
    first = name.split()[0] if name else ""
    return values | {"name": name, "first_name": first, "notes": "", "lead_link": ""}


def recipients(kind, value, channel, site):
    """[(key part, address, why not)] at the time of sending.

    `value` is a role's name, a user's id or email, or the custom address. A user, a role and all
    users mean active staff accounts only; a text goes only to those with a mobile number and a
    dated agreement to get texts.
    """
    value = str(value or "").strip()
    if kind == "main_number":
        if channel != Channel.SMS:
            return [("main", "", "main_number_is_text_only")]
        number = site.alert_main_number
        tested = number and site.alert_main_number_tested_at
        return [(number or "main", number, "" if tested else "main_number_untested")]
    if kind == "custom":
        address = normalize.email(value)
        if channel == Channel.SMS:
            parsed = normalize.phone(value)
            address = parsed.e164 if parsed else None
        return [(address or "custom", address or value, "" if address else "bad_address")]

    users = User.objects.filter(is_active=True, is_staff=True).order_by("pk")
    if kind == "role":
        users = users.filter(groups__name__iexact=value)
    elif kind == "user":
        if value.isdecimal():
            users = users.filter(pk=int(value))
        else:
            users = users.filter(email__iexact=value)
    elif kind != "all_users":
        return [("nobody", "", "no_recipient")]

    found = {}
    for user in users:
        if channel == Channel.EMAIL:
            found.setdefault(user.email, (user.email, user.email, ""))
        elif user.mobile and user.sms_agreed_at:
            found.setdefault(user.mobile, (user.mobile, user.mobile, ""))
        else:
            found[f"user-{user.pk}"] = (f"user-{user.pk}", user.mobile, "no_staff_agreement")
    return list(found.values()) or [("nobody", "", "no_recipient")]


def preview(action, answers, site):
    """What an action would send, in words, for the editor's test chat. Reads only."""
    channel = Channel.SMS if action.type == "send_sms" else Channel.EMAIL
    to = action.to or {}
    kind = to.get("kind") or ("all_users" if action.type == "notify_team" else "")
    value = str(to.get("value", ""))
    values = _values(SimpleNamespace(state={"answers": answers}), None, site)
    subject, body, problems = action.subject, action.body, []
    held = False  # by test mode
    if kind == "visitor":
        pk = str(action.template)
        template = (
            Template.objects.filter(
                pk=int(pk), category=Template.Category.VISITOR, channel=channel
            ).first()
            if pk.isdecimal()
            else None
        )
        address = answers.get("phone" if channel == Channel.SMS else "email", "")
        who = f"the customer ({address})" if address else "the customer"
        subject, body = (template.subject, template.body) if template else ("", "")
        values = _for_visitor(values)
        if not address:
            problems.append("no_address")
    else:
        if action.type == "notify_team":
            subject, body = subject or TEAM_SUBJECT, body or TEAM_BODY
        values["lead_link"] = settings.PUBLIC_BASE_URL + reverse("admin:leads_lead_changelist")
        found = recipients(kind, value, channel, site)
        problems += sorted({why for _, _, why in found if why})
        held = (site.test_mode or settings.FORCE_TEST_MODE) and any(
            not why and not TestAddress.has(channel, address) for _, address, why in found
        )
        who = _called(kind, value)
    verb = "text" if channel == Channel.SMS else "email"
    try:
        subject, body = _words(channel, subject, body, values)
    except NotSendable as error:
        problems.append(str(error))
        subject, body = "", ""
    text = f"Would {verb} {who}" + (f": {subject}" if subject else ":")
    if body:
        text += f"\n{body}"
    if problems:
        text += f"\n(Would not reach everyone: {', '.join(problems).replace('_', ' ')}.)"
    if held:
        text += f"\n{HELD}"
    return text


def _called(kind, value):
    if kind == "role":
        name = value.strip().title()
        return name if name == "Staff" else f"{name}s"
    if kind == "user":
        by = {"pk": int(value)} if value.isdecimal() else {"email__iexact": value}
        user = User.objects.filter(**by).first()
        return (user.get_full_name() or user.email) if user else "a removed user"
    if kind == "custom":
        return value
    return {"all_users": "all users", "main_number": "the main alert number"}.get(kind, "nobody")


def _tell_team(prefix, session, action, kind, value, channel, lead, site):
    subject, body = action.subject, action.body
    if action.type == "notify_team":
        subject, body = subject or TEAM_SUBJECT, body or TEAM_BODY

    def words():
        values = _values(session, lead, site)
        if lead is None:
            values["lead_link"] = settings.PUBLIC_BASE_URL + reverse("admin:leads_lead_changelist")
        return _words(channel, subject, body, values)

    for part, address, refused in recipients(kind, value, channel, site):
        _deliver(
            channel,
            Message.Category.STAFF,
            address,
            f"{prefix}:{part}"[:400],
            words,
            refused,
            chat_session=session,
        )


@app.task(name="chat.run_action", queue="alerts", retry=jobs.Ladder())
def run_flow_action(session_id, action_id):
    try:
        run_action(session_id, action_id)
    except Exception as error:  # the database, say: try again later
        logger.error("chat %s action %s: %s", session_id, action_id, type(error).__name__)
        raise jobs.Transient(f"action {action_id} of chat {session_id}") from None
