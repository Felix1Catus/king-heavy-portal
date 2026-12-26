"""C3, C4, C6, C9: someone who does not program changes the chat, publishes and it works.

SHOTS=<folder> saves what the editor looks like, to look at.
"""

import os
import re
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.db import connections
from django.test import Client
from playwright.sync_api import expect

from apps.accounts.models import User
from apps.core.models import TestAddress
from apps.flows import service
from apps.flows.models import Flow, FlowVersion
from apps.messaging.models import FakeCall, Message
from tests.conftest import enrol

from .conftest import WATCH

pytestmark = pytest.mark.browser

LINE_MIDDLE = (
    "p => { const m = p.getPointAtLength(p.getTotalLength() * 0.5)"
    ".matrixTransform(p.getScreenCTM()); return [m.x, m.y]; }"
)


def in_a_thread(job):
    """Run it outside Playwright's event loop, where the worker can start its own."""

    def run():
        try:
            job()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(1) as pool:
        pool.submit(run).result()


def staff(email, role, first="", last=""):
    user = User.objects.create_user(
        email, "a-long-test-password", is_staff=True, first_name=first, last_name=last
    )
    user.groups.add(Group.objects.get(name=role))
    enrol(user)
    return user


def open_editor(page, live_server, user):
    cache.clear()
    client = Client()
    client.force_login(user)
    session = client.cookies["sessionid"].value
    page.context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
    flow = Flow.objects.get(key="chat")
    page.goto(f"{live_server.url}/portal/flows/{flow.pk}/edit")
    expect(page.locator(".vue-flow__node")).to_have_count(len(flow.draft["steps"]))
    expect(page.locator("#status")).to_have_text("Saved")
    return flow


def draft():
    graph = Flow.objects.get(key="chat").draft
    return {step["id"]: step for step in graph["steps"]}


def saved(page):
    expect(page.locator("#status")).to_have_text("Saved")


def node(page, step):
    return page.locator(f'.vue-flow__node[data-id="{step}"]')


def dot(page, step, button):
    return node(page, step).locator(f'.vue-flow__handle[data-handleid="{button}"]')


def centre(locator):
    box = locator.bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def drag(page, start, end):
    page.mouse.move(*start)
    page.mouse.down()
    page.mouse.move(*end, steps=12)
    page.mouse.up()


def shot(page, name):
    if folder := os.environ.get("SHOTS"):
        page.wait_for_timeout(400)
        page.screenshot(path=f"{folder}/{name}.png")


def clean(page):
    assert page.evaluate("window.violations") == []


