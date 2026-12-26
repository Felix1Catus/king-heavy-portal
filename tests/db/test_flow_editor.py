"""C2, C7, C8: the editor's endpoints, publishing and the test chat (chat.md sections 7 to 9)."""

import json
import re
from datetime import timedelta

import pytest
from django.apps import apps
from django.test import Client
from django.utils import timezone

from apps.chat import actions
from apps.chat import service as chat_service
from apps.chat.models import ChatSession
from apps.core import csp
from apps.core.models import ActivityEvent, SiteSettings, TestAddress
from apps.flows import service
from apps.flows.models import Flow, FlowEdit, FlowPresence, FlowVersion
from apps.messaging.models import Template
from chatengine import edits
from chatengine.types import Action, Press

from .test_chat_service import publish_wording

pytestmark = pytest.mark.django_db


@pytest.fixture
def flow():
    return Flow.objects.select_related("published").get(key="chat")


class Editor:
    """One signed-in person with the editor open."""

    def __init__(self, user, flow):
        self.user, self.flow = user, flow
        self.client = Client()
        self.client.force_login(user)

    def url(self, rest):
        return f"/portal/flows/{self.flow.pk}/{rest}"

    def get(self, rest):
        return self.client.get(self.url(rest))

    def rev(self):
        return Flow.objects.get(pk=self.flow.pk).draft_rev

    def post(self, rest, rev=None, **body):
        body["rev"] = self.rev() if rev is None else rev
        return self.client.post(self.url(rest), json.dumps(body), content_type="application/json")

    def change(self, op, rev=None, **data):
        return self.post("change", rev, op=op, **data)

    def draft(self):
        return Flow.objects.get(pk=self.flow.pk).draft

    def step(self, step_id):
        return edits.find_step(self.draft(), step_id)


@pytest.fixture
def editor(make_user, flow):
    def make(role="Manager", email=None):
        user = make_user(role, email)
        user.skipped_authenticator_at = timezone.now()
        user.save()
        return Editor(user, flow)

    return make


def first_menu(who):
    return who.step(who.draft()["start"])


def test_state_holds_what_the_page_draws(editor):
    who = editor()
    start = who.draft()["start"]
    state = who.get(f"state?selected={start}").json()
    assert {n["id"] for n in state["nodes"]} == {s["id"] for s in who.draft()["steps"]}
    assert state["edges"]
    assert state["selected"] == start
    assert "<textarea" in state["panel"]
    assert state["rev"] == 0
    assert state["version"] == 1
    assert not state["dirty"]
    assert state["issues"] == []
    assert not state["canUndo"]
    assert not state["canRedo"]


def test_a_change_is_saved_and_a_stale_one_gets_409_with_the_chart(editor):
    dana, lee = editor(), editor("Admin")
    start = dana.draft()["start"]
    saved = dana.change("set_text", step=start, text="Hi there", selected=start).json()
    assert saved["rev"] == 1
    assert saved["dirty"]
    assert saved["canUndo"]
    assert dana.step(start)["text"] == "Hi there"

    refused = lee.change("set_text", rev=0, step=start, text="Mine", selected=start)
    assert refused.status_code == 409
    assert refused.json()["rev"] == 1
    assert "changed the chart" in refused.json()["notice"]
    assert dana.user.email in refused.json()["notice"]
    assert lee.step(start)["text"] == "Hi there"


def test_a_line_to_its_own_step_is_refused(editor):
    who = editor()
    menu = first_menu(who)
    button = menu["buttons"][0]
    answer = who.change("connect", step=menu["id"], button=button["id"], target=menu["id"]).json()
    assert "own step" in answer["notice"]
    assert answer["rev"] == 0
    assert not FlowEdit.objects.exists()


@pytest.mark.parametrize("body", ["", "[]", "{", '{"op": "move"}', '{"op": 3, "rev": 0}'])
def test_a_request_that_cannot_be_read_is_400(editor, body):
    who = editor()
    response = who.client.post(who.url("change"), body, content_type="application/json")
    assert response.status_code == 400


