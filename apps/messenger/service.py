"""What the portal does with each thing Meta posts. One event, one transaction.

The chat itself is the website's: the same published flow, engine, lead, consent and alerts
(apps/chat/service.py). This only carries it over Messenger, and knows when to keep quiet: when
the portal is switched off, when a person on the team has taken over, when the customer asked for
a person or asked it to stop.
"""

from datetime import datetime, timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.chat import limits
from apps.chat import service as chat
from apps.chat.models import ChatMessage, ChatSession
from apps.core import jobs
from apps.core.models import SiteSettings
from apps.leads.models import Lead
from apps.leads.tasks import queue_alerts
from chatengine.types import Answer, Handover, Restart

from . import talk
from .models import MessengerEvent, MessengerReply, MessengerSettings, MessengerThread

# Sent with the Page's copy of a message typed in the Page inbox.
PAGE_INBOX_APP = "263902037430900"
MOST_MISSES = 3  # answers not understood in a row before a person takes over
TELL_AGAIN = timedelta(hours=1)  # between two "wants a person" alerts, unless the team replies
ADVERT_FRESH = timedelta(days=1)  # how long after the advert a new chat is still its doing
AGENT = "Facebook Messenger"

SORRY = "Sorry, I can only follow the choices here."
STALE = "That button was from an earlier step. Here is where we are."
HERE = "Thanks. Someone from our team will reply to you right here."
HAVE_REQUEST = "We have your request, and our team will reply here or call you."
CHAT_OVER = "That chat has ended. Start a new one, or ask for a person."
STOPPED_REPLY = "OK, I will stop. Tap Get a quote in the menu if you ever want to start again."
HAVE_NUMBER = "We already have your request for this number. Please call us."
# Said when the portal answers again after a person had the conversation: Meta wants people told.
AUTOMATED = "This is the automated assistant again."


def may_answer(thread, config):
    """Whether the portal sends this person anything at all today."""
    site = SiteSettings.load()
    if config.mode == MessengerSettings.Mode.OFF or site.sending_paused:
        return False
    # Test mode holds here as everywhere else: only the people on the test list are answered.
    testers_only = (
        config.mode == MessengerSettings.Mode.TESTERS or site.test_mode or settings.FORCE_TEST_MODE
    )
    return thread.tester or not testers_only


@transaction.atomic
def process(event_id):
    """Safe to run again: a processed event is left alone."""
    event = MessengerEvent.objects.select_for_update().filter(pk=event_id).first()
    if event is None or event.processed_at:
        return
    thread = MessengerThread.objects.select_for_update().get(pk=event.thread_id)
    config = MessengerSettings.load()
    if event.kind == MessengerEvent.Kind.ECHO:
        _echo(thread, config, event.data)
    else:
        _Conversation(thread, config, event).run()
    thread.save()
    event.processed_at, event.data = timezone.now(), {}
    event.save(update_fields=["processed_at", "data"])


def cancel_waiting(thread, why):
    """Drop what has not gone yet: it would talk over somebody, or after they said stop."""
    MessengerReply.objects.filter(thread=thread, status=MessengerReply.Status.QUEUED).update(
        status=MessengerReply.Status.FAILED, error=why
    )


def _echo(thread, config, data):
    """A copy of a message the Page sent. One we did not send means somebody else is answering."""
    if data.get("metadata") == talk.MARK:
        return
    cancel_waiting(thread, "taken_over")
    thread.paused_until = timezone.now() + timedelta(hours=config.quiet_hours)
    if str(data.get("app_id") or PAGE_INBOX_APP) == PAGE_INBOX_APP:
        # A person on the team is on it: nothing to tell them of this chat, until asked again.
        thread.needs_person, thread.told_session = False, thread.session_id
        thread.person_told_at = None
    thread.pending = {}


