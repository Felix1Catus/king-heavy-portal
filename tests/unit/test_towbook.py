"""The Towbook client and what is taken from a call. Made-up data only, and no network."""

import contextlib
import csv
import io
import socket
import threading
import time
import urllib.error
from datetime import date, timedelta

import pytest

from apps.imports.towbook import client, customers, fake
from apps.imports.towbook.client import LOGIN_PATH, SEARCH_PATH, Reply, TowbookError

PASSWORD = "a-made-up-pass&word=1"
TODAY = date(2026, 3, 1)
FIELDS = (
    '<input name="Username"><input type="password" name="Password">'
    '<button type="submit" name="bSignIn">Sign In</button>'
    '<input type="hidden" name="RequestVerificationToken" value="stamp">'
)


def call(number, days_ago=1, contacts=(("Ann Sample", "904-555-0141", "", False),), **more):
    return fake.call(number, days_ago, list(contacts), today=TODAY, **more)


class Towbook(fake.FakeTowbook):
    """The fake, with any one answer replaced."""

    def __init__(self, *args, answers=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.answers = answers or {}
        self.sent = []

    def __call__(self, method, url, headers, body):
        self.sent.append((method, url, dict(headers), body))
        path = url.split("?")[0].removeprefix(f"https://{client.HOST}")
        if (method, path) in self.answers:
            self.requests.append((method, path))
            return self.answers[method, path]
        return super().__call__(method, url, headers, body)


def posts(towbook):
    return [sent for sent in towbook.sent if sent[0] == "POST"]


# signing in


def test_signing_in_sends_the_form_back_and_proves_it_by_reading_calls():
    towbook = Towbook([call(1)])

    session = client.sign_in("ann", PASSWORD, towbook)

    assert towbook.requests == [("GET", LOGIN_PATH), ("POST", LOGIN_PATH), ("GET", SEARCH_PATH)]
    ((_, url, headers, body),) = posts(towbook)
    assert url == f"https://app.towbook.com{LOGIN_PATH}"  # nothing secret in the address
    assert dict(part.split("=") for part in body.decode().split("&")) == {
        "Username": "ann",
        "Password": "a-made-up-pass%26word%3D1",
        "bSignIn": "",
        "RequestVerificationToken": fake.PAGE_STAMP,
    }
    assert headers["Cookie"] == "fake_anti=1"
    assert session.cookies == {"fake_anti": "1", "fake_session": "1"}


@pytest.mark.parametrize(
    ("answers", "says", "password_sent"),
    [
        ({}, "did not accept", True),  # the password "wrong"
        ({("POST", LOGIN_PATH): Reply(429)}, "too many tries", True),
        ({("POST", LOGIN_PATH): Reply(503)}, "answered 503", True),
        (
            {("POST", LOGIN_PATH): Reply(200, b"Enter your verification code")},
            "second code",
            True,
        ),
        ({("POST", LOGIN_PATH): Reply(200, b'<div class="g-recaptcha">')}, "captcha", True),
        ({("GET", LOGIN_PATH): Reply(200, b'<div class="h-captcha">')}, "captcha", False),
        ({("GET", LOGIN_PATH): Reply(500)}, "answered 500", False),
        ({("GET", LOGIN_PATH): Reply(200, b"<form><input name=q></form>")}, "has changed", False),
        (
            {
                ("GET", LOGIN_PATH): Reply(
                    200,
                    f'<form action="https://elsewhere.example/x">{FIELDS}</form>'.encode(),
                )
            },
            "has changed",
            False,
        ),
    ],
)
def test_why_a_sign_in_does_not_take(answers, says, password_sent):
    towbook = Towbook(answers=answers)
    password = "wrong" if not answers else PASSWORD

    with pytest.raises(TowbookError, match=says) as raised:
        client.sign_in("ann", password, towbook)

    assert bool(posts(towbook)) is password_sent
    assert PASSWORD not in f"{raised.value!r} {raised.value.__cause__!r}"


def test_a_form_that_would_send_the_password_elsewhere_is_not_filled_in():
    page = f'<form action="http://app.towbook.com/Security/Login.aspx">{FIELDS}</form>'
    towbook = Towbook(answers={("GET", LOGIN_PATH): Reply(200, page.encode())})
    with pytest.raises(TowbookError, match="has changed"):
        client.sign_in("ann", PASSWORD, towbook)
    assert not posts(towbook)


# read only


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", SEARCH_PATH),
        ("PUT", "/api/calls/1"),
        ("DELETE", "/api/calls/1"),
        ("GET", "/api/calls/1"),
        ("POST", "/api/reports"),
        ("GET", "/Security/Logout"),
    ],
)
def test_nothing_but_the_three_requests_can_be_sent(method, path):
    towbook = Towbook()
    with pytest.raises(TowbookError, match="does not send"):
        client.Session(towbook)._request(method, path)
    assert towbook.sent == []