def test_a_nul_character_is_dropped_not_stored(editor):
    who = editor()
    start = who.draft()["start"]
    assert who.change("set_text", step=start, text="a\x00b").status_code == 200
    assert who.step(start)["text"] == "ab"


def test_undo_keeps_a_colleagues_edit(editor):
    dana, lee = editor(), editor("Admin")
    start = dana.draft()["start"]
    other = next(s["id"] for s in dana.draft()["steps"] if s["id"] != start)
    was = dana.step(start)["text"]
    dana.change("set_text", step=start, text="Dana's words")
    lee.change("set_text", step=other, text="Lee's words")

    undone = dana.change("undo").json()
    assert undone["canRedo"]
    assert not undone["canUndo"]
    assert dana.step(start)["text"] == was
    assert dana.step(other)["text"] == "Lee's words"
    dana.change("redo")
    assert dana.step(start)["text"] == "Dana's words"
    assert dana.step(other)["text"] == "Lee's words"


def test_an_undo_that_would_overwrite_a_colleague_is_refused_and_does_not_block(editor):
    dana, lee = editor(), editor("Admin")
    start = dana.draft()["start"]
    other = next(s["id"] for s in dana.draft()["steps"] if s["id"] != start)
    was = dana.step(other)["text"]
    dana.change("set_text", step=other, text="first")
    dana.change("set_text", step=start, text="second")
    lee.change("set_text", step=start, text="Lee's")

    assert dana.change("undo").json()["notice"] == edits.CANNOT_UNDO
    assert dana.step(start)["text"] == "Lee's"
    dana.change("undo")  # the older change is still within reach
    assert dana.step(other)["text"] == was


def test_a_new_edit_ends_only_ones_own_redo_and_history_stops_at_100(editor, monkeypatch):
    monkeypatch.setattr(service, "HISTORY", 3)
    who = editor()
    start = who.draft()["start"]
    for n in range(5):
        who.change("set_text", step=start, text=f"text {n}")
    assert FlowEdit.objects.count() == 3
    who.change("undo")
    who.change("set_text", step=start, text="new")
    assert not FlowEdit.objects.filter(undone=True).exists()
    assert who.change("redo").json()["notice"] == service.NOTHING_TO_REDO


def test_only_an_admin_sets_a_typed_in_address(editor):
    manager, admin = editor(), editor("Admin")
    start = manager.draft()["start"]
    action = {"type": "send_email", "to": {"kind": "custom", "value": "x@example.com"}}
    refused = manager.change("add_action", step=start, subject="s", body="b", **action).json()
    assert refused["notice"] == edits.ADMIN_ONLY
    assert refused["rev"] == 0
    assert (
        admin.change("add_action", step=start, subject="s", body="b", **action).json()["rev"] == 1
    )
    assert manager.change("copy_step", step=start).json()["notice"] == edits.ADMIN_ONLY


def test_others_are_shown_while_they_ping(editor):
    dana, lee = editor(), editor("Admin")
    assert dana.get("ping").json() == {"rev": 0, "others": [], "by": ""}
    assert lee.get("ping").json()["others"] == [dana.user.email]
    lee.get("ping")
    assert FlowPresence.objects.count() == 2
    FlowPresence.objects.filter(user=dana.user).update(
        seen_at=timezone.now() - timedelta(minutes=2)
    )
    assert lee.get("ping").json()["others"] == []


def test_json_answers_401_403_and_needs_the_csrf_token(editor, flow, make_user):
    base = f"/portal/flows/{flow.pk}/"
    nobody = Client()
    assert nobody.get(base + "state").status_code == 401
    assert nobody.post(base + "publish", "{}", content_type="application/json").status_code == 401
    staff = editor("Staff")
    assert staff.post("change", op="undo").status_code == 403

    who = editor()
    strict = Client(enforce_csrf_checks=True)
    strict.force_login(who.user)
    body = json.dumps({"rev": 0, "op": "undo"})
    assert strict.post(base + "change", body, content_type="application/json").status_code == 403
    strict.get(base + "edit")
    token = strict.cookies["csrftoken"].value
    sent = strict.post(
        base + "change", body, content_type="application/json", headers={"X-CSRFToken": token}
    )
    assert sent.status_code == 200
    assert Client().get(base + "edit").status_code == 302


