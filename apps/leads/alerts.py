"""Telling the team about leads (backend.md section 8). Runs in jobs, never in a lead's save.

Every active staff user and every extra address gets an email, and the main number a text. Each one
is on its own: a failure is recorded as a failed alert, with the reason, and the rest still go.
"""

import logging
import uuid
from datetime import timedelta
from zoneinfo import ZoneInfo

import phonenumbers
from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.core.models import Channel, SiteSettings
from apps.messaging import send
from apps.messaging.models import Message, Template
from apps.messaging.render import MergeError, render, render_subject

from .models import Alert, Lead

logger = logging.getLogger(__name__)

# A reminder is for a lead that has just been missed, not for old ones found later.
REMIND_WITHIN = timedelta(days=3)

# Used when the template has been deleted or cannot be filled in.
BUILT_IN = {
    Channel.SMS: ("", "New lead: {name|no name}, {phone|no phone}. {lead_link}"),
    Channel.EMAIL: (
        "New lead: {name|no name}",
        "A new lead came in.\n\nName: {name|not given}\nPhone: {phone|not given}\n\n{lead_link}",
    ),
}
TEMPLATE_KEYS = {
    Channel.SMS: Template.Key.LEAD_ALERT_SMS,
    Channel.EMAIL: Template.Key.LEAD_ALERT_EMAIL,
}


def _link(name, *args):
    return settings.PUBLIC_BASE_URL + reverse(name, args=args)


def _readable(phone):
    """(904) 555-0142, or as stored when it is not a US number."""
    try:
        number = phonenumbers.parse(phone, "US")
    except phonenumbers.NumberParseException:
        return phone
    if number.country_code != 1 or not phonenumbers.is_valid_number(number):
        return phone
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.NATIONAL)


def _values(lead, site):
    def when(moment):
        if not moment:
            return ""
        return moment.astimezone(ZoneInfo(site.business_tz)).strftime("%a %b %-d, %-I:%M %p")

    return {
        "first_name": lead.name.split()[0] if lead.name.split() else "",
        "name": lead.name,
        "phone": _readable(lead.phone),
        "email": lead.email,
        "notes": lead.job_notes,
        "source": lead.get_source_display(),
        "machine": lead.equipment.name if lead.equipment else "",
        "attachments": ", ".join(a.name for a in lead.attachments.all()),
        "zip": lead.zip,
        "start": when(lead.start_at),
        "end": when(lead.end_at),
        "operator": {"yes": "Yes", "no": "No"}.get(lead.operator, lead.operator),
        "delivery": lead.get_fulfilment_display(),
        "lead_link": _link("admin:leads_lead_change", lead.pk),
    }


def _wording(channel, values):
    """(subject, body) from the template, else the built-in words."""
    template = Template.objects.filter(system_key=TEMPLATE_KEYS[channel]).first()
    if template:
        try:
            return render_subject(template.subject, values), render(template.body, values)
        except MergeError:
            logger.warning("alert template %s cannot be filled in", template.pk)
    subject, body = BUILT_IN[channel]
    return render_subject(subject, values), render(body, values)


def recipients(site):
    """(channel, address) of everyone told by email, then the main number's text."""
    emails = [
        *User.objects.filter(is_active=True, is_staff=True)
        .order_by("pk")
        .values_list("email", flat=True)
    ]
    emails += site.alert_extra_emails or []
    unique = {address.strip().casefold(): address for address in emails if address}
    return [(Channel.EMAIL, a) for a in unique.values()] + [(Channel.SMS, site.alert_main_number)]


def _failed(key, lead, kind, channel, address, reason):
    Alert.objects.get_or_create(
        dedupe_key=key,
        defaults={
            "lead": lead,
            "kind": kind,
            "channel": channel,
            "address": address[:254],
            "status": Alert.Status.FAILED,
            "reason": reason[:60],
        },
    )