def test_a_manager_changes_the_chat_publishes_and_one_email_is_sent(
    page, live_server, errors, run_jobs, browser
):
    manager = staff("morgan@example.com", "Manager", "Morgan", "Lee")
    dana = staff("dana@example.com", "Staff", "Dana", "Reed")
    TestAddress.objects.create(channel="email", address="dana@example.com")
    page.set_viewport_size({"width": 1440, "height": 900})
    open_editor(page, live_server, manager)
    expect(page.locator("#live")).to_have_text("Live: version 1")
    shot(page, "start")

    # Wording.
    node(page, "s1").locator(".step-title").click()
    words = page.get_by_label("What the chat says")
    words.fill("Hi! Which machine do you need?")
    words.blur()
    expect(node(page, "s1").locator(".step-text")).to_have_text("Hi! Which machine do you need?")
    saved(page)

    # A new button, which saves a machine.
    page.get_by_placeholder("New button wording").fill("Trencher")
    page.get_by_role("button", name="Add button").click()
    expect(node(page, "s1").locator(".step-button")).to_have_count(5)
    saved(page)
    new = draft()["s1"]["buttons"][-1]["id"]
    row = page.locator(f'#panel li[data-button="{new}"]')
    row.get_by_label("Saves").select_option(label="35P")
    saved(page)
    expect(page.locator("#warnings")).to_contain_text("goes nowhere")

    # Draw its line, then drag the line's end to another step.
    page.click("#fit")
    page.wait_for_timeout(300)
    drag(page, centre(dot(page, "s1", new)), centre(node(page, "s2").locator(".step-title")))
    expect(page.locator(f'.vue-flow__edge[data-id="s1-{new}"]')).to_have_count(1)
    saved(page)
    assert draft()["s1"]["buttons"][-1]["target"] == "s2"
    line = page.locator(f'.vue-flow__edge[data-id="s1-{new}"]')
    line.locator(".vue-flow__edge-path").dispatch_event("click")
    expect(line).to_have_class(re.compile(r"\bselected\b"))
    end = line.locator(".vue-flow__edgeupdater-target")
    drag(page, centre(end), centre(node(page, "s11").locator(".step-title")))
    expect(page.locator("#status")).to_have_text("Saved")
    page.wait_for_function("() => document.querySelector('#undo').disabled === false")
    assert draft()["s1"]["buttons"][-1]["target"] == "s11"

    # An email when the button is pressed.
    node(page, "s1").locator(".step-title").click()
    row.get_by_text("When this button is pressed, also").click()
    row.get_by_label("What to do").select_option(label="Send an email")
    row.get_by_role("button", name="Add", exact=True).click()
    row.get_by_label("Send to").select_option(label="one person")
    row.locator('select[name="to_value"]').select_option(label="Dana Reed")
    subject = row.get_by_label("Subject")
    subject.fill("Someone wants the trencher")
    subject.blur()
    saved(page)
    expect(page.locator("#warnings")).not_to_contain_text("Fix before publishing")
    action = draft()["s1"]["buttons"][-1]["actions"][0]
    assert action["to"] == {"kind": "user", "value": str(dana.pk)}
    # Opened afresh, the chart starts at its first step at a readable size.
    page.reload()
    saved(page)
    node(page, "s1").locator(".step-title").click()
    row.get_by_label("Subject").scroll_into_view_if_needed()
    shot(page, "stage-c-editor-desktop")

    # The test chat runs the draft and only says what it would do.
    page.get_by_role("button", name="Test chat").click()
    test = page.frame_locator("#test-frame")
    test.get_by_role("button", name="Trencher").click()
    expect(test.locator(".note")).to_contain_text("Would email Dana Reed")
    expect(node(page, "s11")).to_have_class(re.compile(r"\btesting\b"))
    shot(page, "stage-c-test-chat-desktop")
    assert not Message.objects.exists()

    # Publish.
    page.get_by_role("button", name="Publish", exact=True).click()
    page.get_by_label("What did you change?").fill("Trencher button")
    shot(page, "stage-c-publish-desktop")
    page.get_by_role("button", name="Publish now").click()
    expect(page.locator("#live")).to_have_text("Live: version 2")

    # A visitor.
    context = browser.new_context()
    visitor = context.new_page()
    visitor.goto(f"{live_server.url}/chat/frame")
    expect(visitor.locator("#log")).to_contain_text("Which machine do you need?")
    visitor.get_by_role("button", name="Trencher").click()
    expect(visitor.get_by_role("checkbox")).to_have_count(2)
    expect(visitor.locator("#screen")).to_contain_text("Hydraulic hammer")
    expect(visitor.locator("#screen")).to_contain_text("Digging bucket")
    context.close()
    for _ in range(2):  # the action is a job, and sending is a job of its own
        in_a_thread(run_jobs)
    assert [(m.channel, m.to_address) for m in Message.objects.all()] == [
        ("email", "dana@example.com")
    ]
    assert FakeCall.objects.count() == 1

    # Versions: the one before is one click away.
    page.get_by_role("button", name="Versions").click()
    expect(page.locator("#version-list li")).to_have_count(2)
    shot(page, "stage-c-versions-desktop")
    page.get_by_role("button", name="Restore version 1").click()
    expect(page.locator("#live")).to_have_text("Live: version 3")
    assert FlowVersion.objects.get(number=3).restored_from.number == 1
    assert errors == []
    clean(page)


def test_steps_are_added_copied_deleted_undone_and_discarded(page, live_server, errors):
    manager = staff("morgan@example.com", "Manager")
    open_editor(page, live_server, manager)
    count = page.locator(".vue-flow__node").count()

    page.get_by_text("Add step", exact=True).click()
    page.get_by_role("button", name="Question to type an answer to").click()
    expect(page.locator(".vue-flow__node")).to_have_count(count + 1)
    new = page.locator(".vue-flow__node.chosen")
    expect(new).to_be_in_viewport()
    saved(page)
    page.get_by_label("The answer is a").select_option(label="email address")
    saved(page)
    page.get_by_label("Can they skip it?").select_option(label="Yes, show a Skip button")
    saved(page)
    page.get_by_role("button", name="Copy step").click()
    expect(page.locator(".vue-flow__node")).to_have_count(count + 2)
    saved(page)
    page.get_by_role("button", name="Delete step").click()
    page.locator("#confirm-yes").click()
    expect(page.locator(".vue-flow__node")).to_have_count(count + 1)
    saved(page)
    page.click("#undo")
    expect(page.locator(".vue-flow__node")).to_have_count(count + 2)
    page.click("#redo")
    expect(page.locator(".vue-flow__node")).to_have_count(count + 1)

    # A box dragged lands on the grid and stays after a reload.
    page.click("#fit")
    page.wait_for_timeout(300)
    before = draft()["s3"]["x"]
    start = centre(node(page, "s3").locator(".step-title"))
    drag(page, start, (start[0] + 103, start[1] + 37))
    page.wait_for_function("() => document.querySelector('#status').textContent === 'Saved'")
    moved = draft()["s3"]
    assert moved["x"] != before
    assert moved["x"] % 20 == moved["y"] % 20 == 0
    page.reload()
    expect(page.locator(".vue-flow__node")).to_have_count(count + 1)

    # Publishing is refused while something is loose, and the problem leads to its step.
    page.get_by_role("button", name="Publish", exact=True).click()
    expect(page.locator("#publish-text")).to_contain_text("must be fixed first")
    expect(page.locator("#publish-yes")).to_be_hidden()
    page.get_by_role("button", name="Cancel").click()
    page.locator("#warnings .errors button").first.click()
    expect(page.locator("#panel h2")).to_contain_text("Step")
    shot(page, "stage-c-problems")

    page.get_by_role("button", name="Discard changes").click()
    page.locator("#confirm-yes").click()
    expect(page.locator(".vue-flow__node")).to_have_count(count)
    expect(page.locator("#live")).to_have_text("Live: version 1")

    # Every step has a panel, for a keyboard too.
    for step in draft():
        page.evaluate("document.activeElement.blur()")
        node(page, step).locator(".step-title").dispatch_event("click")
        expect(page.locator("#panel h2")).to_contain_text(f"Step {step[1:]}")
    assert errors == []
    clean(page)