def test_the_pages_carry_the_strict_policy(editor):
    who = editor()
    page = who.get("edit")
    assert page["Content-Security-Policy"] == csp.STRICT
    frame = who.get("test")
    assert frame["Content-Security-Policy"] == csp.OWN_FRAME
    assert frame["X-Frame-Options"] == "SAMEORIGIN"
    for response in (page, frame):
        html = response.content.decode()
        assert not re.search(r"<script(?![^>]*\bsrc=)|<style|\sstyle=|\son[a-z]+=", html)


# Publishing.


def test_publish_adds_a_version_and_logs_it(editor):
    who = editor()
    start = who.draft()["start"]
    who.change("set_text", step=start, text="New greeting")
    done = who.post("publish", note="greeting").json()
    assert done["published"]
    assert done["version"] == 2
    assert not done["dirty"]
    version = FlowVersion.objects.get(flow=who.flow, number=2)
    assert version.graph == who.draft()
    assert version.published_by == who.user
    event = ActivityEvent.objects.get(verb="flow.published")
    assert event.actor == who.user
    assert event.data == {"number": 2, "note": "greeting"}

    again = who.post("publish", note="").json()  # a second press adds nothing
    assert not again["published"]
    assert FlowVersion.objects.filter(flow=who.flow).count() == 2
    assert who.post("publish", rev=0).status_code == 409


@pytest.mark.parametrize("broken", ["loose button", "dead end", "endless loop"])
def test_a_broken_chart_is_not_published_and_says_where(editor, broken):
    who = editor()
    menu = first_menu(who)
    button = menu["buttons"][0]
    if broken == "loose button":
        who.change("connect", step=menu["id"], button=button["id"], target="")
        where = menu["id"]
    else:
        where = who.change("add_step", kind="menu", x=0, y=0).json()["selected"]
        who.change("connect", step=menu["id"], button=button["id"], target=where)
        if broken == "endless loop":
            second = who.change("add_step", kind="message", x=0, y=0).json()["selected"]
            inner = who.step(where)["buttons"][0]["id"]
            who.change("connect", step=where, button=inner, target=second)
            back = who.step(second)["buttons"][0]["id"]
            who.change("connect", step=second, button=back, target=where)
    response = who.post("publish")
    assert response.status_code == 422
    errors = [i for i in response.json()["issues"] if i["level"] == "error"]
    assert any(i["step"] == where for i in errors), errors
    assert FlowVersion.objects.filter(flow=who.flow).count() == 1
    assert not ActivityEvent.objects.filter(verb="flow.published").exists()


def test_a_chat_opened_before_publish_finishes_on_the_old_version(editor):
    who = editor()
    menu = first_menu(who)
    old = chat_service.published()
    turn = chat_service.start(old.pk, Press(seq=1, button="nothing"), "203.0.113.5")
    who.change("set_text", step=menu["id"], text="Changed greeting")
    assert who.post("publish").json()["published"]

    button = menu["buttons"][0]["id"]
    seq = turn.session.state["seq"]
    later = chat_service.submit(turn.token, Press(seq=seq, button=button), "203.0.113.5")
    assert later.session.flow_version == old
    assert later.session.state["seq"] > seq
    listed = who.get("versions").json()["versions"]
    assert [v["number"] for v in listed] == [2, 1]
    assert [v["openChats"] for v in listed] == [0, 1]
    assert listed[0]["current"]
    assert ChatSession.objects.count() == 1