def _queue(key, lead, kind, channel, address, subject, body, category=Message.Category.STAFF):
    """One Message and its Alert. Both or neither."""
    with transaction.atomic():
        if Alert.objects.filter(dedupe_key=key).exists():
            return
        system_key = TEMPLATE_KEYS[channel]
        message = send.queue(
            channel, category, address, key, body, subject=subject, system_key=system_key
        )
        Alert.objects.create(
            dedupe_key=key,
            lead=lead,
            kind=kind,
            channel=channel,
            address=message.to_address,
            message=message,
        )


def _tell_everyone(prefix, lead, kind, wording, site):
    """`wording(channel)` gives (subject, body). One failure never stops the others."""
    for channel, address in recipients(site):
        key = f"{prefix}:{channel}:{address or 'main'}"[:400]
        if channel == Channel.SMS and not (address and site.alert_main_number_tested_at):
            _failed(key, lead, kind, channel, address, "main_number_untested")
            continue
        try:
            with transaction.atomic():
                _queue(key, lead, kind, channel, address, *wording(channel))
        except Exception as error:  # whatever it is, the others must still be told
            logger.error("alert %s for lead %s: %s", kind, lead and lead.pk, type(error).__name__)
            _failed(key, lead, kind, channel, address, type(error).__name__)


LEADS_TAB = ("Open the Leads tab", "admin:leads_lead_changelist")
MESSENGER_LIST = ("Open Messenger chats", "admin:messenger_messengerthread_changelist")


def _bundle(what, site, text, where=LEADS_TAB):
    """One message for a whole hour's flood, instead of one for every lead."""
    prefix = f"alert:{what}:{timezone.now():%Y%m%d%H}"
    body = f"{text} {where[0]}: {_link(where[1])}"
    _tell_everyone(
        prefix, None, Alert.Kind.BUNDLE, lambda channel: (_subject(channel, text), body), site
    )


def _subject(channel, text):
    return text if channel == Channel.EMAIL else ""


def _last_hour(field):
    return Lead.objects.filter(**{f"{field}__gte": timezone.now() - timedelta(hours=1)}).count()


def _with_details(pk):
    return Lead.objects.select_related("equipment").prefetch_related("attachments").filter(pk=pk)


def tell_team(key, text, *, many=False):
    """Tell everyone about somebody who is no lead yet, such as a Messenger chat left waiting.

    `many` sends one summary for the hour instead, when the caller has already told of too many.
    """
    site = SiteSettings.load()
    if many:
        words = "Many Messenger chats are waiting for an answer."
        _bundle("bundle-inbox", site, words, MESSENGER_LIST)
        return
    body = f"{text} {_link(MESSENGER_LIST[1])}"
    _tell_everyone(
        f"alert:inbox:{key}",
        None,
        Alert.Kind.INBOX,
        lambda channel: (_subject(channel, text), body),
        site,
    )


def alert_new_lead(lead_id):
    """Once per lead. `alert_queued_at` is set last, so a run that died is done again."""
    lead = _with_details(lead_id).first()
    if lead is None or lead.alert_queued_at:
        return
    site = SiteSettings.load()
    if _last_hour("alert_queued_at") >= site.alert_bundle_over_per_hour:
        _bundle("bundle", site, f"More than {site.alert_bundle_over_per_hour} new leads this hour.")
    else:
        flag = ""
        if lead.wants_person:
            flag = "WANTS A PERSON: "
        elif lead.unfinished_chat:
            flag = "UNFINISHED CHAT: "
        wording = _prefixed(flag, _values(lead, site))
        _tell_everyone(f"alert:{lead.pk}", lead, Alert.Kind.NEW_LEAD, wording, site)
    Lead.objects.filter(pk=lead.pk, alert_queued_at=None).update(alert_queued_at=timezone.now())


# What a second alert says first.
NEWS = {"person": "NOW WANTS A PERSON: ", "complete": "REQUEST NOW SENT: "}


