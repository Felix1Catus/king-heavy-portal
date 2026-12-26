"""The website chat's one writer (chat.md section 4).

`start` and `submit` each do everything in one transaction, on a locked session row: run the
engine, store the state and the transcript, apply the effects and defer the jobs. So a double
tap gives one lead, and a failure leaves neither rows nor jobs. Nothing is rendered or sent here.
"""

import calendar
import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from django.utils.crypto import salted_hmac

from apps.catalog.models import Attachment, Equipment, ZipCode
from apps.consent import services as consent
from apps.consent.models import ConsentText
from apps.contacts.models import ContactMethod
from apps.core import jobs
from apps.core.models import SiteSettings
from apps.flows.models import CHAT, Flow
from apps.leads.models import Lead
from apps.leads.tasks import queue_alerts
from chatengine import engine
from chatengine.graph import load_graph
from chatengine.types import Box, Catalog, Consent, RecordConsent, Run, SaveLead, Say, View

from .actions import run_flow_action
from .models import ActionRun, ChatMessage, ChatSession

IDLE = timedelta(hours=24)
TRACKING = (
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "gclid",
    "gbraid",  # Google's click ids from iPhones
    "wbraid",
    "fbclid",
)
STOPPED = "You replied STOP to our texts before. To get them again, text START to us."


@dataclass(frozen=True)
class Turn:
    """What the page needs after one request."""

    session: ChatSession
    view: View
    lines: tuple[ChatMessage, ...]  # to add to the transcript; all of it after a reload
    errors: dict  # fields refused; B9 counts these against the session's limit
    token: str = ""  # set by `start` only: it is not stored and cannot be read again


def boxes_shown():
    """The quote box, and each offers box only while its confirmation can be sent."""
    keys = [ConsentText.Key.SMS_QUOTE]
    if consent.offers_sms_available():
        keys.append(ConsentText.Key.SMS_MARKETING)
    if consent.offers_email_available():
        keys.append(ConsentText.Key.EMAIL_MARKETING)
    return keys


def catalog():
    """What the chat may offer today."""
    site = SiteSettings.load()
    machines = list(Equipment.objects.filter(active=True).prefetch_related("attachments"))
    boxes = []
    for key in boxes_shown():
        wording = (
            ConsentText.objects.filter(key=key, published_at__isnull=False)
            .order_by("-version")
            .first()
        )
        if wording:
            boxes.append(Box(wording.key, wording.version, wording.body))
    return Catalog(
        machines={m.code: m.name for m in machines},
        attachments=dict(Attachment.objects.filter(active=True).values_list("code", "name")),
        fits={m.code: frozenset(a.code for a in m.attachments.all()) for m in machines},
        zips=frozenset(ZipCode.objects.values_list("zip", flat=True)),
        consent=Consent(tuple(boxes)),
        office_phone=site.office_phone,
        tz=ZoneInfo(site.business_tz),
        business_open=site.business_open,
        business_close=site.business_close,
    )


def published():
    """The version new chats run on, or None."""
    flow = Flow.objects.select_related("published").filter(key=CHAT).first()
    return flow.published if flow else None


def first_screen(version):
    """The engine's opening result for the frame page. Writes nothing."""
    return engine.start(load_graph(version.graph), catalog(), timezone.now())


def _hash(token):
    return hashlib.sha256(str(token).encode()).hexdigest()


def _clean(text, most):
    """What a browser sent, cut to fit and without the character PostgreSQL cannot hold."""
    return str(text or "").replace("\x00", "")[:most]


def _open(version, graph, cat, now, **fields):
    """A new session on its first screen: (token, the engine's opening, the session)."""
    opening = engine.start(graph, cat, now)
    token = secrets.token_urlsafe(32)
    session = ChatSession.objects.create(
        token_hash=_hash(token),
        flow_version=version,
        state=engine.dump_state(opening.state),
        last_seen_at=now,
        expires_at=now + IDLE,
        **fields,
    )
    return token, opening, session


@transaction.atomic
def start(version_id, event, ip, user_agent="", page_url="", tracking=None):
    """A visitor's first event: make the session and apply it. None with no published flow.

    The caller has already checked that this is a person (task B9).
    """
    version = published()
    if version is None:
        return None
    graph, cat, now = load_graph(version.graph), catalog(), timezone.now()
    token, opening, session = _open(
        version,
        graph,
        cat,
        now,
        ip_hash=salted_hmac("chat.ip", ip, algorithm="sha256").hexdigest() if ip else "",
        page_url=_clean(page_url, 2000),
        tracking={k: _clean(v, 200) for k, v in (tracking or {}).items() if k in TRACKING},
    )
    lines = _apply(session, cat, opening, ip, user_agent)
    errors, view = {}, opening.view
    # An event from the screen of an older version could mean something else on this one.
    if str(version_id) == str(version.pk):
        result = engine.handle(graph, opening.state, event, cat, now)
        lines += _apply(session, cat, result, ip, user_agent)
        errors, view = result.errors, result.view
    return Turn(session, view, tuple(lines), errors, token)