def test_restore_is_one_call_and_the_old_draft_can_be_undone(editor):
    who = editor()
    start = who.draft()["start"]
    was = who.step(start)["text"]
    who.change("set_text", step=start, text="Second")
    who.post("publish")
    who.change("set_text", step=start, text="Unpublished")

    done = who.post("versions/1/restore").json()
    assert done["published"]
    assert done["version"] == 3
    assert not done["dirty"]
    version = FlowVersion.objects.get(flow=who.flow, number=3)
    assert version.restored_from.number == 1
    assert version.note == "Restored from v1"
    assert who.step(start)["text"] == was
    event = ActivityEvent.objects.get(verb="flow.restored")
    assert event.data == {"restored": 1, "published": 3}
    who.change("undo")
    assert who.step(start)["text"] == "Unpublished"
    assert who.post("versions/99/restore").status_code == 404


def test_restore_of_a_version_broken_today_loads_the_draft_only(editor):
    who = editor()
    start = who.draft()["start"]
    who.change("set_text", step=start, text="Second")
    who.post("publish")
    # The machine the first menu offers is withdrawn: version 1 no longer passes the check.
    code = next(b["value"] for b in who.step(start)["buttons"] if b.get("value"))
    apps.get_model("catalog.Equipment").objects.filter(code=code).update(active=False)

    done = who.post("versions/1/restore")
    assert done.status_code == 200
    assert not done.json()["published"]
    assert any(i["level"] == "error" for i in done.json()["issues"])
    assert done.json()["dirty"]
    assert done.json()["version"] == 2


def test_discard_returns_to_what_visitors_see_and_ids_are_not_reused(editor):
    who = editor()
    live = who.draft()
    added = who.change("add_step", kind="end", x=0, y=0).json()["selected"]
    used = who.draft()["next"]
    done = who.post("discard").json()
    assert not done["dirty"]
    assert who.step(added) is None
    assert who.draft()["next"] == used > live["next"]
    who.change("undo")
    assert who.step(added)


def test_a_manager_cannot_restore_a_removed_typed_in_address(editor):
    admin, manager = editor("Admin"), editor()
    start = admin.draft()["start"]
    to = {"kind": "custom", "value": "gone@example.com"}
    added = admin.change("add_action", step=start, type="send_email", to=to, subject="s", body="b")
    assert added.json()["rev"] == 1
    assert admin.post("publish").json()["published"]
    action = admin.step(start)["actions"][0]["id"]
    admin.change("remove_action", step=start, action=action)
    assert admin.post("publish").json()["published"]

    refused = manager.post("versions/2/restore")
    assert refused.status_code == 403
    assert refused.json()["error"] == service.ADMIN_RESTORE
    assert manager.draft() == FlowVersion.objects.get(flow=manager.flow, number=3).graph
    assert admin.post("versions/2/restore").json()["published"]


# The test chat.


def row_counts():
    skipped = {"sessions", "admin", "contenttypes"}
    return {
        model._meta.label: model.objects.count()
        for model in apps.get_models()
        if model._meta.app_label not in skipped
    }


class Frame:
    """The test chat as the iframe drives it."""

    def __init__(self, who):
        self.who = who
        self.read(who.get("test"))

    def read(self, response):
        assert response.status_code == 200
        self.html = response.content.decode()
        found = re.search(r'name="t" value="([^"]+)"', self.html)
        self.token = found and found[1]
        seq = re.search(r'name="seq" value="(\d+)"', self.html)
        self.seq = seq and seq[1]
        step = re.search(r'data-step="([^"]*)"', self.html)
        self.step = step and step[1]

    def send(self, type, **more):
        data = {"t": self.token, "seq": self.seq, "type": type, **more}
        self.read(self.who.client.post(self.who.url("test/event"), data))

    def press(self, label):
        button = re.search(rf'value="(press:b\d+)">{re.escape(label)}<', self.html)
        self.send(button[1])

    def answer(self, text):
        self.send("answer", text=text)


def test_the_test_chat_runs_the_draft_prints_effects_and_writes_nothing(editor):
    who = editor()
    start = who.draft()["start"]
    who.change("set_text", step=start, text="Draft greeting")
    who.change(
        "add_action",
        step=start,
        button=who.step(start)["buttons"][0]["id"],
        type="send_email",
        to={"kind": "role", "value": "Manager"},
        subject="Someone picked a machine",
        body="Machine: {machine}",
    )
    before = row_counts()
    frame = Frame(who)
    assert "Draft greeting" in frame.html
    assert frame.step == start
    label = who.step(start)["buttons"][0]["label"]
    frame.press(label)
    assert "Would email Managers: Someone picked a machine" in frame.html
    assert frame.step != start
    frame.send("handover")
    frame.answer("904-555-0142")
    assert "Would save a lead and alert the team" in frame.html
    assert row_counts() == before