def alert_again(lead_id, news):
    """A lead the team heard of while unfinished has asked for a person or sent the request.

    Once for each: the dedupe key holds `news`.
    """
    lead = _with_details(lead_id).first()
    if lead is None:
        return
    if not lead.alert_queued_at:  # the first alert has not gone, and will say it
        alert_new_lead(lead_id)
        return
    site = SiteSettings.load()
    if _last_hour("alert_queued_at") >= site.alert_bundle_over_per_hour:
        _bundle("bundle", site, f"More than {site.alert_bundle_over_per_hour} new leads this hour.")
        return
    _tell_everyone(
        f"alert:{lead.pk}:{news}",
        lead,
        Alert.Kind.UPDATE,
        _prefixed(NEWS[news], _values(lead, site)),
        site,
    )


def _prefixed(warning, values):
    """The usual wording with `warning` in front."""

    def wording(channel):
        subject, body = _wording(channel, values)
        return _subject(channel, warning + subject), warning + body

    return wording


def open_now(site, moment=None):
    """Within business hours, which may run past midnight."""
    now = (moment or timezone.now()).astimezone(ZoneInfo(site.business_tz)).time()
    opens, closes = site.business_open, site.business_close
    if opens <= closes:
        return opens <= now < closes
    return now >= opens or now < closes


def remind_uncontacted():
    """Alert once more about each new lead nobody has contacted in time."""
    site = SiteSettings.load()
    if not site.follow_up_reminder_minutes or not open_now(site):
        return
    now = timezone.now()
    due = Lead.objects.filter(
        Lead.uncontacted(),
        status=Lead.Status.NEW,  # "Could not reach" means somebody has tried
        reminded_at=None,
        alert_queued_at__lte=now - timedelta(minutes=site.follow_up_reminder_minutes),
        alert_queued_at__gte=now - REMIND_WITHIN,
    )
    for pk in list(due.order_by("alert_queued_at").values_list("pk", flat=True)):
        with transaction.atomic():
            # Held, so that "Mark contacted" and this never cross.
            if not due.filter(pk=pk).select_for_update(skip_locked=True).first():
                continue
            _remind(_with_details(pk).get(), site)
            Lead.objects.filter(pk=pk).update(reminded_at=timezone.now())


def _remind(lead, site):
    if _last_hour("reminded_at") >= site.alert_bundle_over_per_hour:
        _bundle("bundle-reminder", site, "Many leads are still not contacted.")
        return
    wording = _prefixed("NOT CONTACTED YET: ", _values(lead, site))
    _tell_everyone(f"alert:{lead.pk}:reminder", lead, Alert.Kind.REMINDER, wording, site)


def send_test(user):
    """A test email to whoever asks and a test text to the main number."""
    site = SiteSettings.load()
    run = uuid.uuid4()
    text = f"Test alert from the portal. {_link('admin:leads_alert_changelist')}"
    targets = [(Channel.EMAIL, user.email)]
    if site.alert_main_number:
        targets.append((Channel.SMS, site.alert_main_number))
    for channel, address in targets:
        subject = _subject(channel, "Test alert from the portal")
        key = f"test:{run}:{channel}"
        _queue(key, None, Alert.Kind.TEST, channel, address, subject, text, Message.Category.TEST)
    return len(targets)


def settled(sender, message, **kwargs):
    """A message's fate changed: its alert follows. A test text that goes proves the number."""
    status = {
        Message.Status.SENT: Alert.Status.SENT,
        Message.Status.DELIVERED: Alert.Status.DELIVERED,
    }.get(message.status, Alert.Status.FAILED)
    reason = message.reason if status == Alert.Status.FAILED else ""
    alerts = Alert.objects.filter(message_id=message.pk)
    if not alerts.update(status=status, reason=reason):
        return
    proven = alerts.filter(kind=Alert.Kind.TEST, channel=Channel.SMS)
    if status != Alert.Status.FAILED and proven.exists():
        SiteSettings.objects.filter(alert_main_number=message.to_address).update(
            alert_main_number_tested_at=timezone.now()
        )
