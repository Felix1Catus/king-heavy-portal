"""Messenger end to end against the pretend Facebook: signed posts in, replies and leads out.

Made-up people only. Nothing here reaches Meta: PROVIDER_MESSENGER is "fake".
"""

import hashlib
import hmac
import json
from datetime import timedelta
from unittest import mock

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone
from procrastinate.contrib.django.models import ProcrastinateJob

from apps.chat.models import ChatMessage, ChatSession
from apps.consent import services as consent
from apps.consent.models import ConsentState, ConsentText, Purpose
from apps.core import secrets
from apps.core.models import Secret, SiteSettings
from apps.leads.models import Alert, Lead
from apps.messenger import client, service, talk, tasks
from apps.messenger.models import (
    MessengerEvent,
    MessengerReply,
    MessengerSettings,
    MessengerThread,
)
from tests.conftest import PASSWORD, enrol, totp_code
from tests.db.alert_helpers import new_lead, site
from tests.db.test_chat_service import publish_wording

pytestmark = pytest.mark.django_db(serialized_rollback=True)

URL = "/hooks/meta/messenger/"
APP_SECRET, VERIFY = "made-up-app-secret", "made-up-verify-token"
PAGE, PERSON = "900100200300", "4000111222"
PHONE = "+19045550142"


def save_keys(**keys):
    values = {
        Secret.Name.META_APP_SECRET: APP_SECRET,
        Secret.Name.META_VERIFY_TOKEN: VERIFY,
        **keys,
    }
    for name, value in values.items():
        Secret.objects.update_or_create(name=name, defaults={"ciphertext": secrets.encrypt(value)})


def setup(mode="everyone", **fields):
    MessengerSettings.load()
    MessengerSettings.objects.filter(pk=1).update(mode=mode, **fields)


class Page:
    """Meta's side: signs and posts what a person does, and reads what came back."""

    def __init__(self, client_, run_jobs, psid=PERSON):
        self.client, self.run, self.psid, self.n = client_, run_jobs, psid, 0

    def post(self, *items, field="messaging", page=PAGE, secret=APP_SECRET, run=True):
        body = json.dumps(
            {"object": "page", "entry": [{"id": page, "time": 1, field: list(items)}]}
        ).encode()
        signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        response = self.client.post(
            URL, body, content_type="application/json", headers={"x-hub-signature-256": signature}
        )
        if run:
            self.run()
        return response

    def item(self, **fields):
        return {
            "sender": {"id": self.psid},
            "recipient": {"id": PAGE},
            "timestamp": 1,
            **fields,
        }

    def mid(self):
        self.n += 1
        return f"m_{self.psid}_{self.n}"

    def said(self, **message):
        return self.item(message={"mid": self.mid(), **message})

    def say(self, text):
        return self.heard(self.said(text=text))

    def press_menu(self, payload, title="Menu"):
        return self.heard(
            self.item(postback={"mid": self.mid(), "payload": payload, "title": title})
        )

    def tap(self, title):
        """Tap a quick reply of the last message."""
        replies = client.outbox[-1][1].get("quick_replies", [])
        found = {r.get("title"): r.get("payload") for r in replies}
        assert title in found, f"no {title!r} among {list(found)}"
        return self.heard(self.said(text=title, quick_reply={"payload": found[title]}))

    def echo(self, text, **message):
        return self.heard(
            {
                "sender": {"id": PAGE},
                "recipient": {"id": self.psid},
                "message": {"mid": self.mid(), "is_echo": True, "text": text, **message},
            }
        )

    def heard(self, item, **post):
        """What the portal said to this person about `item`."""
        before = len(client.outbox)
        assert self.post(item, **post).status_code == 200
        return [message["text"] for psid, message in client.outbox[before:] if psid == self.psid]

    @property
    def thread(self):
        return MessengerThread.objects.get(psid=self.psid)


@pytest.fixture(autouse=True)
def empty_outbox():
    client.outbox.clear()


@pytest.fixture
def facebook(client, run_jobs):
    """A connected Page that answers everyone, with test mode off."""
    save_keys()
    setup()
    site()
    return Page(client, run_jobs)


# The webhook.


def test_meta_can_check_the_address_only_with_the_verify_token(client, clean_queue):
    query = {"hub.mode": "subscribe", "hub.verify_token": VERIFY, "hub.challenge": "1158201444"}
    assert client.get(URL, query).status_code == 403  # nothing saved yet
    save_keys()
    ok = client.get(URL, query)
    assert (ok.status_code, ok.content) == (200, b"1158201444")
    assert client.get(URL, {**query, "hub.verify_token": "wrong"}).status_code == 403
    assert client.get(URL, {**query, "hub.verify_token": "żółć"}).status_code == 403


