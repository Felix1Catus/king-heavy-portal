"""S6: Vue Flow draws, drags and connects under the strict policy, with no violation."""

import json
import re
from pathlib import Path

import pytest
from playwright.sync_api import expect

from apps.accounts.models import User
from apps.core import csp

pytestmark = pytest.mark.browser

FIXTURES = Path(__file__).resolve().parent / "fixtures"
WATCH = """
window.violations = [];
document.addEventListener('securitypolicyviolation',
  (e) => window.violations.push(`${e.effectiveDirective} ${e.blockedURI}`));
"""


@pytest.fixture
def errors(page):
    """Page errors and console errors; violations are recorded in the page by WATCH."""
    found = []
    page.on("pageerror", lambda error: found.append(str(error)))
    page.on("console", lambda m: found.append(m.text) if m.type == "error" else None)
    page.add_init_script(WATCH)
    # The admin links no icon; the browser's own guess would log a 404 that is not ours to test.
    page.route("**/favicon.ico", lambda route: route.fulfill(status=204))
    return found


def state(page):
    return json.loads(page.locator("#state").text_content())


def wait_for(page, expression):
    page.wait_for_function(
        f"() => {{ const s = JSON.parse(document.querySelector('#state').textContent || 'null');"
        f" return s && ({expression}); }}"
    )


def centre(locator):
    box = locator.bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def drag(page, start, end):
    page.mouse.move(*start)
    page.mouse.down()
    page.mouse.move(*end, steps=12)
    page.mouse.up()


def middle_of(path):
    """A point on an SVG line, in page coordinates."""
    return path.evaluate(
        "p => { const m = p.getPointAtLength(p.getTotalLength() / 2)"
        ".matrixTransform(p.getScreenCTM()); return [m.x, m.y]; }"
    )


@pytest.mark.urls("tests.browser.fixtures.urls")
def test_vue_flow_draws_drags_and_connects_under_the_strict_policy(
    page, live_server, settings, errors
):
    settings.STATICFILES_DIRS = [FIXTURES]
    response = page.goto(f"{live_server.url}/csp-fixture/")
    assert response.headers["content-security-policy"] == csp.STRICT

    def node(step):
        return page.locator(f'.vue-flow__node[data-id="{step}"]')

    # draw
    expect(page.locator(".vue-flow__node")).to_have_count(3)
    expect(page.locator(".vue-flow__edge-path")).to_have_count(1)
    wait_for(page, "s.edges.length === 1")
    assert state(page)["edges"] == ["s1.b5>s2"]

    # drag a box: it lands on the 20-unit grid
    start = centre(node("s3").locator(".step-title"))
    drag(page, start, (start[0] + 103, start[1] + 57))
    wait_for(page, "s.nodes.s3[0] !== 440")
    assert state(page)["nodes"]["s3"] == [540, 400]

    # connect: from a button's dot, drop anywhere on a box
    dot = node("s1").locator('.vue-flow__handle[data-handleid="b6"]')
    drag(page, centre(dot), centre(node("s3")))
    wait_for(page, "s.edges.length === 2")
    assert state(page)["edges"] == ["s1.b5>s2", "s1.b6>s3"]
    expect(page.locator(".vue-flow__edge-path")).to_have_count(2)

    # reroute: click the line, then drag its end to another box
    line = page.locator('.vue-flow__edge[data-id="s1-b6"]')
    page.mouse.click(*middle_of(line.locator(".vue-flow__edge-path")))
    expect(line).to_have_class(re.compile(r"\bselected\b"))
    end = line.locator(".vue-flow__edgeupdater-target")
    drag(page, centre(end), centre(node("s2")))
    wait_for(page, "s.edges.includes('s1.b6>s2')")
    assert state(page)["edges"] == ["s1.b5>s2", "s1.b6>s2"]

    # connect by two taps, the way a phone does it: the dot, then the box
    node("s2").locator('.vue-flow__handle[data-handleid="b7"]').click()
    node("s3").click()
    wait_for(page, "s.edges.length === 3")
    assert "s2.b7>s3" in state(page)["edges"]

    # pan, zoom and fit view: these rewrite styles all the time
    page.mouse.move(700, 150)
    page.mouse.wheel(0, 300)
    wait_for(page, "s.zoom < 1")
    drag(page, (700, 150), (760, 190))
    page.click("#fit")
    wait_for(page, "s.zoom > 0")

    assert page.evaluate("window.violations") == []
    assert errors == []

    # Control: the listener does report a violation, so the empty list above means something.
    page.evaluate("document.querySelector('#state').setAttribute('style', 'color: red')")
    page.wait_for_function("() => window.violations.length > 0")
    assert page.evaluate("window.violations[0]").startswith("style-src")


def test_admin_pages_work_under_their_policy(page, live_server, errors):
    User.objects.create_superuser("owner@example.com", "a-long-test-password")
    response = page.goto(f"{live_server.url}/admin/login/")
    assert response.headers["content-security-policy"] == csp.ADMIN
    assert page.evaluate("window.violations") == []
    page.fill("#id_username", "owner@example.com")
    page.fill("#id_password", "a-long-test-password")
    page.click("input[type=submit]")
    expect(page).to_have_url(f"{live_server.url}/admin/")
    assert page.evaluate("window.violations") == []
    assert errors == []