class _Conversation:
    def __init__(self, thread, config, event):
        self.thread, self.config, self.event = thread, config, event
        self.data = event.data
        self.inbound = talk.Inbound(
            text=self.data.get("text", ""),
            payload=self.data.get("payload", ""),
            attachment=self.data.get("attachment", ""),
        )
        self.now = timezone.now()
        self.session = self._live_session()
        self.resumed = False

    def _live_session(self):
        if self.thread.session_id is None:
            return None
        return (
            ChatSession.objects.select_related("flow_version")
            .filter(pk=self.thread.session_id, expires_at__gt=self.now)
            .exclude(status=ChatSession.Status.EXPIRED)
            .first()
        )

    def run(self):
        thread, inbound = self.thread, self.inbound
        if referral := self.data.get("referral"):
            thread.referral = referral | {"at": self.now.isoformat()}
        thread.last_in_at = self.now  # kept even if unanswered, so a tester can be picked out
        if not may_answer(thread, self.config):
            return
        typed = "" if inbound.payload else inbound.text
        asked_to_start = inbound.payload == talk.START
        asked_person = talk.wants_person(inbound)
        # Meta says another receiver, such as the Page inbox, holds this conversation.
        standby = bool(self.data.get("standby"))
        quiet = standby or bool(thread.paused_until and thread.paused_until > self.now)
        if standby:
            cancel_waiting(thread, "taken_over")
            thread.paused_until = self.now + timedelta(hours=self.config.quiet_hours)
        if talk.said(typed, "stop"):
            self._stop(silently=quiet)
            return
        starting = talk.said(typed, "start") or talk.said(typed, "restart")
        if thread.stopped and not (asked_to_start or asked_person or starting):
            self._note()
            return
        thread.stopped = False
        if limits.over(f"chat.messenger.{thread.pk}", 60, settings.CHAT_EVENTS_PER_MINUTE):
            if asked_person:
                self._call_team()  # a request is never dropped, and this tells at most hourly
            return
        if standby or (quiet and not asked_to_start):
            # Nothing is said over whoever is answering, but a request still reaches the team.
            self._note()
            if asked_person:
                self._call_team()
            return
        if self.event.kind == MessengerEvent.Kind.REFERRAL:
            # Opened from an ad or a link: greet them, unless a chat is already going.
            if self.session is None or self.session.status != ChatSession.Status.OPEN:
                if thread.needs_person and self._unanswered():
                    self._person_here()  # still waiting: not back to the questions
                    return
                thread.needs_person = False
                self._begin()
            return
        self.resumed, thread.paused_until = thread.paused_until is not None, None
        self._converse(asked_to_start, asked_person)

    # Starting.

    def _converse(self, asked_to_start, asked_person):
        thread, inbound, session = self.thread, self.inbound, self.session
        again = talk.said(inbound.text, "start") or talk.said(inbound.text, "restart")
        # Typed "get a quote" means what the menu button means, in the middle of a chat too.
        if asked_to_start or (not inbound.payload and talk.said(inbound.text, "start")):
            return self._begin(asked=True)
        if session is None and thread.needs_person:
            # They asked for a person and are back after the quiet time.
            if again:
                return self._begin(asked=True)
            if self._unanswered():
                return self._person_here()
            thread.needs_person = False
        if session is None or session.status == ChatSession.Status.CLOSED:
            if asked_person:
                # With no chat to carry the request (a limit, no flow), the team still hears.
                return self._hand_over() if self._begin(quietly=True) else self._person_here()
            if session is None:
                return self._begin(first=True)
        if session.status == ChatSession.Status.OPEN:
            return self._hand_over() if asked_person else self._answer()
        if again:
            return self._begin(asked=True)
        self._note()
        closed = session.status == ChatSession.Status.CLOSED
        if asked_person and not closed:
            return self._person_here()
        if not thread.pending.get("acked"):
            thread.pending = {"acked": True}
            if closed:
                # It ended without a request: nothing to promise, so offer to start again.
                self._send(talk.offer(CHAT_OVER))
            else:
                self._say(HAVE_REQUEST)
        return None

    def _unanswered(self):
        """No sign yet that anybody on the team got to them."""
        leads = Lead.objects.filter(chat_session=self.thread.session_id)
        if self.thread.session_id is None or not leads.exists():
            return True
        return leads.filter(Lead.uncontacted()).exists()

    def _begin(self, *, first=False, quietly=False, asked=False):
        """A new chat. True if there is one.

        `asked` is for a customer who asked for one: only that ends their wait for a person.
        """
        if limits.over(
            f"chat.messenger.start.{self.thread.pk}", 86400, settings.CHAT_STARTS_PER_DAY
        ):
            return False
        turn = chat.start_on(ChatSession.Channel.MESSENGER, AGENT, self._tracking())
        if turn is None:
            self._say("Sorry, the chat is not available right now.")
            return False
        self.session, self.thread.session = turn.session, turn.session
        self.thread.sessions.add(turn.session)
        self.thread.pending, self.thread.referral = {}, {}  # the advert counts for this chat
        if asked:
            self.thread.needs_person = False
        if first and self.inbound.text:
            # What they wrote to open the chat is often the question itself: keep it for the team.
            chat.note_visitor(self.session, self.inbound.text)
        if self.config.greeting:
            self.resumed = False  # the first line says it already
            self._say(self.config.greeting)
        if quietly:
            return True
        # "325G" as a first message picks it straight away.
        graph, view = chat.look(self.session)
        action = talk.read(
            self.inbound,
            view,
            {},
            turn.session.state["seq"],
            today=self._today(),
            graph_values=_values(graph, view),
        )
        if first and isinstance(action, talk.Do) and view.kind == "menu":
            return self._apply(action.event) or True
        self._show_lines(turn.lines, view)
        return True

    def _tracking(self):
        kept = self.thread.referral
        if "at" in kept and datetime.fromisoformat(kept["at"]) < self.now - ADVERT_FRESH:
            kept = {}
        return {
            "m_ref": kept.get("ref", ""),
            "m_ad_id": kept.get("ad_id", ""),
            "m_source": kept.get("source", ""),
        }

    # Answering.

    def _answer(self):
        session, thread = self.session, self.thread
        if ChatMessage.objects.filter(session=session).count() >= settings.CHAT_LINES_PER_SESSION:
            self._note(always=True)  # what they wrote is why a person is wanted
            return self._person_here()
        graph, view = chat.look(session)
        seq = session.state["seq"]
        pending = thread.pending if thread.pending.get("seq") == seq else {}
        action = talk.read(
            self.inbound,
            view,
            pending,
            seq,
            today=self._today(),
            graph_values=_values(graph, view),
            start_at=_start_at(session),
            calling=_calling(session),
        )
        match action:
            case talk.Do():
                return self._apply(action.event, pending)
            case talk.Stay():
                # Understood, so the run of misses is over.
                kept = {k: v for k, v in action.pending.items() if k != "misses"}
                thread.pending = kept | {"seq": seq}
                self._show(view, kept, seq)
            case talk.Stale():
                self._say(STALE)
                self._show(view, pending, seq)
            case talk.Here():
                self._note()
                return self._person_here()
            case talk.Miss():
                self._note()
                if self.inbound.attachment == "sticker" and not self.inbound.text:
                    return None  # a thumbs up is not a question
                # Somebody still waiting for a person who writes this is calling for them.
                if (thread.needs_person and self._unanswered()) or self._missed(pending, seq):
                    return self._person_here()
                self._say(SORRY)
                self._show(view, pending, seq)
        return None

    def _missed(self, pending, seq):
        """Count one more not understood. True when it is time for a person."""
        misses = self.thread.pending.get("misses", 0) + 1
        self.thread.pending = pending | {"seq": seq, "misses": misses}
        return misses >= MOST_MISSES

    def _apply(self, event, pending=None):
        """Give the engine an event and show what comes of it."""
        session = self.session
        if isinstance(event, Answer) and limits.too_many_for_number(event, session.pk):
            self._say(HAVE_NUMBER)
            return
        was_calling = _calling(session)
        flagged = Lead.objects.filter(chat_session=session.pk, wants_person=True).exists()
        turn = chat.submit_to(session.pk, event, AGENT)
        if turn is None:
            self._begin()
            return
        self.session = turn.session
        seq = turn.session.state["seq"]
        if turn.errors:
            self._note()
            # A refused date or time is not kept: it would fill in half of the next one.
            kept = {k: v for k, v in (pending or {}).items() if k not in ("day", "time", "unclear")}
            if self._missed(kept, seq):
                self._person_here()
                return
            self._show(turn.view, kept, seq)
            return
        if not turn.lines:
            # The engine did not take it, such as Back on the first screen.
            self._show(turn.view, pending or {}, seq)
            return
        self.thread.pending = {}
        self._show_lines(turn.lines, turn.view)
        status = turn.session.status
        if status == ChatSession.Status.HANDED_OVER:
            if flagged:
                self._call_team()  # the lead raises no second alert of its own
            else:
                # The lead this made, or flagged just now, has alerted the team.
                self.thread.needs_person = True
                self.thread.told_at = self.thread.person_told_at = self.now
            self.thread.paused_until = self.now + timedelta(hours=self.config.quiet_hours)
        elif turn.view.kind == "phone" and _calling(turn.session):
            # They asked for a person: the team can answer in the inbox before any number.
            self._call_team()
        elif isinstance(event, Restart) or (was_calling and not _calling(turn.session)):
            self.thread.needs_person = False  # they went back to the questions

    def _hand_over(self):
        _, view = chat.look(self.session)
        if view.kind == "phone" and _calling(self.session):
            # Asked again while the number is still wanted: the team may need telling again.
            self._call_team()
            return self._show(view, {}, self.session.state["seq"])
        return self._apply(Handover(seq=self.session.state["seq"]))

    def _person_here(self):
        """Stop answering and leave the conversation to the team, in Messenger."""
        self.thread.pending = {}
        self.thread.paused_until = self.now + timedelta(hours=self.config.quiet_hours)
        self._say(HERE)
        self._call_team()

    def _call_team(self):
        """Somebody wants a person: mark them waiting and see that the team hears of it."""
        thread = self.thread
        thread.needs_person = True
        current = self.session.pk if self.session else thread.session_id
        lead = Lead.objects.filter(chat_session=current).first() if current else None
        news = lead is not None and not lead.wants_person
        if news:  # the lead is always marked, whether or not an alert goes out now
            lead.wants_person, lead.follow_up_at = True, self.now
            lead.save(update_fields=["wants_person", "follow_up_at"])
        if thread.person_told_at and thread.person_told_at > self.now - TELL_AGAIN:
            return
        thread.told_at = thread.person_told_at = self.now
        if not news:
            _defer_tell(thread.pk, "person")
            return
        extra = {"news": "person"} if lead.alert_queued_at else {}
        jobs.defer(queue_alerts, opts={"lock": f"alerts:{lead.pk}"}, lead_id=lead.pk, **extra)

    def _stop(self, *, silently):
        self._note()
        cancel_waiting(self.thread, "stopped")
        if not (self.thread.stopped or silently):
            self._say(STOPPED_REPLY)
        self.thread.stopped, self.thread.pending, self.thread.needs_person = True, {}, False

    # Writing things down and saying them.

    def _note(self, *, always=False):
        """Keep what they wrote where the team reads it: the chat's transcript."""
        text = self.inbound.text or (
            f"[sent a {self.inbound.attachment}]" if self.inbound.attachment else ""
        )
        if not text and talk.wants_person(self.inbound):
            text = "[asked for a person]"
        if not text or self.session is None:
            return
        # A flood of messages is not written down for ever; the Page inbox has them all.
        if always or self.session.messages.count() <= settings.CHAT_LINES_PER_SESSION:
            chat.note_visitor(self.session, text)

    def _today(self):
        return timezone.localtime(self.now, chat.catalog().tz).date()

    def _say(self, text):
        self._send(talk.texts(text))

    def _show(self, view, pending, seq):
        self._send(talk.screen(view, pending, seq, _around(self.session, self.now)))

    def _send(self, messages):
        if self.resumed:
            self.resumed = False
            messages = [*talk.texts(AUTOMATED), *messages]
        _queue(self.thread, messages)

    def _show_lines(self, lines, view):
        """What the chat said, then the screen. The last thing said is the screen's own words."""
        said = [line.text for line in lines if line.role == ChatMessage.Role.BOT]
        for text in said[:-1]:
            self._say(text)
        self._show(view, {}, self.session.state["seq"])