@pytest.mark.parametrize(
    "reply",
    [Reply(302, location=LOGIN_PATH), Reply(401), Reply(403), Reply(200, b"<html>Sign in</html>")],
)
def test_an_ended_sign_in_is_noticed(reply):
    towbook = Towbook(answers={("GET", SEARCH_PATH): reply})
    with pytest.raises(client.SignedOut):
        client.search_page(client.Session(towbook), 1, client.NEWEST_ID, TODAY)
    assert len(towbook.sent) == 1  # the redirect was not followed


@pytest.mark.parametrize(
    ("reply", "says"),
    [
        (Reply(429), "slow down"),
        (Reply(500, b"a stack trace"), "answered 500"),
        (Reply(200, b'{"error": "no"}'), "changed shape"),
    ],
)
def test_other_trouble_is_said_in_words(reply, says):
    towbook = Towbook(answers={("GET", SEARCH_PATH): reply})
    with pytest.raises(TowbookError, match=says):
        client.search_page(client.Session(towbook), 1, client.NEWEST_ID, TODAY)


def test_the_search_is_asked_as_the_extension_asks_it():
    towbook = Towbook([call(1)])
    session = client.Session(towbook, {"fake_session": "1"})

    client.search_page(session, 3, 500, date(2026, 3, 2))

    ((method, url, headers, body),) = towbook.sent
    assert method == "GET"
    assert body is None
    assert url.startswith(
        "https://app.towbook.com/api/calls/Search?page=3&startAtId=500&endDate=03%2F02%2F2026&_="
    )
    assert headers["X-Requested-With"] == "XMLHttpRequest"


def test_cookies_are_kept_and_dropped_as_towbook_says():
    session = client.Session(Towbook())
    session._keep_cookies(["a=1; path=/", "b=2; Max-Age=3600", "c=3", "odd"])
    session._keep_cookies(["a=; path=/", "b=2; Max-Age=0", "c=4; expires=Thu, 01-Jan-1970 00:00"])
    assert session.cookies == {}


@pytest.mark.parametrize(
    "failure", [urllib.error.URLError("no route to host"), TimeoutError(), ConnectionResetError()]
)
def test_a_network_failure_says_nothing_about_the_request(monkeypatch, failure):
    def broken(*handlers):
        class Opener:
            def open(self, request, timeout):
                raise failure

        return Opener()

    monkeypatch.setattr(client.urllib.request, "build_opener", broken)
    with pytest.raises(TowbookError, match="could not reach") as raised:
        client.https_transport("POST", f"https://app.towbook.com{LOGIN_PATH}", {}, b"x=1")
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__


def test_the_real_transport_does_not_follow_a_redirect():
    handler = client._NoRedirect()
    assert handler.redirect_request(None, None, 302, "Found", {}, "https://elsewhere") is None


# paging


def read_all(towbook, date_from, date_to=TODAY):
    session = client.Session(towbook, {"fake_session": "1"})
    return client.fetch_calls(session, date_from, date_to, pause=lambda seconds: None)


def test_every_page_is_read():
    towbook = Towbook([call(number, days_ago=number) for number in range(1, 10)], page_size=2)

    calls, read_back_to = read_all(towbook, TODAY - timedelta(days=30))

    assert sorted(c["callNumber"] for c in calls) == list(range(1, 10))
    assert read_back_to is None
    # five pages of two, one empty answer, and the extension's second try from page 1
    assert len(towbook.requests) == 7


def test_reading_stops_a_fortnight_before_the_first_date():
    newer = [call(number + 100, days_ago=number) for number in range(1, 5)]
    older = [call(number, days_ago=40 + number) for number in range(1, 9)]
    towbook = Towbook(newer + older, page_size=4)

    calls, _ = read_all(towbook, TODAY - timedelta(days=10))

    assert len(towbook.requests) == 2  # the second page is already too old to go on
    assert len(calls) == 8


def test_the_page_limit_says_how_far_it_got(monkeypatch):
    monkeypatch.setattr(client, "MAX_PAGES", 2)
    towbook = Towbook([call(number, days_ago=30 - number) for number in range(1, 20)], page_size=2)

    calls, read_back_to = read_all(towbook, TODAY - timedelta(days=60))

    assert len(calls) == 4
    assert read_back_to == TODAY - timedelta(days=14)