@transaction.atomic
def start_on(channel, user_agent, tracking):
    """A chat that another channel carries, on its first screen. None with no published flow.

    Nobody holds its token: the channel keeps the session and calls `submit_to`.
    """
    version = published()
    if version is None:
        return None
    graph, cat, now = load_graph(version.graph), catalog(), timezone.now()
    _, opening, session = _open(
        version,
        graph,
        cat,
        now,
        channel=channel,
        tracking={k: _clean(v, 200) for k, v in tracking.items() if v},
    )
    lines = _apply(session, cat, opening, "", user_agent)
    return Turn(session, opening.view, tuple(lines), {})


def live(token):
    """The session this token may still act on, as a queryset."""
    return ChatSession.objects.filter(
        token_hash=_hash(token), expires_at__gt=timezone.now()
    ).exclude(status=ChatSession.Status.EXPIRED)


@transaction.atomic
def submit(token, event, ip, user_agent=""):
    """Apply one event. None if the token is unknown or the chat has timed out."""
    session = live(token).select_for_update().first()
    if session is None:
        return None
    return _step(session, event, ip, user_agent)


@transaction.atomic
def submit_to(session_pk, event, user_agent):
    """`submit` for a channel that keeps the session itself."""
    session = ChatSession.objects.select_for_update().filter(pk=session_pk).first()
    if session is None or session.expires_at <= timezone.now():
        return None
    return _step(session, event, "", user_agent)


def look(session):
    """The screen a session is on. Writes nothing."""
    graph = load_graph(session.flow_version.graph)
    return graph, engine.view(graph, engine.load_state(session.state), catalog())


def note_visitor(session, text):
    """Keep in the transcript something the visitor wrote that is no answer to the screen."""
    last = session.messages.aggregate(Max("n"))["n__max"] or 0
    ChatMessage.objects.create(
        session=session,
        n=last + 1,
        role=ChatMessage.Role.VISITOR,
        step=str(session.state.get("step", ""))[:20],
        text=_clean(text, 2000),
    )


def _step(session, event, ip, user_agent):
    # The version the chat began on, whatever has been published since.
    graph, cat, now = load_graph(session.flow_version.graph), catalog(), timezone.now()
    result = engine.handle(graph, engine.load_state(session.state), event, cat, now)
    session.last_seen_at, session.expires_at = now, now + IDLE
    lines = _apply(session, cat, result, ip, user_agent)
    return Turn(session, result.view, tuple(lines), result.errors)


def resume(token):
    """The transcript and current screen after a reload, or None. Writes nothing."""
    session = live(token).first()
    if session is None:
        return None
    graph = load_graph(session.flow_version.graph)
    view = engine.view(graph, engine.load_state(session.state), catalog())
    return Turn(session, view, tuple(session.messages.order_by("n")), {})


def _apply(session, cat, result, ip, user_agent):
    """Store the state, then do the effects in order. Returns the new transcript lines."""
    state, lines = result.state, []
    last = session.messages.aggregate(Max("n"))["n__max"] or 0

    def say(role, step, text):
        lines.append(
            ChatMessage(session=session, n=last + len(lines) + 1, role=role, step=step, text=text)
        )

    session.state = engine.dump_state(state)
    session.status = state.status
    session.phone = _clean(state.answers.get("phone"), 32)
    session.email = _clean(state.answers.get("email"), 254)
    session.save(update_fields=["state", "status", "phone", "email", "last_seen_at", "expires_at"])
    for effect in result.effects:
        match effect:
            case Say():
                say(effect.role, effect.step, effect.text)
            case RecordConsent():
                if _record_consent(session, state.answers, effect.boxes, ip, user_agent):
                    say(ChatMessage.Role.BOT, state.step, STOPPED)
            case SaveLead():
                _save_lead(session, cat, effect)
            case Run():
                # The row makes it once per chat; the job sends after this transaction.
                _, new = ActionRun.objects.get_or_create(
                    session=session, action_id=effect.action.id
                )
                if new:
                    jobs.defer(
                        run_flow_action,
                        session_id=session.pk,
                        action_id=effect.action.id,
                    )
    ChatMessage.objects.bulk_create(lines)
    return lines


