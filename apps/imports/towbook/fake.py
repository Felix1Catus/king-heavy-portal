"""A stand-in for app.towbook.com, for PROVIDER_TOWBOOK=fake and the tests. Made-up people only.

It answers the three requests the client may send, in the shapes seen on 2026-12-25. Any username
signs in; the password "wrong" is refused. Nothing leaves the machine.
"""

import json
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

from django.utils import timezone

from .client import LOGIN_PATH, SEARCH_PATH, Reply

PAGE_STAMP = "made-up-page-stamp"
PAGE_SIZE = 4

SIGN_IN_PAGE = f"""<!doctype html><html><body>
<form method="post" action="{LOGIN_PATH}">
  <input type="text" name="Username"><input type="password" name="Password">
  <button type="submit" name="bSignIn">Sign In</button>
  <input type="hidden" name="RequestVerificationToken" value="{PAGE_STAMP}">
</form></body></html>"""


def call(
    number,
    days_ago,
    contacts,
    *,
    account="Heavy Equipment",
    po="",
    vehicle=("John Deere", "317G"),
    status=5,
    notes="",
    today=None,
):
    """One call as /api/calls/Search lists it, with only the keys anything here reads."""
    day = (today or timezone.localdate()) - timedelta(days=days_ago)
    stamp = f"{day.isoformat()}T10:00:00"
    return {
        "id": 900000 + number,
        "callNumber": number,
        "status": {"id": status},
        "account": {"id": 1, "company": account},
        "reason": {"id": 1, "name": "Rental"},
        "purchaseOrderNumber": po,
        "notes": notes,
        "assets": [{"make": vehicle[0], "model": vehicle[1], "year": 2024}],
        "contacts": [
            {"name": name, "phone": phone, "email": email, "isProblemCustomer": problem}
            for name, phone, email, problem in contacts
        ],
        "payments": [],
        "attributes": [],
        "createDate": stamp,
        "completionTime": stamp,
    }


def made_up_calls(today=None):
    """Newest first. Phones are from 555-0100 to 0199, the range set aside for fiction."""
    ann = ("Ann Sample", "(904) 555-0141", "", False)
    bo = ("Bo Example", "904-555-0142", "bo@example.com", False)
    cy = ("Cy Testcase", "9045550143", "", True)
    days = {"today": today}
    with_address = call(8009, 5, [bo], po="#617", vehicle=("John Deere", "325G"), **days)
    with_address["contacts"][0] |= {
        "address": "12 Example Road",
        "city": "Jacksonville",
        "state": "FL",
        "zip": "32205",
    }
    return [
        call(8010, 2, [ann], po="#616", **days),
        with_address,
        call(
            8008,
            9,
            [("Motor Club Member", "904-555-0150", "", False)],
            account="Agero",
            po="11617666739",
            vehicle=("Honda", "Civic"),
            **days,
        ),
        call(
            8007,
            12,
            [("Tow Customer", "904-555-0151", "", False)],
            account="Cash Call",
            po="Cash",
            vehicle=("Ford", "F-150"),
            **days,
        ),
        call(8006, 20, [cy], vehicle=("John Deere", "35P Mini Excavator"), **days),
        call(8005, 33, [("", "904-555-0144", "", False)], po="#618-R", **days),
        call(
            8004,
            41,
            [("Dee Cancelled", "904-555-0145", "", False)],
            po="#619",
            status=255,
            **days,
        ),
        call(8003, 60, [ann], po="#620", vehicle=("John Deere", "35P"), **days),
        call(8002, 75, [], po="#621", **days),
    ]


class FakeTowbook:
    def __init__(self, calls=None, *, page_size=PAGE_SIZE):
        self.calls = calls
        self.page_size = page_size
        self.requests = []  # (method, path) of each request, for the tests

    def __call__(self, method, url, headers, body):
        parts = urlsplit(url)
        self.requests.append((method, parts.path))
        if (method, parts.path) == ("GET", LOGIN_PATH):
            return Reply(200, SIGN_IN_PAGE.encode(), ["fake_anti=1; path=/; HttpOnly"])
        if (method, parts.path) == ("POST", LOGIN_PATH):
            sent = parse_qs((body or b"").decode())
            refused = (
                sent.get("RequestVerificationToken") != [PAGE_STAMP]
                or "Username" not in sent
                or sent.get("Password") in (None, ["wrong"])
            )
            if refused:
                return Reply(200, SIGN_IN_PAGE.encode())
            return Reply(302, b"", ["fake_session=1; path=/; HttpOnly"], "/")
        if (method, parts.path) == ("GET", SEARCH_PATH):
            if "fake_session=1" not in headers.get("Cookie", ""):
                return Reply(302, b"", location=LOGIN_PATH)
            return Reply(200, json.dumps(self._page(parse_qs(parts.query))).encode())
        return Reply(404)

    def _page(self, query):
        calls = self.calls if self.calls is not None else made_up_calls()
        newest_first = sorted(calls, key=lambda item: item["id"], reverse=True)
        below = [item for item in newest_first if item["id"] < int(query["startAtId"][0])]
        # The cursor alone moves through the list here: every page starts at it.
        return below[: self.page_size]


ANY_LOGIN = ("practice", "practice")  # what practice mode signs in with

transport = FakeTowbook()
