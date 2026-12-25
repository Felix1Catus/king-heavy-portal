"""B6: the Leads tab."""

import csv
import io
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone
from procrastinate.contrib.django.models import ProcrastinateJob

from apps.chat.models import ChatMessage, ChatSession
from apps.consent import services as consent
from apps.consent.models import ConsentText
from apps.contacts import services as contacts
from apps.contacts.models import Contact, ContactMethod
from apps.core.models import ActivityEvent
from apps.flows.models import FlowVersion
from apps.leads.models import Lead

pytestmark = pytest.mark.django_db(serialized_rollback=True)

LIST = "/admin/leads/lead/"
ADD = "/admin/leads/lead/add/"
PHONE = "+19045550142"


def lead(**fields):
    fields.setdefault("phone", PHONE)
    return Lead.objects.create(**fields)


def change(row):
    return reverse("admin:leads_lead_change", args=[row.pk])


def mark(client, row, status, **data):
    url = reverse("admin:leads_lead_mark", args=[row.pk])
    return client.post(url, {"status": status, **data})


def form_data(response):
    """What the page's form would post back, unchanged."""
    admin_form = response.context["adminform"].form
    data = {}
    forms = [admin_form]
    for inline in response.context["inline_admin_formsets"]:
        forms += [inline.formset.management_form, *inline.formset.forms]
    for form in forms:
        for bound in form:
            value = bound.value()
            if bound.name == "attachments":
                data[bound.html_name] = [str(getattr(v, "pk", v)) for v in value or []]
            elif hasattr(bound.field, "fields"):  # a date and a time box
                parts = bound.field.widget.decompress(value) if value else ["", ""]
                data[f"{bound.html_name}_0"], data[f"{bound.html_name}_1"] = [
                    str(p or "") for p in parts
                ]
            elif value is not None and value is not False:
                data[bound.html_name] = str(value)
            if bound.field.show_hidden_initial:
                data[bound.html_initial_name] = data.get(bound.html_name, "")
    return data


@pytest.mark.parametrize("role", ["owner", "Admin", "Manager", "Staff"])
def test_every_role_works_leads(role, client, sign_in):
    row = lead(name="Pat Doe", email="pat@example.com")
    sign_in(role)
    for url in (LIST, ADD, change(row)):
        assert client.get(url).status_code == 200, url
    page = client.get(LIST).content.decode()
    assert f'href="tel:{PHONE}"' in page
    assert 'href="mailto:pat@example.com"' in page
    assert "Not contacted yet" in page
    assert "Mark contacted" in page
    can_export = role != "Staff"
    assert client.get(LIST + "export/").status_code == (200 if can_export else 403)
    delete = client.get(reverse("admin:leads_lead_delete", args=[row.pk]))
    assert delete.status_code == (200 if role in ("owner", "Admin") else 403)


def test_uncontacted_first_then_newest(client, sign_in):
    old, done, _ = lead(name="old"), lead(name="done"), lead(name="new")
    done.status = Lead.Status.CONTACTED
    done.save()
    Lead.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(hours=3))
    sign_in("Staff")
    response = client.get(LIST)
    assert [row.name for row in response.context["cl"].result_list] == ["new", "old", "done"]
    assert "Not contacted yet: 3 h 0 min" in response.content.decode()


def test_mark_contacted_won_and_lost(client, sign_in):
    row = lead()
    sign_in("Staff")
    assert client.get(reverse("admin:leads_lead_mark", args=[row.pk])).status_code == 405
    response = mark(client, row, "contacted", next=LIST + "?source__exact=manual")
    assert response["Location"] == LIST + "?source__exact=manual"
    row.refresh_from_db()
    assert row.status == "contacted"
    assert row.first_contacted_at
    mark(client, row, "lost", loss_reason="Too far")
    row.refresh_from_db()
    assert (row.status, row.loss_reason) == ("lost", "Too far")
    assert mark(client, row, "converted", next="https://evil.example/")["Location"] == change(row)
    row.refresh_from_db()
    assert (row.status, row.loss_reason) == ("converted", "")
    mark(client, row, "contacted")  # a page left open
    row.refresh_from_db()
    assert row.status == "converted"


def test_could_not_reach_still_waits(client, sign_in):
    row = lead()
    sign_in("Staff")
    mark(client, row, "no_connect")
    assert Lead.objects.filter(Lead.uncontacted()).count() == 1


def test_adding_by_hand(client, sign_in):
    ann = Contact.objects.create(first_name="Ann")
    contacts.add_method(ann, ContactMethod.Kind.PHONE, "904-555-0142")
    sign_in("Staff")
    data = form_data(client.get(ADD))
    assert data["source"] == "phone"
    data.update(name="Ann Lee", phone="(904) 555-0142", **{"notes-0-body": "Rang about a 35P"})
    assert client.post(ADD, data).status_code == 302
    row = Lead.objects.get()
    assert (row.phone, row.contact, row.source) == (PHONE, ann, "phone")
    assert row.notes.get().author.email == "staff@example.com"
    assert ProcrastinateJob.objects.filter(task_name="leads.queue_alerts").count() == 1