def test_a_towbook_that_wants_page_one_is_still_read_to_the_end():
    class PageOneOnly(Towbook):
        def __call__(self, method, url, headers, body):
            if "page=1&" not in url:
                self.requests.append((method, SEARCH_PATH))
                return Reply(200, b"[]")
            return super().__call__(method, url, headers, body)

    towbook = PageOneOnly([call(number) for number in range(1, 7)], page_size=2)

    calls, _ = read_all(towbook, TODAY - timedelta(days=30))

    assert len(calls) == 6


# what is taken from a call


def taken(calls, *, rentals_only=True):
    return customers.customers(calls, TODAY - timedelta(days=90), TODAY, rentals_only=rentals_only)


@pytest.mark.parametrize(
    ("more", "motor", "heavy"),
    [
        ({"account": "Agero (Swoop)", "vehicle": ("Honda", "Civic")}, True, False),
        ({"account": "Out of Network - Somebody"}, True, True),
        ({"account": "Cash Call", "po": "11617666739", "vehicle": ("Kia", "Rio")}, True, False),
        ({"account": "Cash Call", "po": "FL2438547", "vehicle": ("Kia", "Rio")}, True, False),
        ({"account": "Cash Call", "po": "#616", "vehicle": ("Kia", "Rio")}, False, True),
        ({"account": "Cash Call", "po": "#616-R", "vehicle": ("Kia", "Rio")}, False, True),
        ({"account": "Cash Call", "po": "#6160", "vehicle": ("Kia", "Rio")}, False, False),
        ({"account": "Heavy-Equipment", "vehicle": ("Kia", "Rio")}, False, True),
        ({"account": "Cash Call", "vehicle": ("John Deere", "317G")}, False, True),
        ({"account": "Cash Call", "vehicle": ("Kubota", "Mini-Excavator")}, False, True),
        # a normal job that happens to carry a small machine
        (
            {"account": "Cash Call", "po": "COD-Cash", "vehicle": ("John Deere", "35P")},
            False,
            False,
        ),
        ({"account": "Cash Call", "po": "CC", "vehicle": ("John Deere", "35P")}, False, False),
        (
            {"account": "Cash Call", "notes": "collect cash", "vehicle": ("John Deere", "35P")},
            False,
            False,
        ),
        (
            {"account": "Cash Call", "notes": "Cash App him", "vehicle": ("John Deere", "35P")},
            False,
            True,
        ),
    ],
)
def test_calls_are_told_apart_as_the_extension_does(more, motor, heavy):
    one = call(1, **more)
    assert customers.is_motor_club(one) is motor
    assert customers.is_heavy_equipment(one) is heavy


def test_a_cash_payment_makes_it_a_normal_call_and_a_void_one_does_not():
    one = call(1, account="Cash Call", vehicle=("John Deere", "35P"))
    one["payments"] = [{"type": 0, "amount": 100, "isVoid": True}]
    assert customers.is_heavy_equipment(one)
    one["payments"] = [{"type": 0, "amount": 100, "isVoid": False}]
    assert not customers.is_heavy_equipment(one)


def test_the_po_may_be_an_attribute():
    one = call(1, account="Cash Call", vehicle=("Kia", "Rio"))
    one["attributes"] = [{"attributeId": 4, "value": "#700"}]
    assert customers.is_heavy_equipment(one)


def test_motor_club_cancelled_old_and_unreachable_calls_are_counted_and_left_out():
    calls = [
        call(1),
        call(2, account="Allstate"),
        call(3, status=255),
        call(4, days_ago=200),
        call(5, contacts=[("No Number", "", "", False)]),
        call(6, contacts=[]),
        call(7, account="Cash Call", po="Cash", vehicle=("Ford", "F-150")),
    ]

    rows, counts = taken(calls)

    assert [row["Name"] for row in rows] == ["Ann Sample"]
    assert counts == {
        "read": 7,
        "outside_dates": 1,
        "cancelled": 1,
        "motor_club": 1,
        "not_rental": 1,
        "no_contact": 2,
        "used": 1,
        "customers": 1,
        "with_phone": 1,
        "with_email": 0,
    }