def test_the_test_chat_stops_when_the_chart_changes(editor):
    who = editor()
    frame = Frame(who)
    who.change("set_text", step=who.draft()["start"], text="Moved on")
    frame.send("handover")
    assert "restart the test" in frame.html
    assert frame.token is None


def test_a_test_token_of_another_person_or_tampered_with_is_refused(editor):
    dana, lee = editor(), editor("Admin")
    frame = Frame(dana)
    for who, token in ((lee, frame.token), (dana, frame.token[:-2] + "xx")):
        data = {"t": token, "seq": frame.seq, "type": "handover"}
        response = who.client.post(who.url("test/event"), data)
        assert "restart the test" in response.content.decode()


def test_the_test_chat_goes_through_consent_and_confirm_without_saving(editor):
    publish_wording()
    who = editor()
    end = next(s for s in who.draft()["steps"] if s.get("mode") == "quote")
    who.change("add_action", step=end["id"], type="notify_team")
    before = row_counts()
    frame = Frame(who)
    frame.press(who.step(who.draft()["start"])["buttons"][0]["label"])
    for _ in range(20):
        if 'value="confirm"' in frame.html:
            break
        if 'value="agree"' in frame.html:
            frame.send("agree", ticked="sms_quote")
        elif 'value="answer"' in frame.html:
            kind = re.search(r'<input id="answer"[^>]*type="(\w[\w-]*)"', frame.html)
            kind = kind and kind[1]
            soon = timezone.localtime() + timedelta(days=3 if "return" not in frame.html else 6)
            frame.answer(
                {
                    "tel": "904-555-0142",
                    "email": "sam@example.com",
                    "datetime-local": f"{soon:%Y-%m-%d}T10:00",
                }.get(kind, "Sam" if 'autocomplete="name"' in frame.html else "32205")
            )
            if "aria-invalid" in frame.html:
                later = timezone.localtime() + timedelta(days=9)
                frame.answer(f"{later:%Y-%m-%d}T10:00")
        elif 'value="skip"' in frame.html:
            frame.send("skip")
        else:
            frame.send(re.search(r'value="(press:b\d+)"', frame.html)[1])
    frame.send("confirm")
    assert "Would save this quote request" in frame.html
    assert "Would record consent: sms_quote ticked." in frame.html
    assert "Would email all users: Chat:" in frame.html
    assert row_counts() == before


def test_what_each_action_would_send_is_printed(make_user):
    make_user("Manager")
    site = SiteSettings.load()
    answers = {"phone": "+19045550142", "name": "Sam Lee", "machine": "317g"}
    template = Template.objects.create(
        name="Thanks", channel="sms", category="visitor", body="Thanks {first_name}"
    )

    def said(type, kind, value="", **fields):
        to = {"kind": kind, "value": value}
        return actions.preview(Action("a1", type, to=to, **fields), answers, site)

    visitor = said("send_sms", "visitor", template=str(template.pk))
    assert visitor == "Would text the customer (+19045550142):\nThanks Sam"
    custom = said("send_email", "custom", "x@example.com", subject="Lead", body="{name}")
    assert custom == f"Would email x@example.com: Lead\nSam Lee\n{actions.HELD}"
    TestAddress.objects.create(channel="email", address="x@example.com")
    custom = said("send_email", "custom", "x@example.com", subject="Lead", body="{name}")
    assert custom == "Would email x@example.com: Lead\nSam Lee"
    nobody = said("send_sms", "role", "manager", body="Hi")
    assert nobody.startswith("Would text Managers:\nHi\n(Would not reach everyone:")
    assert "main number untested" in said("send_sms", "main_number", body="Hi")