def test_adding_needs_a_phone_or_email(client, sign_in):
    sign_in("Staff")
    data = form_data(client.get(ADD))
    data["name"] = "Nobody"
    assert "phone number or an email" in client.post(ADD, data).content.decode()
    assert not Lead.objects.exists()


def test_editing_assigning_and_notes(client, sign_in):
    row = lead(name="Pat")
    user = sign_in("Staff")
    data = form_data(client.get(change(row)))
    data.update(assigned_to=str(user.pk), **{"notes-0-body": "Call after lunch"})
    assert client.post(change(row), data).status_code == 302
    row.refresh_from_db()
    assert row.assigned_to == user
    assert row.status == "new"
    assert not row.first_contacted_at
    # The note stays as written, and a second is added beside it.
    data = form_data(client.get(change(row)))
    data["notes-0-body"] = "rewritten"
    data["notes-1-body"] = "Second"
    data["notes-TOTAL_FORMS"] = "2"
    assert client.post(change(row), data).status_code == 302
    assert [note.body for note in row.notes.all()] == ["Call after lunch", "Second"]


def test_a_stale_page_does_not_put_the_status_back(client, sign_in):
    row = lead(name="Pat")
    sign_in("Staff")
    data = form_data(client.get(change(row)))
    mark(client, row, "quoted")
    data["name"] = "Pat Doe"
    client.post(change(row), data)
    row.refresh_from_db()
    assert row.status == "quoted"


def test_transcript_consent_contact_and_near_match(client, sign_in):
    version = FlowVersion.objects.get()
    session = ChatSession.objects.create(
        token_hash="x", flow_version=version, state={}, last_seen_at=timezone.now(),
        expires_at=timezone.now(),
    )  # fmt: skip
    ChatMessage.objects.create(session=session, n=1, role="visitor", step="s", text="<b>hello</b>")
    wording = ConsentText.objects.create(key="sms_quote", body="Text me about this quote.")
    consent.publish(wording, sign_in("owner"))
    consent.request(
        "sms", PHONE, "quote", "chat", ("sms_quote", wording.version), True,
        chat_session=session.pk,
    )  # fmt: skip
    ann, pat = Contact.objects.create(first_name="Ann"), Contact.objects.create(first_name="Pat")
    contacts.add_method(ann, "phone", PHONE)
    contacts.add_method(pat, "email", "pat@example.com")
    row = lead(chat_session=session, source="chat", contact=ann, email="pat@example.com")
    page = client.get(change(row)).content.decode()
    assert "&lt;b&gt;hello&lt;/b&gt;" in page
    assert "Texts about a quote: ticked, wording version 1" in page
    assert "Unfinished chat" in client.get(LIST).content.decode()
    assert f"?id={ann.pk}&amp;id={pat.pk}" in page

    response = client.post(LIST + "export/", {"format": "0", "resource": "0"} | _fields(client))
    rows = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert rows[0]["sms_quote_box"] == "ticked"
    assert rows[0]["sms_quote_version"] == "1"
    assert rows[0]["phone"] == PHONE
    assert rows[0]["source"] == "Website chat"
    assert ActivityEvent.objects.filter(verb="leads.exported").exists()


def _fields(client):
    """Every column ticked on the export page."""
    form = client.get(LIST + "export/").context["form"]
    return {name: "on" for name in form.fields if name.startswith("leadresource_")}


def test_search_and_filters(client, sign_in):
    lead(name="Pat", source="messenger")
    lead(name="Kim", phone="+19045550199", status="lost")
    sign_in("Staff")

    def names(query):
        return [row.name for row in client.get(LIST + query).context["cl"].result_list]

    assert names("?q=(904)+555-0142") == ["Pat"]
    assert names("?q=kim") == ["Kim"]
    assert names("?source__exact=messenger") == ["Pat"]
    assert names("?contacted=no") == ["Pat"]
    assert names("?assigned=me") == []


def test_the_home_page_counts_who_waits(client, sign_in):
    sign_in("Staff")
    lead()
    lead()
    home = client.get("/admin/").context["home"]
    assert home["start"]["title"] == "2 leads are not contacted yet"
    assert home["sections"][0]["actions"][0]["hint"] == "2 not contacted yet"


def test_a_due_follow_up_comes_first_and_is_cleared_by_marking(client, sign_in):
    sign_in("Staff")
    due = lead(name="Old Caller", status="contacted", follow_up_at=timezone.now())
    lead(name="Just Done", status="contacted")
    page = client.get(LIST).content.decode()
    assert "Follow up due" in page
    assert page.index("Old Caller") < page.index("Just Done")
    assert "Just Done" not in client.get(LIST + "?follow_up=due").content.decode()
    mark(client, due, "quoted")
    due.refresh_from_db()
    assert due.follow_up_at is None


def test_the_home_page_says_what_is_still_to_set_up(client, sign_in, settings):
    settings.FORCE_TEST_MODE = True
    sign_in("Admin")
    page = client.get("/admin/").content.decode()
    assert "Still to set up" in page
    assert "add the office phone" in page
    assert "admin@example.com" in page  # not on the test list, so no alert would reach it