def test_without_the_rentals_tick_everyone_comes_tagged_and_who_rents_first():
    tow = {"account": "Cash Call", "po": "Cash", "vehicle": ("Ford", "F-150")}
    calls = [
        call(1, days_ago=9, contacts=[("Ann Sample", "9045550141", "", True)]),
        call(2, days_ago=1, contacts=[("Tow Person", "9045550151", "", False)], **tow),
        call(3, days_ago=1, contacts=[("Club Person", "9045550152", "", False)], account="Agero"),
        call(4, days_ago=1, contacts=[("Called Off", "9045550153", "", False)], status=255),
    ]

    rows, counts = taken(calls, rentals_only=False)

    assert [(row["Name"], row["Rental"], row["Jobs"], row["Tags"]) for row in rows] == [
        ("Ann Sample", "Yes", 1, "Towbook rental, Towbook problem customer"),
        ("Tow Person", "No", 1, "Towbook tow customer"),
        ("Club Person", "No", 1, "Towbook motor club"),
        ("Called Off", "No", 0, "Towbook cancelled only"),
    ]
    assert counts["cancelled"] == counts["motor_club"] == counts["not_rental"] == 0
    assert counts["used"] == 4


def test_someone_who_rents_stays_a_rental_customer_whatever_else_they_called_for():
    ann = [("Ann Sample", "9045550141", "", False)]
    later = [
        call(
            2, days_ago=2, contacts=ann, account="Cash Call", po="Cash", vehicle=("Ford", "F-150")
        ),
        call(3, days_ago=1, contacts=ann, account="Agero"),
        call(4, days_ago=0, contacts=ann, status=255),
    ]
    rented = call(1, days_ago=30, contacts=ann, po="#616")

    rows, _ = taken([*later, rented], rentals_only=False)

    (row,) = rows
    assert row["Tags"] == "Towbook rental"
    assert row["Jobs"] == 3  # the cancelled call was no job
    assert row["Last job"] == (TODAY - timedelta(days=30)).isoformat()  # the rental's
    assert row["Account"] == "Heavy Equipment"


def test_one_row_a_customer_with_the_latest_details():
    calls = [
        call(2, days_ago=1, contacts=[("Ann B. Sample", "(904) 555-0141", "", False)]),
        call(
            1,
            days_ago=30,
            contacts=[("Ann Sample", "+1 904 555 0141", "", True)],
            vehicle=("John Deere", "35P"),
        ),
        call(3, days_ago=10, contacts=[("", "904.555.0141", "", False)]),
    ]

    rows, counts = taken(calls)

    (row,) = rows
    assert row["Name"] == "Ann B. Sample"
    assert row["Phone"] == "(904) 555-0141"
    assert row["Jobs"] == 3
    assert row["Last job"] == "2026-02-28"
    assert row["Equipment"] == "2024 John Deere 317G"
    assert row["Tags"] == f"Towbook rental, {customers.PROBLEM_TAG}"  # once flagged, it stays
    assert counts["used"] == 3


def test_a_contact_listed_twice_on_a_call_is_one_job():
    ann = ("Ann Sample", "904-555-0141", "", False)
    (row,) = taken([call(1, contacts=[ann, ann])])[0]
    assert row["Jobs"] == 1


def test_nothing_private_or_unasked_for_comes_out():
    one = call(1, notes="card 4111 1111 1111 1111 exp 12/29")
    one["contacts"][0] |= {
        "driversLicense": "S123-456-78-900-0",
        "notes": "secret contact note",
        "address": "1 Made Up Road",
        "city": "Jacksonville",
        "state": "FL",
        "zip": "32205",
    }
    one["attributes"] = [{"attributeId": 47, "value": "CCN: 4111111111111111 CCV: 999"}]
    one["payments"] = [{"type": 0, "amount": 5, "referenceNumber": "a payment reference"}]

    rows, _ = taken([one])
    out = customers.to_csv(rows).decode()

    for private in ("4111", "S123", "secret contact note", "CCN", "999", "payment reference"):
        assert private not in out
    assert rows[0]["Note"] == "Address: 1 Made Up Road, Jacksonville, FL 32205"


@pytest.mark.parametrize(
    "typed",
    ["4111 1111 1111 1111", "4111-1111-1111-1111", "4111111111111111", "3782 822463 10005"],
)
def test_a_card_number_typed_into_a_contact_field_is_dropped(typed):
    (row,) = taken([call(1, contacts=[(f"Ann {typed}", "904-555-0141", "", False)])])[0]
    assert row["Name"] == ""
    assert row["Phone"] == "904-555-0141"


@pytest.mark.parametrize(
    "typed",
    [
        "904-555-0141 / 904-555-0142",
        "+1 (904) 555-0141",
        "904 555 0141 904 555 0142",
        "904-555-0141, 904-555-0142",
        "904\u2013555\u20130141",
        "+49 301 234 5678 901",
    ],
)
def test_phone_numbers_are_not_taken_for_cards(typed):
    assert not customers.has_card_number(typed)