def test_a_draft_the_engine_cannot_run_gets_a_message_not_an_error_page(editor):
    who = editor()
    Flow.objects.filter(pk=who.flow.pk).update(draft={"schema": 1})
    response = who.get("test")
    assert response.status_code == 200
    assert "cannot run this chart yet" in response.content.decode()


def test_the_panel_draws_every_kind_of_step_and_action(editor):
    who = editor("Admin")
    template = Template.objects.create(
        name="Thanks", category=Template.Category.VISITOR, channel="email", subject="s", body="b"
    )
    for kind in ("message", "menu", "question", "condition", "action", "end"):
        new = who.change("add_step", kind=kind, x=0, y=0).json()["selected"]
        panel = who.get(f"state?selected={new}").json()["panel"]
        assert f'value="{kind}" selected' in panel
    condition = next(s for s in who.draft()["steps"] if s["kind"] == "condition")
    state = who.change(
        "set_step", step=condition["id"], test_var="machine", test_op="is", selected=condition["id"]
    ).json()
    assert 'name="test_value"' in state["panel"]
    quote = next(s for s in who.draft()["steps"] if s.get("mode") == "quote")
    for kind in ("send_email", "send_sms", "notify_team", "create_lead", "handover"):
        who.change("add_action", step=quote["id"], type=kind)
    email = who.step(quote["id"])["actions"][0]["id"]
    for to, shows in [
        ("role", "choose a role"),
        ("user", "choose a person"),
        ("custom", "Email address"),
        ("visitor", "Thanks"),
    ]:
        state = who.change(
            "set_action", step=quote["id"], action=email, to_kind=to, selected=quote["id"]
        ).json()
        assert shows in state["panel"], to
    who.change("set_action", step=quote["id"], action=email, template=str(template.pk))
    panel = who.get(f"state?selected={quote['id']}").json()["panel"]
    assert f'value="{template.pk}" selected' in panel
    assert "choose who gets it" in panel  # the text message has nobody yet


def test_a_lone_surrogate_is_dropped_not_stored(editor):
    who = editor()
    menu = first_menu(who)
    assert who.change("set_text", step=menu["id"], text="hi \ud800").status_code == 200
    assert who.step(menu["id"])["text"] == "hi"
    assert who.change("add_button", step=menu["id"], label="x\udfff").status_code == 200
    assert who.step(menu["id"])["buttons"][-1]["label"] == "x"
    assert who.post("publish", note="n\udc00").status_code in (200, 422)


def test_an_undo_only_an_admin_could_make_does_not_block_the_older_ones(editor):
    manager, admin = editor(), editor("Admin")
    start = manager.draft()["start"]
    was = manager.step(start)["text"]
    manager.change("set_text", step=start, text="Manager's words")
    admin.change(
        "add_action",
        step=start,
        type="send_email",
        to={"kind": "custom", "value": "x@example.com"},
        subject="s",
        body="b",
    )
    action = manager.step(start)["actions"][0]["id"]
    manager.change("remove_action", step=start, action=action)

    assert manager.change("undo").json()["notice"].startswith(edits.ADMIN_ONLY)
    assert "actions" not in manager.step(start)
    manager.change("undo")
    assert manager.step(start)["text"] == was


def test_the_page_is_told_about_test_mode_and_good_news(editor):
    who = editor()
    state = who.get("state").json()
    assert state["testMode"] == SiteSettings.load().test_mode
    assert not state["ok"]
    assert who.post("discard").json()["ok"]


def test_an_actions_problem_is_shown_beside_it_and_the_test_chat_claims_no_saving(editor):
    who = editor()
    menu = first_menu(who)
    button = menu["buttons"][0]["id"]
    who.change("add_action", step=menu["id"], button=button, type="send_email")
    panel = who.get(f"state?selected={menu['id']}").json()["panel"]
    block = panel.split(f'data-key="{menu["id"]}-{button}"')[1]
    assert "no one chosen to receive it" in block.split("</details>")[0]
    assert "This chat is saved" not in who.get("test").content.decode()
