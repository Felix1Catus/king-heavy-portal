"""The Towbook client and what is taken from a call. Made-up data only, and no network."""

import csv
import io
import urllib.error
from datetime import date, timedelta

import pytest

from apps.imports.towbook import client, customers, fake
from apps.imports.towbook.client import LOGIN_PATH, SEARCH_PATH, Reply, TowbookError

PASSWORD = "a-made-up-pass&word=1"
TODAY = date(2026, 3, 1)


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
                    b'<form action="https://elsewhere.example/x"><input name=Username>'
                    b"<input type=password name=Password></form>",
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
    page = (
        '<form action="http://app.towbook.com/Security/Login.aspx"><input name="Username">'
        '<input type="password" name="Password"></form>'
    )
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


def test_without_the_rentals_tick_other_jobs_come_too_marked_no_and_motor_clubs_never():
    calls = [
        call(1, contacts=[("Tow Person", "9045550151", "", False)], account="Cash Call",
             po="Cash", vehicle=("Ford", "F-150")),
        call(2, contacts=[("Club Person", "9045550152", "", False)], account="Agero"),
    ]  # fmt: skip

    rows, _ = taken(calls, rentals_only=False)

    assert [(row["Name"], row["Rental"]) for row in rows] == [("Tow Person", "No")]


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
    assert row["Tags"] == customers.PROBLEM_TAG  # once flagged, it stays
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
    assert rows[0]["Address"] == "1 Made Up Road, Jacksonville, FL 32205"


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
    ["904-555-0141 / 904-555-0142", "+1 (904) 555-0141", "904 555 0141 904 555 0142"],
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