def test_text_a_spreadsheet_would_run_is_disarmed_but_a_plus_phone_stays():
    contact = ('=HYPERLINK("x")', "+19045550141", "=cmd@example.com", False)
    (row,) = taken([call(1, contacts=[contact], account="@Heavy Equipment")])[0]
    assert row["Name"] == 'HYPERLINK("x")'
    assert row["Phone"] == "+19045550141"
    assert row["Email"] == "cmd@example.com"
    assert row["Account"] == "Heavy Equipment"


def test_odd_shapes_from_towbook_do_no_harm():
    odd = {
        "id": 1,
        "status": None,
        "account": "a string",
        "assets": None,
        "contacts": [None, "x", {"name": 5, "phone": 9045550141}],
        "attributes": {},
        "payments": [{"amount": "x", "type": 0}],
        "createDate": "2026-02-28T00:00:00",
    }
    rows, counts = taken([odd, {"id": 2}], rentals_only=False)
    assert rows == []
    assert counts["no_contact"] == 1
    assert counts["outside_dates"] == 1


def test_the_csv_has_the_columns_in_order():
    rows, _ = taken([call(1)])
    header, first = list(csv.reader(io.StringIO(customers.to_csv(rows).decode())))
    assert tuple(header) == customers.COLUMNS
    assert first[0] == "Ann Sample"


# found by review


def sign_in_page(inner):
    return Reply(200, f'<form action="{LOGIN_PATH}">{inner}</form>'.encode())


@pytest.mark.parametrize(
    "without",
    ['name="Username"', 'name="Password"', 'name="bSignIn"', 'name="RequestVerificationToken"'],
)
def test_the_password_is_sent_only_to_the_form_that_was_seen(without):
    page = sign_in_page(FIELDS.replace(without, 'name="other"'))
    towbook = Towbook(answers={("GET", LOGIN_PATH): page})
    with pytest.raises(TowbookError, match="has changed"):
        client.sign_in("ann", PASSWORD, towbook)
    assert not posts(towbook)


def test_no_other_button_or_box_of_the_page_is_used():
    extra = '<input name="CompanyCode"><button name="bForgotPassword">Reset my password</button>'
    page = sign_in_page(extra + FIELDS.replace('value="stamp"', f'value="{fake.PAGE_STAMP}"'))
    towbook = Towbook([call(1)], answers={("GET", LOGIN_PATH): page})

    client.sign_in("ann", PASSWORD, towbook)

    ((_, _, _, body),) = posts(towbook)
    sent = sorted(part.split("=")[0] for part in body.decode().split("&"))
    assert sent == ["Password", "RequestVerificationToken", "Username", "bSignIn"]


def test_a_locked_account_is_said_to_be_locked():
    answers = {("POST", LOGIN_PATH): Reply(200, b"Your account has been locked.")}
    towbook = Towbook(answers=answers)
    with pytest.raises(TowbookError, match="locked or was tried too often"):
        client.sign_in("ann", PASSWORD, towbook)


@pytest.mark.parametrize(
    ("extra", "says"),
    [
        ("", "did not accept that username and password"),
        ("<p>Too many failed tries lock it.</p>", "locked or was tried too often"),
        ("<p>Enter your verification code.</p>", "second code"),
    ],
)
def test_words_the_sign_in_page_always_carries_count_only_when_said_again(extra, says):
    standing = '<a href="/two-factor">Two-factor help</a><p>Too many failed tries lock it.</p>'
    blank = fake.SIGN_IN_PAGE + standing
    answers = {
        ("GET", LOGIN_PATH): Reply(200, blank.encode()),
        ("POST", LOGIN_PATH): Reply(200, (blank + extra).encode()),
    }
    with pytest.raises(TowbookError, match=says):
        client.sign_in("ann", PASSWORD, Towbook(answers=answers))


def test_signing_in_gives_up_rather_than_hold_the_page(monkeypatch):
    monkeypatch.setattr(client, "SIGN_IN_BUDGET", -1)
    towbook = Towbook()
    with pytest.raises(TowbookError, match="could not reach"):
        client.sign_in("ann", PASSWORD, towbook)
    assert not towbook.sent


def test_an_id_written_as_text_is_read_and_a_call_without_one_is_not_left_out():
    listed = Reply(200, b'[{"id": "41"}, {"id": 40}]')
    session = client.Session(Towbook(answers={("GET", SEARCH_PATH): listed}))
    assert [c["id"] for c in client.search_page(session, 1, 99, TODAY)] == [41, 40]

    for body in (b'[{"id": 41}, {"callNumber": 2}]', b'[{"id": "x1"}]', b'["a call"]'):
        session = client.Session(Towbook(answers={("GET", SEARCH_PATH): Reply(200, body)}))
        with pytest.raises(TowbookError, match="changed shape"):
            client.search_page(session, 1, 99, TODAY)