def _queue(thread, messages):
    for message in messages:
        MessengerReply.objects.create(thread=thread, body=message)
    _defer_send(thread.pk)


def _values(graph, view):
    """button id -> the value it stands for, on the step being shown."""
    step = graph.steps.get(view.step)
    return {b.id: b.value for b in step.buttons if b.value} if step else {}


def _calling(session):
    return "handover_pending" in session.state.get("flags", [])


def _start_at(session):
    """The start already given, on the business's clock, or None."""
    start = session.state.get("answers", {}).get("start_at")
    return datetime.fromisoformat(start).astimezone(chat.catalog().tz) if start else None


def _around(session, now):
    site = SiteSettings.load()
    cat_tz = chat.catalog().tz
    links = [("Texting terms", site.terms_url), ("Privacy policy", site.privacy_url)]
    return talk.Around(
        now=timezone.localtime(now, cat_tz),
        opens=site.business_open,
        closes=site.business_close,
        start_at=_start_at(session),
        calling=_calling(session),
        links=tuple(f"{name}: {url}" for name, url in links if url),
    )


# The jobs live in tasks.py, which imports this module.


def _defer_send(thread_id):
    from .tasks import defer_send

    defer_send(thread_id)


def _defer_tell(thread_id, reason):
    from .tasks import tell_waiting

    jobs.defer(tell_waiting, thread_id=thread_id, reason=reason)
