"""A made-up catalog and a driver for the chat engine tests."""

from datetime import datetime
from zoneinfo import ZoneInfo

from chatengine import engine, graph
from chatengine.types import (
    Agree,
    Answer,
    Back,
    Box,
    Catalog,
    Confirm,
    Consent,
    Handover,
    Press,
    Restart,
    Say,
    Skip,
)

TZ = ZoneInfo("America/New_York")
NOW = datetime(2027, 1, 4, 10, 0, tzinfo=TZ)
LOADER = frozenset({"hammer", "grapple", "forks", "bucket"})
CAT = Catalog(
    machines={"317g": "317G", "325g": "325G", "35p": "35P"},
    attachments={
        "hammer": "Hydraulic hammer",
        "grapple": "Rock grapple",
        "forks": "Pallet forks",
        "bucket": "Digging bucket",
    },
    fits={"317g": LOADER, "325g": LOADER, "35p": frozenset({"hammer", "bucket"})},
    zips=frozenset({"32256"}),
    consent=Consent(
        (Box("sms_quote", 1, "Text me about my quote."), Box("email_marketing", 2, "Offers."))
    ),
    office_phone="+19045550100",
    tz=TZ,
)
FLOW = graph.load_graph(graph.default_flow())


class Chat:
    """One visitor, pressing buttons by their labels."""

    def __init__(self, flow=FLOW, cat=CAT, now=NOW):
        self.flow, self.cat, self.now = flow, cat, now
        self.effects = []
        self._take(engine.start(flow, cat, now))

    def _take(self, result):
        self.result = result
        self.state, self.view = result.state, result.view
        self.effects += result.effects
        return result

    def send(self, kind, **fields):
        event = kind(seq=self.state.seq, **fields)
        return self._take(engine.handle(self.flow, self.state, event, self.cat, self.now))

    def labels(self):
        return [c.label for c in self.view.controls]

    def id_of(self, label):
        return next(c.id for c in self.view.controls if c.label == label)

    def press(self, label, *ticks):
        chosen = tuple(self.id_of(t) for t in ticks)
        return self.send(Press, button=self.id_of(label), chosen=chosen)

    def answer(self, text):
        return self.send(Answer, text=text)

    def skip(self):
        return self.send(Skip)

    def agree(self, *ticked):
        return self.send(Agree, ticked=ticked)

    def confirm(self):
        return self.send(Confirm)

    def back(self):
        return self.send(Back)

    def restart(self):
        return self.send(Restart)

    def handover(self):
        return self.send(Handover)

    def said(self, role="bot"):
        return [e.text for e in self.effects if isinstance(e, Say) and e.role == role]

    def of(self, kind):
        return [e for e in self.effects if isinstance(e, kind)]

    # Shortcuts along the default flow.

    def to_zip(self, machine="317G"):
        self.press(machine)
        self.press("Continue")
        self.press("No, machine only")
        self.press("Delivery")
        return self

    def to_name(self, machine="317G"):
        self.to_zip(machine)
        self.answer("32256")
        self.answer("2027-01-05T09:00")
        self.answer("2027-01-06T09:00")
        return self

    def to_consent(self, email="pat@example.com"):
        self.to_name()
        self.answer("Pat Example")
        self.answer("(904) 555-0142")
        if email:
            self.answer(email)
        else:
            self.skip()
        self.skip()
        return self