class Server:
    """One canned answer from a socket on this machine, to try the real transport on."""

    def __init__(self, answer, *, then=()):
        self.answer, self.then = answer, then
        self.socket = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.socket.getsockname()[1]}/"
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        connection, _ = self.socket.accept()
        with connection, contextlib.suppress(OSError):
            connection.recv(65536)
            connection.sendall(self.answer)
            for delay, more in self.then:
                time.sleep(delay)
                connection.sendall(more)
        self.socket.close()


@pytest.mark.parametrize("status", [b"200 OK", b"302 Found", b"500 Oh"])
@pytest.mark.parametrize(
    "cut_short",
    [b"Content-Length: 100\r\n\r\nabc", b"Transfer-Encoding: chunked\r\n\r\nff\r\nabc"],
)
def test_an_answer_cut_short_is_said_in_words_whatever_its_status(status, cut_short):
    server = Server(b"HTTP/1.1 " + status + b"\r\nConnection: close\r\n" + cut_short)
    with pytest.raises(TowbookError, match="could not reach"):
        client.https_transport("GET", server.url, {}, None)


def test_a_trickling_answer_is_not_waited_for_without_end(monkeypatch):
    monkeypatch.setattr(client, "TIMEOUT", 0.5)
    head = b"HTTP/1.1 200 OK\r\nContent-Length: 40\r\n\r\n"
    server = Server(head, then=[(0.2, b"x")] * 40)
    started = time.monotonic()
    with pytest.raises(TowbookError, match="could not reach"):
        client.https_transport("GET", server.url, {}, None)
    assert time.monotonic() - started < 3


def test_headers_that_dribble_in_are_not_waited_for_without_end(monkeypatch):
    monkeypatch.setattr(client, "TIMEOUT", 0.5)
    server = Server(b"HTTP/1.1 200 OK\r\nX-Slow: ", then=[(0.2, b"x")] * 40)
    started = time.monotonic()
    with pytest.raises(TowbookError, match="could not reach"):
        client.https_transport("GET", server.url, {}, None)
    assert time.monotonic() - started < 3


@pytest.mark.parametrize(
    "typed",
    [
        "Unit 1234 4111 1111 1111 1111",
        "4111.1111.1111.1111",
        "4111 - 1111 - 1111 - 1111",
        "x" * 184 + " 4111 1111 1111 1111",
        "gate 0000 3782.822463.10005",
    ],
)
def test_a_card_number_behind_other_digits_or_past_the_cut_is_dropped(typed):
    (row,) = taken([call(1, contacts=[(typed, "904-555-0141", "", False)])])[0]
    assert row["Name"] == ""


def test_half_an_emoji_does_not_stop_the_file():
    rows, _ = taken([call(1, contacts=[("Ann \ud83d", "904-555-0141", "", False)])])
    assert rows[0]["Name"].strip() == "Ann"
    assert b"Ann" in customers.to_csv(rows)


@pytest.mark.parametrize(
    "typed", ['+HYPERLINK("http://x.example","open")', "-2+3+cmd|' /C calc'!A0", "+1+2", "-904"]
)
def test_a_formula_in_the_phone_field_is_disarmed(typed):
    (row,) = taken([call(1, contacts=[("Ann", typed, "ann@example.com", False)])])[0]
    assert row["Phone"][:1] not in ("=", "+", "-", "@")


def test_two_numbers_in_one_field_do_not_merge_two_people():
    both = ("Ann Sample", "904-555-0141 / 904-555-0142", "", False)
    bo = ("Bo Example", "904-555-0142", "", True)
    for older, newer in ((both, bo), (bo, both)):
        rows, _ = taken([call(1, 9, [older]), call(2, 1, [newer])])
        assert sorted((row["Name"], row["Phone"], row["Tags"]) for row in rows) == [
            ("Ann Sample", "904-555-0141", "Towbook rental"),
            ("Bo Example", "904-555-0142", f"Towbook rental, {customers.PROBLEM_TAG}"),
        ]


def test_an_extension_or_a_missing_email_does_not_split_a_person():
    old = ("Ann", "904-555-0141 ext 12", "ann@example.com", False)
    new = ("Ann Sample", "(904) 555-0141", "", False)
    (row,) = taken([call(1, 9, [old]), call(2, 1, [new])])[0]
    assert (row["Name"], row["Email"], row["Jobs"]) == ("Ann Sample", "ann@example.com", 2)