def test_a_post_that_meta_did_not_sign_is_refused(facebook):
    assert facebook.post(facebook.said(text="hi"), secret="somebody else's").status_code == 403
    assert facebook.client.post(URL, b"{}", content_type="application/json").status_code == 403
    assert not MessengerThread.objects.exists()


def test_without_the_app_secret_meta_is_told_to_try_again(client, run_jobs):
    setup()
    assert Page(client, run_jobs).post({}).status_code == 503
    assert not MessengerThread.objects.exists()


def test_bad_bodies_are_refused_or_passed_over(facebook):
    def signed(body):
        signature = "sha256=" + hmac.new(APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
        return facebook.client.post(
            URL, body, content_type="application/json", headers={"x-hub-signature-256": signature}
        ).status_code

    assert signed(b"not json") == 400
    assert signed(b"x" * (1024 * 1024 + 1)) == 413
    for body in (b"[]", b'"page"', b'{"object":"page","entry":[{"messaging":[1,null]}]}'):
        assert signed(body) == 200
    assert not MessengerThread.objects.exists()


def test_off_means_nothing_is_kept(facebook):
    setup(mode="off")
    assert facebook.heard(facebook.said(text="hi")) == []
    assert not MessengerThread.objects.exists()


def test_another_pages_messages_are_ignored(facebook):
    setup(page_id=PAGE)
    facebook.post(facebook.said(text="hi"), page="111")
    assert not MessengerThread.objects.exists()
    assert facebook.say("hi")


def test_a_repeated_delivery_is_answered_once(facebook):
    item = facebook.said(text="hi")
    facebook.post(item)
    sent = len(client.outbox)
    facebook.post(item)
    assert len(client.outbox) == sent
    assert MessengerEvent.objects.count() == 1
    assert ChatSession.objects.count() == 1


# The chat.


def test_a_whole_chat_becomes_a_messenger_lead(facebook):
    greeting, first = facebook.say("hi")
    assert greeting == MessengerSettings.load().greeting
    assert "what you're looking to rent" in first
    facebook.tap("317G")
    facebook.say("continue")
    facebook.tap("No, machine only")
    facebook.tap("Delivery")
    facebook.say("32256")
    facebook.tap("Tomorrow")
    facebook.tap("9:00 AM")
    facebook.tap("1 week")
    facebook.say("Marcus Bell")
    facebook.say("904 555 0142")
    facebook.tap("Skip")  # email
    facebook.tap("Skip")  # note
    if client.outbox[-1][1]["quick_replies"][0].get("title") == "Yes, I agree":
        facebook.tap("No thanks")
    facebook.tap("Confirm")

    lead = Lead.objects.get()
    session = ChatSession.objects.get()
    assert (lead.source, lead.name, lead.phone) == ("messenger", "Marcus Bell", PHONE)
    assert lead.complete
    assert lead.chat_session == session
    assert (lead.equipment.code, lead.zip, lead.fulfilment) == ("317g", "32256", "delivery")
    assert session.channel == ChatSession.Channel.MESSENGER
    # The team hears of it as of any other lead.
    assert Alert.objects.filter(lead=lead).exists()
    # What Meta posted is not kept once used; the transcript is.
    assert not MessengerEvent.objects.exclude(data={}).exists()
    assert ChatMessage.objects.filter(session=session, role="visitor").exists()
    assert not MessengerReply.objects.exclude(status="sent").exists()


def test_an_offers_box_ticked_in_messenger_is_confirmed_like_any_other(facebook):
    publish_wording()
    offers = ConsentText.objects.create(key="email_marketing", body="Email me offers.")
    consent.publish(offers, None)
    facebook.say("hi")
    facebook.tap("317G")
    facebook.say("continue")
    for title in ("No, machine only", "Delivery"):
        facebook.tap(title)
    facebook.say("32256")
    for title in ("Tomorrow", "9:00 AM", "1 week"):
        facebook.tap(title)
    facebook.say("Marcus Bell")
    facebook.say("904 555 0142")
    facebook.say("marcus@example.com")
    facebook.tap("Skip")  # note
    asked = []
    while client.outbox[-1][1].get("quick_replies", [{}])[0].get("title") == "Yes, I agree":
        asked.append(client.outbox[-1][1]["text"])
        facebook.tap("Yes, I agree")
    facebook.tap("Confirm")
    assert any("offers" in text.lower() for text in asked)
    waiting = ConsentState.objects.get(
        address="marcus@example.com", purpose=Purpose.MARKETING, status="pending"
    )
    assert waiting.confirm_sent_at  # the confirmation email went to the queue


def test_after_a_request_one_acknowledgement_then_quiet(facebook):
    facebook.say("hi")
    ChatSession.objects.update(status=ChatSession.Status.CONFIRMED)
    assert facebook.say("any news?") == [service.HAVE_REQUEST]
    assert facebook.say("hello??") == []
    greeting, _ = facebook.press_menu(talk.START, "Get a quote")
    assert greeting == MessengerSettings.load().greeting
    assert ChatSession.objects.count() == 2


def test_a_first_message_naming_a_machine_picks_it(facebook):
    said = facebook.say("317G")
    assert said[0] == MessengerSettings.load().greeting
    session = ChatSession.objects.get()
    assert session.state["answers"]["machine"] == "317g"


def test_the_ad_that_brought_them_is_kept(facebook):
    referral = {"ref": "spring", "ad_id": "6045246247433", "source": "ADS"}
    facebook.heard(facebook.item(referral=referral))
    assert ChatSession.objects.get().tracking == {
        "m_ref": "spring",
        "m_ad_id": "6045246247433",
        "m_source": "ADS",
    }


# Keeping quiet.


def test_test_mode_answers_only_testers(facebook):
    site(test_mode=True)
    assert facebook.say("hi") == []
    assert not ChatSession.objects.exists()
    MessengerThread.objects.update(tester=True)
    assert facebook.say("hi")


def test_testers_only_mode_and_pausing_hold_too(facebook):
    setup(mode="testers")
    assert facebook.say("hi") == []
    MessengerThread.objects.update(tester=True)
    site(sending_paused=True)
    assert facebook.say("hi") == []


def test_a_person_answering_in_the_inbox_silences_the_portal(facebook):
    facebook.say("hi")
    assert facebook.echo("Hi, this is Sam", app_id=service.PAGE_INBOX_APP) == []
    assert facebook.thread.paused_until > timezone.now()
    assert facebook.say("317G") == []
    assert ChatMessage.objects.filter(role="visitor", text="317G").exists()
    # Quiet for the hours set, then it answers again, and says that it is a machine.
    MessengerThread.objects.update(paused_until=timezone.now() - timedelta(minutes=1))
    assert facebook.say("317G")[0] == service.AUTOMATED


def test_the_copy_of_our_own_message_changes_nothing(facebook):
    facebook.say("hi")
    facebook.echo("Sure thing", metadata=talk.MARK)
    assert facebook.thread.paused_until is None
    assert facebook.say("317G")


def test_standby_means_someone_else_is_answering(facebook):
    assert facebook.heard(facebook.said(text="hi"), field="standby") == []
    assert facebook.thread.paused_until > timezone.now()


def test_stop_is_respected_until_they_ask_to_start(facebook):
    facebook.say("hi")
    assert facebook.say("STOP") == [service.STOPPED_REPLY]
    assert facebook.say("stop") == []
    assert facebook.say("317G") == []
    assert facebook.thread.stopped
    assert facebook.press_menu(talk.START, "Get a quote")
    assert not facebook.thread.stopped


# Handing over to a person.


def inbox_alerts():
    return Alert.objects.filter(kind=Alert.Kind.INBOX)


def test_talk_to_a_person_tells_the_team_before_any_number(facebook):
    facebook.say("hi")
    (asked,) = facebook.tap("Talk to a person")
    assert "answer you here" in asked
    assert facebook.thread.needs_person
    assert inbox_alerts().exists()
    told = inbox_alerts().count()
    assert facebook.say("do you deliver to Tampa?") == [service.HERE]
    assert facebook.say("anyone?") == []
    assert inbox_alerts().count() == told  # once for each chat


def test_a_number_given_for_a_call_makes_a_lead(facebook):
    facebook.say("hi")
    facebook.press_menu(talk.PERSON, "Talk to a person")
    facebook.say("904 555 0142")
    lead = Lead.objects.get()
    assert (lead.source, lead.phone, lead.wants_person) == ("messenger", PHONE, True)


def test_three_answers_not_understood_hand_over(facebook):
    facebook.say("hi")
    assert facebook.say("bulldozer")[0] == service.SORRY
    assert facebook.say("bulldozer")[0] == service.SORRY
    assert facebook.say("bulldozer") == [service.HERE]
    assert facebook.thread.needs_person
    assert inbox_alerts().exists()


def test_a_thumbs_up_is_not_counted_against_them(facebook):
    facebook.say("hi")
    for _ in range(4):
        assert facebook.heard(facebook.said(attachments=[{"type": "sticker"}])) == []
    assert not facebook.thread.needs_person


def test_somebody_who_goes_quiet_is_told_to_the_team_once(facebook):
    facebook.say("hi")
    facebook.tap("317G")
    tasks.sweep_unfinished(0)
    facebook.run()
    assert not inbox_alerts().exists()  # not quiet long enough
    MessengerThread.objects.update(last_in_at=timezone.now() - timedelta(hours=1))
    for _ in range(2):
        tasks.sweep_unfinished(0)
        facebook.run()
    assert inbox_alerts().filter(channel="sms").count() == 1


def test_the_team_is_not_told_of_unfinished_chats_when_switched_off(facebook):
    setup(alert_unfinished=False)
    facebook.say("hi")
    MessengerThread.objects.update(last_in_at=timezone.now() - timedelta(hours=1))
    tasks.sweep_unfinished(0)
    facebook.run()
    assert not inbox_alerts().exists()


# Sending.


def due():
    ProcrastinateJob.objects.filter(status="todo").update(scheduled_at=None)


def test_a_send_that_may_work_later_is_retried_in_order(facebook):
    results = [client.Sent(False, retry=True, error="meta_613")]
    real = client.send

    def flaky(psid, message):
        return results.pop() if results else real(psid, message)

    with mock.patch.object(client, "send", side_effect=flaky):
        facebook.say("hi")
        assert client.outbox == []
        due()
        facebook.run()
    greeting = MessengerSettings.load().greeting
    assert [message["text"] for _, message in client.outbox][0] == greeting
    assert not MessengerReply.objects.exclude(status="sent").exists()


def test_a_refused_token_fails_everything_waiting(facebook):
    refused = client.Sent(False, error="meta_190")
    with mock.patch.object(client, "send", return_value=refused) as send:
        facebook.say("hi")
    assert send.call_count == 1
    assert set(MessengerReply.objects.values_list("status", "error")) == {("failed", "meta_190")}


def test_a_reply_that_can_no_longer_be_sent_is_dropped(facebook):
    with mock.patch.object(client, "send", return_value=client.Sent(False, retry=True)):
        facebook.say("hi")
    MessengerReply.objects.update(created_at=timezone.now() - timedelta(days=1))
    due()
    facebook.run()
    assert set(MessengerReply.objects.values_list("error", flat=True)) == {"too_late"}


@pytest.mark.parametrize(
    ("error", "rest_dropped"),
    [("meta_10_2018278", True), ("meta_551_1545041", True), ("meta_100", False)],
)
def test_an_error_about_the_person_drops_what_was_waiting(facebook, error, rest_dropped):
    with mock.patch.object(client, "send", return_value=client.Sent(False, error=error)) as send:
        facebook.say("hi")
    assert send.call_count == (1 if rest_dropped else 2)
    assert set(MessengerReply.objects.values_list("status", flat=True)) == {"failed"}


def test_another_app_holding_the_conversation_silences_the_portal(facebook):
    refused = client.Sent(False, error=tasks.ANOTHER_APP)
    with mock.patch.object(client, "send", return_value=refused):
        facebook.say("hi")
    assert facebook.thread.paused_until > timezone.now()


def test_live_sends_go_to_meta_signed_with_the_app_secret(settings, clean_queue):
    settings.PROVIDER_MESSENGER = "live"
    save_keys(meta_page_token="made-up-page-token")
    with mock.patch("urllib.request.urlopen") as urlopen:
        assert client.send(PERSON, talk.text_message("Hello")).ok
    request = urlopen.call_args.args[0]
    proof = hmac.new(APP_SECRET.encode(), b"made-up-page-token", hashlib.sha256).hexdigest()
    assert request.full_url == (
        f"https://graph.facebook.com/v27.0/me/messages?appsecret_proof={proof}"
    )
    assert request.get_header("Authorization") == "Bearer made-up-page-token"
    body = json.loads(request.data)
    assert body["messaging_type"] == "RESPONSE"
    assert body["recipient"] == {"id": PERSON}


# Found in review: ways a customer could be lost or bothered.


def test_asking_for_a_person_is_told_even_after_the_unfinished_alert(facebook):
    facebook.say("hi")
    facebook.tap("317G")
    MessengerThread.objects.update(last_in_at=timezone.now() - timedelta(hours=1))
    tasks.sweep_unfinished(0)
    facebook.run()
    before = inbox_alerts().count()
    assert before
    facebook.press_menu(talk.PERSON, "Talk to a person")
    assert inbox_alerts().count() > before


def test_after_the_team_answered_they_can_be_asked_for_again(facebook):
    facebook.say("hi")
    facebook.tap("Talk to a person")
    told = inbox_alerts().count()
    facebook.echo("On it", app_id=service.PAGE_INBOX_APP)
    assert not facebook.thread.needs_person
    MessengerThread.objects.update(paused_until=timezone.now() - timedelta(minutes=1))
    facebook.say("talk to a person")  # within the hour, and still told: the team had replied
    assert inbox_alerts().count() > told


def test_somebody_still_waiting_is_not_put_back_on_the_questions(facebook):
    facebook.say("hi")
    facebook.tap("Talk to a person")
    told = inbox_alerts().count()
    past = timezone.now() - timedelta(minutes=1)
    waited(days=1)
    ChatSession.objects.update(expires_at=past)
    assert facebook.say("hello, anyone?") == [service.AUTOMATED, service.HERE]
    assert facebook.thread.needs_person
    assert ChatSession.objects.count() == 1
    assert inbox_alerts().count() > told
    # "Get a quote" is asking to start again, and ends the wait.
    assert facebook.press_menu(talk.START, "Get a quote")
    assert not facebook.thread.needs_person


def test_the_menu_button_for_a_person_is_heard_without_talking_over_one(facebook):
    facebook.say("hi")
    facebook.echo("Hi, Sam here", app_id=service.PAGE_INBOX_APP)
    assert facebook.press_menu(talk.PERSON, "Talk to a person") == []
    assert facebook.thread.paused_until > timezone.now()
    assert facebook.thread.needs_person
    assert inbox_alerts().count() == 1
    assert ChatMessage.objects.filter(text="Talk to a person", role="visitor").exists() or (
        ChatMessage.objects.filter(text="[asked for a person]").exists()
    )
    # Tapping again within the hour tells nobody twice.
    facebook.press_menu(talk.PERSON, "Talk to a person")
    assert inbox_alerts().count() == 1


def test_stop_does_not_shut_out_a_request_for_a_person(facebook):
    facebook.say("hi")
    facebook.say("stop")
    assert facebook.press_menu(talk.PERSON, "Talk to a person")
    assert facebook.thread.needs_person
    assert inbox_alerts().exists()


def test_asking_for_a_person_after_a_request_flags_the_lead(facebook):
    facebook.say("hi")
    facebook.tap("Talk to a person")
    facebook.say("904 555 0142")
    Lead.objects.update(wants_person=False)
    MessengerThread.objects.update(paused_until=None, needs_person=False)
    ChatSession.objects.update(status=ChatSession.Status.CONFIRMED)
    assert facebook.say("call me")[-1] == service.HERE
    assert Lead.objects.get().wants_person


def test_a_chat_that_ended_without_a_request_promises_nothing(facebook):
    facebook.say("hi")
    ChatSession.objects.update(status=ChatSession.Status.CLOSED)
    assert facebook.say("hello") == [service.CHAT_OVER]
    assert facebook.say("hello") == []
    assert facebook.press_menu(talk.START, "Get a quote")


@pytest.mark.parametrize("change", ["off", "paused", "test_mode"])
def test_switching_off_stops_what_is_already_waiting(facebook, change):
    with mock.patch.object(client, "send", return_value=client.Sent(False, retry=True)):
        facebook.say("hi")
    if change == "off":
        setup(mode="off")
    elif change == "paused":
        site(sending_paused=True)
    else:
        site(test_mode=True)
    due()
    facebook.run()
    assert client.outbox == []
    assert set(MessengerReply.objects.values_list("error", flat=True)) == {"switched_off"}


def test_a_person_taking_over_cancels_what_is_waiting(facebook):
    with mock.patch.object(client, "send", return_value=client.Sent(False, retry=True)):
        facebook.say("hi")
    facebook.echo("Hi, Sam here", app_id=service.PAGE_INBOX_APP)
    due()
    facebook.run()
    assert client.outbox == []
    assert set(MessengerReply.objects.values_list("error", flat=True)) == {"taken_over"}


def test_no_reply_is_left_waiting_when_the_tries_run_out(facebook):
    with mock.patch.object(client, "send", return_value=client.Sent(False, retry=True)):
        facebook.say("hi")
        for _ in range(20):
            due()
            facebook.run()
    assert not MessengerReply.objects.filter(status="queued").exists()
    # Each had its own tries, not only the first.
    assert min(MessengerReply.objects.values_list("attempts", flat=True)) >= 5


def test_a_typed_question_instead_of_a_number_is_in_the_transcript(facebook):
    facebook.say("hi")
    facebook.tap("Talk to a person")
    facebook.say("do you deliver to Tampa?")
    assert ChatMessage.objects.filter(text="do you deliver to Tampa?").exists()


def test_a_flood_after_stop_is_not_written_down_for_ever(facebook, settings):
    settings.CHAT_LINES_PER_SESSION = 5
    facebook.say("hi")
    facebook.say("stop")
    for number in range(8):
        facebook.say(f"again {number}")
    assert ChatMessage.objects.count() <= 6


def test_an_advert_is_credited_with_one_chat_only(facebook):
    facebook.heard(facebook.item(referral={"ref": "spring", "source": "ADS"}))
    facebook.press_menu(talk.START, "Get a quote")
    first, second = ChatSession.objects.order_by("pk")
    assert (first.tracking.get("m_ref"), second.tracking) == ("spring", {})


def to_return(facebook):
    facebook.say("hi")
    facebook.tap("317G")
    facebook.say("continue")
    facebook.tap("No, machine only")
    facebook.tap("Delivery")
    facebook.say("32256")


def test_a_refused_time_does_not_keep_the_earlier_day(facebook):
    to_return(facebook)
    facebook.tap("Tomorrow")
    later = timezone.localdate() + timedelta(days=5)
    said = facebook.say(f"{later.month}/{later.day} 6am")  # before opening
    assert "Tap a day" in said[-1]


def test_a_rental_length_can_be_typed(facebook):
    to_return(facebook)
    facebook.tap("Tomorrow")
    facebook.tap("9:00 AM")
    facebook.say("1 week")
    answers = ChatSession.objects.get().state["answers"]
    assert answers["return_at"][11:16] == "09:00"
    assert answers["return_at"][:10] > answers["start_at"][:10]


def test_a_tap_understood_ends_the_run_of_misses(facebook):
    facebook.say("hi")
    facebook.tap("317G")
    facebook.say("bulldozer")
    facebook.say("bulldozer")
    facebook.say("1")  # picks a box and stays on the screen
    assert facebook.say("bulldozer")[0] == service.SORRY


def test_a_hand_added_messenger_lead_is_not_an_unfinished_chat(facebook):
    lead = new_lead(source=Lead.Source.MESSENGER, complete=False)
    facebook.run()
    alert = Alert.objects.filter(lead=lead, message__isnull=False).first()
    assert "UNFINISHED" not in alert.message.body


def test_the_summary_of_many_waiting_chats_points_at_them(facebook):
    site(alert_bundle_over_per_hour=0)
    facebook.say("hi")
    facebook.tap("Talk to a person")
    bundle = Alert.objects.filter(kind=Alert.Kind.BUNDLE, message__isnull=False).first()
    assert "messengerthread" in bundle.message.body


def test_let_the_portal_answer_again_does_not_swallow_the_next_request(facebook, client, sign_in):
    facebook.say("hi")
    facebook.tap("Talk to a person")
    told = inbox_alerts().count()
    sign_in("Manager")
    listing = "/admin/messenger/messengerthread/"
    client.post(listing, {"action": "answer_again", "_selected_action": [facebook.thread.pk]})
    assert not facebook.thread.needs_person
    facebook.say("do you deliver to Tampa?")  # typed where the number is asked
    assert inbox_alerts().count() > told


def test_somebody_still_waiting_can_type_that_they_want_a_quote(facebook):
    facebook.say("hi")
    facebook.tap("Talk to a person")
    past = timezone.now() - timedelta(minutes=1)
    MessengerThread.objects.update(paused_until=past)
    ChatSession.objects.update(expires_at=past)
    assert facebook.say("get a quote")[-1] != service.HERE
    assert ChatSession.objects.count() == 2
    assert not facebook.thread.needs_person


def test_going_back_to_the_questions_ends_the_wait(facebook):
    facebook.say("hi")
    facebook.tap("Talk to a person")
    facebook.say("back")
    assert not facebook.thread.needs_person


def test_an_advert_click_from_somebody_waiting_does_not_restart_the_questions(facebook):
    facebook.say("hi")
    facebook.tap("Talk to a person")
    past = timezone.now() - timedelta(minutes=1)
    waited(days=1)
    ChatSession.objects.update(expires_at=past)
    said = facebook.heard(facebook.item(referral={"ref": "spring", "source": "ADS"}))
    assert said[-1] == service.HERE
    assert ChatSession.objects.count() == 1


def test_an_advert_click_after_the_team_got_to_them_ends_the_wait(facebook):
    facebook.say("hi")
    facebook.tap("Talk to a person")
    facebook.say("904 555 0142")  # handed over: a lead, and they are waiting
    Lead.objects.update(first_contacted_at=timezone.now())
    past = timezone.now() - timedelta(minutes=1)
    MessengerThread.objects.update(paused_until=past)
    ChatSession.objects.update(expires_at=past)
    facebook.heard(facebook.item(referral={"ref": "spring", "source": "ADS"}))
    assert ChatSession.objects.count() == 2
    assert not facebook.thread.needs_person


def test_an_advert_click_before_the_team_got_to_them_keeps_the_wait(facebook):
    facebook.say("hi")
    facebook.tap("Talk to a person")
    facebook.say("904 555 0142")
    MessengerThread.objects.update(paused_until=timezone.now() - timedelta(minutes=1))
    said = facebook.heard(facebook.item(referral={"ref": "spring", "source": "ADS"}))
    assert said[-1] == service.HERE
    assert ChatSession.objects.count() == 1
    assert facebook.thread.needs_person


def test_an_old_advert_is_not_credited(facebook):
    facebook.say("hi")
    facebook.heard(facebook.item(referral={"ref": "spring", "source": "ADS"}))  # chat open
    thread = facebook.thread
    old = (timezone.now() - timedelta(days=3)).isoformat()
    MessengerThread.objects.update(referral=thread.referral | {"at": old})
    facebook.press_menu(talk.START, "Get a quote")
    assert ChatSession.objects.order_by("pk").last().tracking == {}


def test_the_message_that_fills_a_transcript_is_kept(facebook, settings):
    facebook.say("hi")
    settings.CHAT_LINES_PER_SESSION = 1
    assert facebook.say("and one more thing") == [service.HERE]
    assert ChatMessage.objects.filter(text="and one more thing").exists()


def test_the_team_cannot_be_given_no_quiet_time(clean_queue):
    config = MessengerSettings.load()
    config.quiet_hours = 0
    with pytest.raises(ValidationError):
        config.full_clean()


# Found by trying to break it.


def waited(**ago):
    """The quiet time is over, and the team was last told this long ago."""
    then = timezone.now() - timedelta(**ago)
    MessengerThread.objects.update(paused_until=then, told_at=then, person_told_at=then)


def test_a_lead_already_flagged_still_reaches_the_team_when_asked_again(facebook):
    to_return(facebook)
    for answer in ("Tomorrow", "9:00 AM", "1 week"):
        facebook.tap(answer)
    facebook.say("Marcus Bell")
    facebook.say("904 555 0142")
    facebook.echo("Thanks for your message", app_id="555")  # another app: the portal is quiet
    facebook.press_menu(talk.PERSON, "Talk to a person")
    assert Lead.objects.get().wants_person
    waited(hours=2)
    before = Alert.objects.count()
    facebook.press_menu(talk.PERSON, "Talk to a person")
    assert Alert.objects.count() > before


@pytest.mark.parametrize(
    "between",
    [
        lambda facebook: facebook.say("back"),
        lambda facebook: facebook.press_menu(talk.START, "Get a quote"),
        lambda facebook: facebook.say("stop"),
    ],
    ids=["back", "get a quote", "stop"],
)
def test_one_person_cannot_have_the_team_texted_again_and_again(facebook, between):
    facebook.say("hi")
    facebook.tap("317G")
    for _ in range(4):
        facebook.press_menu(talk.PERSON, "Talk to a person")
        between(facebook)
    assert inbox_alerts().filter(channel="sms").count() == 1


@pytest.mark.parametrize("how", ["misses", "another app"])
def test_somebody_waiting_who_writes_the_unreadable_gets_a_person_not_a_menu(facebook, how):
    facebook.say("hi")
    if how == "misses":
        for _ in range(3):
            facebook.say("bulldozer")
    else:
        facebook.echo("Thanks for your message", app_id="555")
        facebook.press_menu(talk.PERSON, "Talk to a person")
    waited(hours=2)
    assert facebook.say("hello, is anyone there?") == [service.AUTOMATED, service.HERE]


@pytest.mark.parametrize("words", ["get a quote", "start", "new quote", "menu"])
def test_typed_start_words_begin_again_in_the_middle_of_a_chat(facebook, words):
    facebook.say("hi")
    facebook.tap("Talk to a person")
    assert facebook.say(words)[-1] != service.HERE
    assert ChatSession.objects.count() == 2
    assert not facebook.thread.needs_person


@pytest.mark.parametrize("words", ["restart", "start over", "start", "get a quote"])
def test_typed_words_bring_back_somebody_who_said_stop(facebook, words):
    facebook.say("hi")
    facebook.say("stop")
    assert facebook.say(words)
    assert not facebook.thread.stopped


def test_a_person_asked_for_in_standby_reaches_the_team(facebook):
    facebook.say("hi")
    assert facebook.heard(facebook.said(text="talk to a person"), field="standby") == []
    assert facebook.thread.needs_person
    assert inbox_alerts().exists()


def test_stop_while_the_team_is_talking_is_taken_without_a_word(facebook):
    facebook.say("hi")
    facebook.echo("Hi, this is Sam", app_id=service.PAGE_INBOX_APP)
    assert facebook.say("stop") == []
    assert facebook.thread.stopped


def test_a_request_for_a_person_is_not_lost_at_the_daily_chat_limit(facebook, settings):
    settings.CHAT_STARTS_PER_DAY = 1
    facebook.say("hi")
    ChatSession.objects.update(expires_at=timezone.now() - timedelta(minutes=1))
    assert facebook.press_menu(talk.PERSON, "Talk to a person") == [service.HERE]
    assert inbox_alerts().exists()


def test_a_request_for_a_person_is_not_lost_in_a_flood(facebook, settings):
    settings.CHAT_EVENTS_PER_MINUTE = 3
    facebook.say("hi")
    for text in ("317G", "1", "2"):
        facebook.say(text)
    facebook.press_menu(talk.PERSON, "Talk to a person")
    assert inbox_alerts().exists()


# Keeping and deleting.


def test_old_events_and_people_are_deleted(facebook):
    facebook.say("hi")
    tasks.purge(0)
    assert MessengerThread.objects.exists()
    assert MessengerEvent.objects.exists()
    long_ago = timezone.now() - timedelta(days=31 * SiteSettings.load().chat_retention_months + 1)
    MessengerEvent.objects.update(received_at=long_ago)
    MessengerThread.objects.update(last_in_at=long_ago)
    tasks.purge(0)
    assert not MessengerThread.objects.exists()
    assert not MessengerEvent.objects.exists()
    assert ChatSession.objects.exists()  # the chat has its own retention


# The screens.


def test_only_the_owner_picks_testers_with_password_and_code(
    client, make_user, mailoutbox, clean_queue
):
    thread = MessengerThread.objects.create(psid=PERSON)
    data = {"action": "make_tester", "_selected_action": [thread.pk]}
    listing = "/admin/messenger/messengerthread/"
    admin, owner = make_user("Admin"), make_user("owner")
    enrol(admin)
    secret = enrol(owner)

    def tester():
        thread.refresh_from_db()
        return thread.tester

    client.force_login(admin)
    client.post(listing, {**data, "apply": "1", "password": PASSWORD, "code": "000000"})
    assert not tester()
    client.force_login(owner)
    assert "Your password" in client.post(listing, data).content.decode()
    client.post(listing, {**data, "apply": "1", "password": "wrong", "code": totp_code(secret)})
    assert not tester()
    client.post(listing, {**data, "apply": "1", "password": PASSWORD, "code": totp_code(secret)})
    assert tester()
    assert "tester" in mailoutbox[-1].subject


def test_deleting_a_person_deletes_their_transcripts(facebook, client, sign_in):
    facebook.say("hi")
    facebook.press_menu(talk.START, "Get a quote")
    assert ChatSession.objects.count() == 2
    sign_in("Admin")
    url = f"/admin/messenger/messengerthread/{facebook.thread.pk}/delete/"
    client.post(url, {"post": "yes"})
    assert not MessengerThread.objects.exists()
    assert not ChatSession.objects.exists()
    assert not ChatMessage.objects.exists()


def test_the_settings_page_shows_the_address_and_missing_keys(client, sign_in, clean_queue):
    sign_in("Admin")
    page = client.get("/admin/messenger/messengersettings/", follow=True).content.decode()
    assert "/hooks/meta/messenger/" in page
    assert "<strong>Missing</strong>: Facebook Page access token" in page
    assert "not set to live" in page
    done = client.post("/admin/messenger/messengersettings/page-menu/", follow=True)
    assert "Nothing was sent to Facebook" in done.content.decode()


def test_deleting_from_a_search_by_phone_deletes_the_person_too(facebook, client, sign_in):
    facebook.say("hi")
    facebook.tap("Talk to a person")
    facebook.say("904 555 0142")
    sign_in("Admin")
    listing = "/admin/messenger/messengerthread/?q=9045550142"
    client.post(
        listing,
        {"action": "delete_selected", "_selected_action": [facebook.thread.pk], "post": "yes"},
    )
    assert not MessengerThread.objects.exists()
    assert not ChatSession.objects.exists()