def test_two_people_at_once_and_a_slow_link(page, live_server, errors, browser, monkeypatch):
    dana = staff("dana@example.com", "Manager", "Dana", "Reed")
    morgan = staff("morgan@example.com", "Manager", "Morgan", "Lee")
    open_editor(page, live_server, dana)
    context = browser.new_context()
    other = context.new_page()
    other.add_init_script(WATCH)
    open_editor(other, live_server, morgan)
    expect(other.locator("#others")).to_have_text("Dana Reed is editing too")

    for window in (page, other):
        window.click("#fit")
        window.wait_for_timeout(300)
    node(other, "s3").locator(".step-title").click()
    node(page, "s1").locator(".step-title").click()
    words = page.get_by_label("What the chat says")
    words.fill("Dana was here first.")
    words.blur()
    saved(page)

    # Morgan's chart is out of date: the change is refused, the words are kept.
    theirs = other.get_by_label("What the chat says")
    theirs.fill("Morgan's own words.")
    theirs.blur()
    expect(other.locator("#status")).to_contain_text("Dana Reed changed the chart")
    expect(theirs).to_have_value("Morgan's own words.")
    expect(node(other, "s1").locator(".step-text")).to_have_text("Dana was here first.")
    other.get_by_role("button", name="Save my wording").click()
    expect(node(other, "s3").locator(".step-text")).to_have_text("Morgan's own words.")
    saved(other)
    assert draft()["s1"]["text"] == "Dana was here first."

    # Morgan's undo takes back only Morgan's change.
    other.click("#undo")
    expect(node(other, "s3").locator(".step-text")).to_contain_text("certified operator")
    assert draft()["s1"]["text"] == "Dana was here first."
    context.close()

    # Replies 1.5 seconds late: what is typed meanwhile is not lost.
    change = service.change

    def slow(*args):
        time.sleep(1.5)
        return change(*args)

    monkeypatch.setattr(service, "change", slow)
    page.reload()
    saved(page)
    node(page, "s1").locator(".step-title").click()
    words = page.get_by_label("What the chat says")
    words.fill("Slow words.")
    words.blur()
    label = page.locator("#label-b1")
    label.click()
    label.fill("317G loader")
    page.wait_for_timeout(2500)
    expect(label).to_have_value("317G loader")
    label.blur()
    expect(node(page, "s1").locator(".step-button").first).to_have_text("317G loader")
    saved(page)
    assert draft()["s1"]["text"] == "Slow words."
    assert [e for e in errors if "409" not in e] == []
    clean(page)