def _record_consent(session, answers, boxes, ip, user_agent):
    """One consent record for each box shown. True if a standing STOP must be mentioned."""
    stopped = False
    for key, version, ticked in boxes:
        channel, purpose = ConsentText.COVERS[key]
        address = answers.get("phone" if channel == "sms" else "email")
        if not address:
            continue
        asked = consent.request(
            channel,
            address,
            purpose,
            consent.Source.CHAT,
            (key, version),
            ticked,
            ip=ip or None,
            user_agent=_clean(user_agent, 500),
            page_url=session.page_url,
            chat_session=session.pk,
        )
        stopped = stopped or asked.tell_start
    return stopped


def _match_contact(phone, email):
    """The contact who has exactly this phone, else this email."""
    for kind, value in ((ContactMethod.Kind.PHONE, phone), (ContactMethod.Kind.EMAIL, email)):
        if value:
            method = ContactMethod.objects.filter(kind=kind, value=value).first()
            if method:
                return method.contact_id
    return None


# The engine's answer names and the lead's text fields.
TEXT_FIELDS = {
    "name": "name",
    "phone": "phone",
    "email": "email",
    "operator": "operator",
    "delivery": "fulfilment",
    "zip": "zip",
    "note": "job_notes",
}


def _save_lead(session, cat, effect):
    """One lead per chat, filled in as answers arrive. A blank never replaces a filled field."""
    answers = effect.answers
    lead = Lead.objects.select_for_update().filter(chat_session=session).first()
    if lead is None:
        messenger = session.channel == ChatSession.Channel.MESSENGER
        source = Lead.Source.MESSENGER if messenger else Lead.Source.CHAT
        lead = Lead(chat_session=session, source=source)
    before = (lead.phone, lead.email)

    for key, field in TEXT_FIELDS.items():
        if answers.get(key):
            most = Lead._meta.get_field(field).max_length or 2000
            setattr(lead, field, _clean(answers[key], most))
    if not (lead.phone or lead.email):
        return
    if "zip" in answers:
        lead.zip_unknown = bool(cat.zips) and answers["zip"] not in cat.zips
    for key, field in (("start_at", "start_at"), ("return_at", "end_at")):
        if key in answers:
            setattr(lead, field, datetime.fromisoformat(answers[key]))
    # A later start can leave an earlier return behind, which the engine has already dropped.
    if "return_at" not in answers and lead.start_at and lead.end_at:
        if lead.end_at <= lead.start_at:
            lead.end_at = None
    if "machine" in answers:
        machine = Equipment.objects.filter(code=answers["machine"]).first()
        lead.equipment = machine or lead.equipment

    lead.flow_version_id = session.flow_version_id
    lead.page_url, lead.tracking = session.page_url, session.tracking
    now = timezone.now()
    news = ""  # what a team already alerted has not been told
    if effect.complete and not lead.complete and lead.alert_queued_at:
        news = "complete"
    if effect.complete and not lead.complete:
        lead.complete, lead.completed_at = True, now
    if effect.trigger == "handover":
        # The team already heard of the unfinished chat: tell them again, and mark it due.
        if lead.alert_queued_at and not lead.wants_person:
            news, lead.follow_up_at = "person", now
        lead.wants_person = True
    if lead.pk is None or (lead.phone, lead.email) != before:
        lead.contact_id = _match_contact(lead.phone, lead.email)
    lead.save()

    if "attachments" in answers:
        lead.attachments.set(Attachment.objects.filter(code__in=answers["attachments"]))
    elif "machine" in answers and lead.equipment:
        # Another machine was chosen: keep only what it takes.
        lead.attachments.set(lead.attachments.filter(equipment=lead.equipment))

    if effect.trigger in ("confirm", "handover"):
        extra = {"news": news} if news else {}
        jobs.defer(queue_alerts, opts={"lock": f"alerts:{lead.pk}"}, lead_id=lead.pk, **extra)


def expire():
    """Chats idle for a day are over. Their leads and alerts stay."""
    return ChatSession.objects.filter(
        status=ChatSession.Status.OPEN, expires_at__lte=timezone.now()
    ).update(status=ChatSession.Status.EXPIRED)


def _months_before(moment, months):
    year, month = divmod(moment.year * 12 + moment.month - 1 - months, 12)
    day = min(moment.day, calendar.monthrange(year, month + 1)[1])
    return moment.replace(year=year, month=month + 1, day=day)


def purge():
    """Delete chats, with their transcripts, past the retention setting. Leads stay."""
    before = _months_before(timezone.now(), SiteSettings.load().chat_retention_months)
    return ChatSession.objects.filter(last_seen_at__lt=before).delete()[0]