def shown(rows):
    return [(row["Name"], row["Phone"], row["Email"], row["Tags"], row["Jobs"]) for row in rows]


def test_two_people_on_one_number_stay_two_rows_and_keep_what_is_theirs():
    mike = ("Mike Sample", "904-555-0100", "mike@example.com", True)
    sara = ("Sara Sample", "904-555-0100", "", False)

    rows, _ = taken([call(1, 9, [mike]), call(2, 1, [sara])])

    assert shown(rows) == [  # the latest job first
        ("Sara Sample", "904-555-0100", "", "Towbook rental", 1),
        (
            "Mike Sample",
            "904-555-0100",
            "mike@example.com",
            f"Towbook rental, {customers.PROBLEM_TAG}",
            1,
        ),
    ]
    # both on one call, each with their own extension on the office number
    both = [
        ("Ann Sample", "904-555-0100 ext 12", "ann@example.com", False),
        ("Bo Example", "904-555-0100 ext 34", "bo@example.com", False),
    ]
    assert len(taken([call(1, contacts=both)])[0]) == 2


def test_the_same_name_with_another_email_is_another_row():
    calls = [
        call(number, contacts=[("Ann Sample", "904-555-0141", email, False)])
        for number, email in enumerate(("a@example.com", "b@example.com"), start=1)
    ]
    assert len(taken(calls)[0]) == 2


def test_a_shorter_form_of_a_name_is_the_same_person_and_the_fuller_one_stays():
    number = "904-555-0141"
    calls = [
        call(1, 9, [("Mike Sample", number, "", False)]),
        call(2, 5, [("Mike", number, "", False)]),
        call(3, 1, [("Mike Jones", number, "", False)]),
    ]
    rows, _ = taken(calls)
    assert [(row["Name"], row["Jobs"]) for row in rows] == [("Mike Jones", 1), ("Mike Sample", 2)]


@pytest.mark.parametrize(
    "placeholder",
    ["000-000-0000", "999-999-9999", "123-456-7890", "904-155-0100", "1234567", "0000000"],
)
def test_a_made_up_number_does_not_tie_people_together(placeholder):
    contacts = [
        (name, placeholder, f"{name.lower()}@example.com", False) for name in ("Ann", "Bo", "Cy")
    ]
    rows, counts = taken(
        [call(number, contacts=[contact]) for number, contact in enumerate(contacts, start=1)]
    )
    assert [(row["Phone"], row["Jobs"]) for row in rows] == [("", 1)] * 3
    # with no address either there is nothing to reach the person by
    assert taken([call(1, contacts=[("Ann", placeholder, "n/a", False)])])[1]["no_contact"] == 1


@pytest.mark.parametrize("newest_has_the_phone", [True, False])
def test_a_line_with_only_the_email_is_the_same_person(newest_has_the_phone):
    bare = ("Ann Sample", "", "ann@example.com", False)
    full = ("Ann Sample", "904-555-0141", "Ann@Example.com", False)
    older, newer = (bare, full) if newest_has_the_phone else (full, bare)

    (row,) = taken([call(1, 9, [older]), call(2, 1, [newer])])[0]

    assert (row["Phone"], row["Jobs"]) == ("904-555-0141", 2)


@pytest.mark.parametrize(
    ("typed", "written"),
    [
        ("904-555-0141 / 904-555-0142", "904-555-0141"),
        ("904 555 0141 904 555 0142", "904 555 0141"),
        ("904\u2013555\u20130141 / 904\u2013555\u20130142", "904-555-0141"),
        ("355-0141 / 904-555-0142", "904-555-0142"),  # the one the portal can use
        ("355-0141", "355-0141"),
        ("904/555/0141", "904-555-0141"),
        ("Gate #4512, unit 230: 904-555-0141", "904-555-0141"),
        ("12/25/2026 904-555-0141", "904-555-0141"),
        ("job 4567890 904-555-0141", "904-555-0141"),
        ("000-000-0000 904-555-0142", "904-555-0142"),
        ("Cell: (904) 555-0141", "(904) 555-0141"),
        ("904/555-0141", "904-555-0141"),
        ("+1 (904) 555-0141", "+1 (904) 555-0141"),
        ("+48 501 234 567", "+48 501 234 567"),
        ("+49 3012345678", "+49 3012345678"),
        ("904-555-0141 ext. 12", "904-555-0141 ext 12"),
        ("904.555.0141 x12, or 904-555-0142", "904.555.0141 ext 12"),
        ("N/A", ""),
        ("gate 12", ""),
    ],
)
def test_only_the_first_number_of_a_field_goes_into_the_file(typed, written):
    (row,) = taken([call(1, contacts=[("Ann", typed, "ann@example.com", False)])])[0]
    assert row["Phone"] == written