def test_a_tablet_by_touch(browser, live_server):
    manager = staff("morgan@example.com", "Manager")
    context = browser.new_context(
        viewport={"width": 820, "height": 1180}, has_touch=True, is_mobile=True
    )
    page = context.new_page()
    problems = []
    page.on("pageerror", lambda error: problems.append(str(error)))
    page.add_init_script(WATCH)
    open_editor(page, live_server, manager)

    node(page, "s1").locator(".step-title").tap()
    page.get_by_placeholder("New button wording").fill("Trencher")
    page.get_by_role("button", name="Add button").tap()
    expect(node(page, "s1").locator(".step-button")).to_have_count(5)
    saved(page)
    new = draft()["s1"]["buttons"][-1]["id"]
    page.locator(f'#panel li[data-button="{new}"]').get_by_label("Saves").select_option(label="35P")
    saved(page)

    # Connect by two taps: the blue dot, then the step.
    page.locator("#fit").tap()
    page.wait_for_timeout(300)
    dot(page, "s1", new).tap()
    page.touchscreen.tap(*centre(node(page, "s11").locator(".step-title")))
    expect(page.locator(f'.vue-flow__edge[data-id="s1-{new}"]')).to_have_count(1)
    saved(page)
    assert draft()["s1"]["buttons"][-1]["target"] == "s11"
    page.reload()
    saved(page)
    node(page, "s1").locator(".step-title").tap()
    shot(page, "stage-c-editor-tablet")

    page.get_by_role("button", name="Publish", exact=True).tap()
    page.get_by_role("button", name="Publish now").tap()
    expect(page.locator("#live")).to_have_text("Live: version 2")
    page.get_by_role("button", name="Test chat").tap()
    test = page.frame_locator("#test-frame")
    test.get_by_role("button", name="Trencher").tap()
    expect(test.locator("#screen")).to_contain_text("Digging bucket")
    shot(page, "stage-c-test-chat-tablet")
    for control in page.locator("header button:visible, aside button:visible").all():
        assert control.bounding_box()["height"] >= 44
    assert problems == []
    clean(page)
    context.close()


def test_nothing_of_a_colleagues_is_written_over_or_published_unseen(
    page, live_server, errors, browser
):
    dana = staff("dana@example.com", "Manager", "Dana", "Reed")
    morgan = staff("morgan@example.com", "Manager", "Morgan", "Lee")
    open_editor(page, live_server, dana)
    context = browser.new_context()
    other = context.new_page()
    other.add_init_script(WATCH)
    open_editor(other, live_server, morgan)

    def morgan_writes(step, words):
        node(other, step).locator(".step-title").dispatch_event("click")
        expect(other.locator("#panel h2")).to_contain_text(f"Step {step[1:]}")
        field = other.locator(f"#text-{step}")
        field.fill(words)
        field.blur()
        expect(node(other, step).locator(".step-text")).to_have_text(words)
        saved(other)

    def ping_arrives():  # without waiting the 15 seconds
        page.evaluate("window.dispatchEvent(new Event('khe:ping'))")
        expect(page.locator("#status")).to_contain_text("Morgan Lee changed the chart")

    # Dana is typing in the box Morgan changes: her save is refused, not laid over his.
    node(page, "s1").locator(".step-title").click()
    words = page.get_by_label("What the chat says")
    words.fill("Dana's words")
    morgan_writes("s1", "Morgan's words")
    ping_arrives()
    words.blur()
    expect(page.locator(".unsaved-note")).to_be_visible()
    expect(words).to_have_value("Dana's words")
    assert draft()["s1"]["text"] == "Morgan's words"
    page.get_by_role("button", name="Save my wording").click()
    expect(node(page, "s1").locator(".step-text")).to_have_text("Dana's words")
    saved(page)

    # The chart changes while Dana looks at the publish question: nothing goes live.
    other.reload()
    saved(other)
    page.get_by_role("button", name="Publish", exact=True).click()
    morgan_writes("s3", "Morgan HALF FINISHED")
    ping_arrives()
    page.get_by_role("button", name="Publish now").click()
    expect(page.locator("#status")).to_contain_text("Not published")
    assert Flow.objects.get(key="chat").published.number == 1

    # The same for Discard.
    page.get_by_role("button", name="Discard changes").click()
    morgan_writes("s4", "More from Morgan")
    ping_arrives()
    page.locator("#confirm-yes").click()
    expect(page.locator("#status")).to_contain_text("Nothing was discarded")
    assert draft()["s4"]["text"] == "More from Morgan"
    context.close()
    assert [e for e in errors if "409" not in e] == []
    clean(page)


def test_a_change_that_throws_things_away_asks_first(page, live_server, errors):
    open_editor(page, live_server, staff("morgan@example.com", "Manager"))
    node(page, "s1").locator(".step-title").click()
    kind = page.locator("#kind-s1")
    kind.select_option(label="End of the chat")
    expect(page.locator("#confirm-text")).to_contain_text("removes 4 buttons")
    page.get_by_role("button", name="Cancel").click()
    expect(kind).to_have_value("menu")
    assert len(draft()["s1"]["buttons"]) == 4

    page.get_by_text("Add step", exact=True).click()
    page.get_by_role("button", name="Buttons to choose from").click()
    saved(page)
    count = len(draft())
    page.get_by_role("button", name="Delete step").click()
    page.get_by_role("button", name="Cancel").click()
    assert len(draft()) == count

    # The publish question names what is wrong.
    page.get_by_role("button", name="Publish", exact=True).click()
    expect(page.locator("#publish-issues")).to_contain_text("goes nowhere")
    page.get_by_role("button", name="Cancel").click()
    assert errors == []
    clean(page)
