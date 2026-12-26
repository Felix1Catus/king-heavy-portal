"""The test chat beside the chart (chat.md section 9): the real engine on the draft, no effects.

Its whole state is signed and held in the page, so it writes no rows. What a real chat would do
is printed as a line of the transcript instead.
"""

from dataclasses import dataclass

from django.core import signing

from apps.chat import actions
from apps.core.models import SiteSettings
from chatengine import engine
from chatengine.types import RecordConsent, Run, SaveLead, Say

SALT = "flows.testchat"
MAX_AGE = 24 * 3600
NOTE = "note"  # the role of a printed effect


@dataclass(frozen=True)
class Line:
    role: str
    text: str


def sign(flow, user, state):
    data = {"f": flow.pk, "u": user.pk, "r": flow.draft_rev, "s": engine.dump_state(state)}
    return signing.dumps(data, salt=SALT, compress=True)


def read(token, flow, user):
    """(state, the rev it was signed at), or None for one that is not this person's test."""
    try:
        data = signing.loads(token, salt=SALT, max_age=MAX_AGE)
        if data["f"] != flow.pk or data["u"] != user.pk:
            return None
        return engine.load_state(data["s"]), data["r"]
    except (signing.BadSignature, KeyError, TypeError, ValueError):
        return None


def lines(result):
    """The transcript lines of one result, with every effect printed."""
    site = SiteSettings.load()
    found = []
    for effect in result.effects:
        match effect:
            case Say():
                found.append(Line(effect.role, effect.text))
            case Run():
                text = actions.preview(effect.action, result.state.answers, site)
                found.append(Line(NOTE, text))
            case SaveLead() if effect.trigger != "contact":
                what = {
                    "confirm": "Would save this quote request and alert the team of a new lead.",
                    "handover": "Would save a lead and alert the team to call this person.",
                }.get(effect.trigger, "Would save this as a complete lead.")
                found.append(Line(NOTE, what))
            case RecordConsent():
                boxes = ", ".join(
                    f"{key} {'ticked' if ticked else 'not ticked'}"
                    for key, _, ticked in effect.boxes
                )
                if boxes:
                    found.append(Line(NOTE, f"Would record consent: {boxes}."))
    return found