@pytest.mark.parametrize(
    "typed",
    [
        "6202 1234 5678 9012 343",
        "4111\u20131111\u20131111\u20131111",
        "4111,1111,1111,1111",
        "4111\u200b1111\u200b1111\u200b1111",
        "\uff14111111111111111",
        "41111111111111111229",
        "3782822463100051229",
        "4111 1111 11111111",
        "41111111 11111111",
        "4111 1111 1111 1111123",
        "\u0664\u0661\u0661\u0661" + " \u0661\u0661\u0661\u0661" * 3,
    ],
)
def test_a_card_number_typed_in_an_unusual_way_is_dropped_too(typed):
    (row,) = taken([call(1, contacts=[(typed, "904-555-0141", "", False)])])[0]
    assert row["Name"] == ""


@pytest.mark.parametrize(
    "other", ["Mike's wife", "Sara (Mike\u2019s wife)", "Jose - Mike's foreman", "Jose for Mike"]
)
def test_someone_named_after_a_customer_is_not_that_customer(other):
    mike = ("Mike", "904-555-0141", "mike@example.com", False)
    rows, _ = taken([call(1, 9, [mike]), call(2, 1, [(other, "904-555-0141", "", False)])])
    assert [(row["Name"], row["Email"]) for row in rows] == [
        (other, ""),
        ("Mike", "mike@example.com"),
    ]


def test_lesser_details_on_a_later_job_do_not_replace_fuller_ones():
    full = call(1, 9, [("Ann Sample", "904-555-0141", "", False)])
    full["contacts"][0] |= {"address": "12 Example Road", "city": "Jacksonville", "state": "FL"}
    poor = call(2, 1, [("Ann", "9904-555-0141", "", False)])
    poor["contacts"][0] |= {"state": "FL", "zip": "32205"}

    (row,) = taken([full, poor])[0]

    assert (row["Name"], row["Phone"]) == ("Ann Sample", "904-555-0141")
    assert row["Note"] == "Address: 12 Example Road, Jacksonville, FL"
    # a new street does replace the old one
    moved = call(3, 0, [("Ann", "904-555-0141", "", False)])
    moved["contacts"][0] |= {"address": "34 Made Up Way"}
    assert taken([full, moved])[0][0]["Note"] == "Address: 34 Made Up Way"


def test_of_two_jobs_on_one_day_the_later_one_wins():
    morning = call(1, contacts=[("SAMPLE ANN", "904-555-0141", "", False)])
    afternoon = call(2, contacts=[("Ann Sample", "904-555-0141", "", False)])
    morning["completionTime"] = "2026-02-28T08:00:00"
    afternoon["completionTime"] = "2026-02-28T15:00:00"
    for order in ([morning, afternoon], [afternoon, morning]):
        assert taken(order)[0][0]["Name"] == "Ann Sample"


def test_a_call_is_cut_down_without_changing_what_comes_of_it():
    heavy = call(1, po="", notes="Collect $5 Cash", account="ACME", vehicle=("John Deere", "317G"))
    paid = call(2, po="12", account="ACME", vehicle=("John Deere", "35P"))
    paid["payments"] = [{"type": 0, "amount": 9, "referenceNumber": "who"}, {"type": 3}]
    by_attribute = call(3, account="ACME")
    by_attribute["attributes"] = [{"attributeId": 4, "value": "#616"}, {"attributeId": 9}]
    calls = [heavy, paid, by_attribute, *fake.made_up_calls(TODAY)]
    calls[0]["contacts"][0] |= {"driversLicense": "S123", "notes": "secret contact note"}
    calls[0]["invoiceItems"] = [{"name": "secret line"}]

    for rentals_only in (True, False):
        whole = taken(calls, rentals_only=rentals_only)
        assert taken([customers.slim(c) for c in calls], rentals_only=rentals_only) == whole
    held = str([customers.slim(c) for c in calls])
    for private in ("S123", "secret", "Collect", "who", "invoiceItems"):
        assert private not in held


def test_the_reader_holds_only_the_cut_down_calls():
    towbook = Towbook([call(1, notes="secret")])
    session = client.sign_in("ann", PASSWORD, towbook)
    calls, _ = client.fetch_calls(
        session, TODAY - timedelta(days=30), TODAY, keep=customers.slim, pause=lambda _: None
    )
    assert calls[0]["notes"] == ""
