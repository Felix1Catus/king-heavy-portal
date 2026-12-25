"""A17: merging two contacts."""

from datetime import timedelta

import pytest
from django.db.models import ProtectedError
from django.urls import reverse
from django.utils import timezone

from apps.consent import services as consent
from apps.consent.history import events_for
from apps.consent.models import ConsentEvent, ConsentState, ConsentText, Suppression
from apps.contacts.filters import group_contacts
from apps.contacts.models import Contact, ContactMethod, Group
from apps.contacts.services import CannotMerge, add_method, do_not_contact, merge
from apps.core.models import ActivityEvent

from .test_contacts import make, methods_of

pytestmark = pytest.mark.django_db

LIST = "/admin/contacts/contact/"


def opted_out():
    return sorted(Suppression.objects.active().values_list("channel", "address", "reason"))


def everything(model):
    return list(model.objects.order_by("pk").values())


def merge_url(*contacts):
    ids = "&".join(f"id={contact.pk}" for contact in contacts)
    return f"{reverse('admin:contacts_contact_merge')}?{ids}"


def reload(*contacts):
    for contact in contacts:
        contact.refresh_from_db()


def test_phones_emails_tags_and_groups_move_and_nothing_is_deleted():
    ann = make(phone="9045550100", tags=["vip"], notes="Likes the 325G")
    annie = make(
        "Annie",
        "",
        phone="9045550101",
        email="ann@example.com",
        tags=["vip", "repeat"],
        company="Lee Landscaping",
        notes="Pays by card",
    )
    group = Group.objects.create(name="Best")
    group.members.add(annie)

    kept = merge(ann, annie, None)

    assert kept.pk == ann.pk
    reload(ann, annie)
    assert methods_of(ann) == [
        ("phone", "+19045550100", True),
        ("phone", "+19045550101", False),  # the keeper's own number stays the primary one
        ("email", "ann@example.com", True),
    ]
    assert sorted(ann.tags.names()) == ["repeat", "vip"]
    assert list(group.members.all()) == [ann]
    assert (ann.first_name, ann.last_name, ann.company) == ("Ann", "Lee", "Lee Landscaping")
    assert ann.notes == "Likes the 325G\n\nPays by card"
    assert annie.merged_into == ann
    assert Contact.objects.count() == 2  # hidden, not deleted
    assert (annie.first_name, annie.company) == ("Annie", "Lee Landscaping")
    assert not annie.methods.exists()
    assert not annie.tags.exists()
    [logged] = ActivityEvent.objects.filter(verb="contact.merged")
    assert (logged.object_id, logged.data) == (str(ann.pk), {"merged": annie.pk})


def test_consent_history_is_not_updated_and_follows_the_merge():
    ann = make(phone="9045550100")
    annie = make("Annie", phone="9045550101", email="ann@example.com")
    ConsentText.objects.create(key="sms_quote", body="Words", published_at=timezone.now())
    consent.request("sms", "+19045550101", "quote", "chat", ("sms_quote", 1), True)
    # About an address she no longer has: only the event's contact ties it to her.
    consent.request("sms", "+19045550102", "quote", "chat", ("sms_quote", 1), True, contact=annie)
    consent.withdraw("email", "ann@example.com", "email_unsubscribe", "marketing", "email_link")
    events, states, rows = map(everything, (ConsentEvent, ConsentState, Suppression))

    merge(ann, annie, None)

    assert everything(ConsentEvent) == events  # not one row changed or added
    assert everything(ConsentState) == states
    assert everything(Suppression) == rows
    ann.refresh_from_db()
    assert events_for(ann).count() == 3


@pytest.mark.parametrize("marked", ["winner", "loser", "both, loser first"])
def test_the_earlier_do_not_contact_wins_and_covers_every_address(make_user, marked):
    early, late = make_user("Staff"), make_user("Admin")
    ann = make(phone="9045550100")
    annie = make("Annie", email="ann@example.com")
    if marked == "winner":
        do_not_contact(ann, early)
        first = ann
    elif marked == "loser":
        do_not_contact(annie, early)
        first = annie
    else:
        do_not_contact(annie, early)
        do_not_contact(ann, late)
        first = annie
    reload(first)
    since = first.do_not_contact_at

    merge(Contact.objects.get(pk=ann.pk), Contact.objects.get(pk=annie.pk), late)

    ann.refresh_from_db()
    assert (ann.do_not_contact_at, ann.do_not_contact_by) == (since, early)
    assert opted_out() == [
        ("email", "ann@example.com", "do_not_contact"),
        ("sms", "+19045550100", "do_not_contact"),
    ]


def test_an_older_mark_on_the_loser_replaces_a_newer_one(make_user):
    old, new = make_user("Staff"), make_user("Admin")
    ann, annie = make(), make("Annie")
    long_ago = timezone.now() - timedelta(days=100)
    Contact.objects.filter(pk=annie.pk).update(do_not_contact_at=long_ago, do_not_contact_by=old)
    do_not_contact(ann, new)
    merge(ann, annie, new)
    ann.refresh_from_db()
    assert (ann.do_not_contact_at, ann.do_not_contact_by) == (long_ago, old)


def test_merging_two_unmarked_contacts_opts_nobody_out():
    merge(make(phone="9045550100"), make("Annie", email="ann@example.com"), None)
    assert not Suppression.objects.exists()
    assert Contact.objects.filter(do_not_contact_at__isnull=False).count() == 0


def test_what_reaches_a_merged_contact_goes_to_the_one_kept(make_user):
    ann, annie = make(), make("Annie")
    stale = Contact.objects.get(pk=annie.pk)
    merge(ann, annie, None)
    method = add_method(stale, "phone", "9045550100")
    assert method.contact == ann
    do_not_contact(stale, make_user("Staff"))
    reload(ann, annie)
    assert ann.do_not_contact_at
    assert not annie.do_not_contact_at
    assert opted_out() == [("sms", "+19045550100", "do_not_contact")]


def test_merging_again_keeps_every_merged_contact_one_step_away():
    first, second, third = make("A"), make("B"), make("C")
    ConsentEvent.objects.create(
        channel="sms",
        address="+19045550109",
        purpose="quote",
        action="requested",
        source="chat",
        contact=first,
    )
    merge(second, first, None)
    merge(third, second, None)
    reload(first, second, third)
    assert (first.merged_into, second.merged_into, third.merged_into) == (third, third, None)
    assert events_for(third).count() == 1


def test_a_contact_cannot_be_merged_with_itself_or_twice():
    ann, annie, bo = make(), make("Annie"), make("Bo")
    with pytest.raises(CannotMerge):
        merge(ann, ann, None)
    merge(ann, annie, None)
    for winner, loser in [(bo, annie), (annie, bo)]:
        with pytest.raises(CannotMerge):
            merge(winner, loser, None)
    bo.refresh_from_db()
    assert bo.merged_into is None


def test_a_merged_contact_is_hidden_and_its_page_leads_to_the_keeper(client, sign_in):
    ann = make(phone="9045550100")
    annie = make("Annie", "Zed", email="ann@example.com", tags=["vip"])
    group = Group.objects.create(name="VIP", filter_params={"q": "Zed"})
    sign_in("Admin")
    merge(ann, annie, None)

    listed = client.get(LIST).context["cl"]
    assert list(listed.result_list) == [ann]
    assert list(client.get(LIST, {"q": "Zed"}).context["cl"].result_list) == []
    assert list(group_contacts(group)) == []
    picker = client.get(
        "/admin/autocomplete/",
        {"app_label": "contacts", "model_name": "group", "field_name": "members", "term": ""},
    )
    assert [row["id"] for row in picker.json()["results"]] == [str(ann.pk)]
    old_page = client.get(f"{LIST}{annie.pk}/change/")
    assert (old_page.status_code, old_page.url) == (302, f"{LIST}{ann.pk}/change/")


def test_a_contact_others_were_merged_into_cannot_be_deleted(client, sign_in):
    ann, annie = make(), make("Annie")
    merge(ann, annie, None)
    with pytest.raises(ProtectedError):
        Contact.objects.get(pk=ann.pk).delete()
    sign_in("Admin")
    page = client.post(f"{LIST}{ann.pk}/delete/", {"post": "yes"})
    assert page.status_code == 200
    assert "would require deleting" in page.content.decode()
    assert Contact.objects.count() == 2


def test_a_manager_merges_two_chosen_from_the_list(client, sign_in):
    ann = make(phone="9045550100")
    annie = make("Annie", email="ann@example.com")
    sign_in("Manager")
    chosen = {"action": "merge_selected", "_selected_action": [ann.pk, annie.pk]}
    asked = client.post(LIST, chosen)
    assert asked.status_code == 302
    page = client.get(asked.url)
    assert "Which one is kept?" in page.content.decode()
    reload(annie)
    assert annie.merged_into is None  # looking changes nothing

    assert client.post(asked.url, {}).status_code == 200  # nothing chosen
    done = client.post(asked.url, {"keep": str(annie.pk)}, follow=True)
    assert done.redirect_chain[-1][0] == f"{LIST}{annie.pk}/change/"
    reload(ann, annie)
    assert ann.merged_into == annie
    assert annie.merged_into is None
    assert ContactMethod.objects.filter(contact=annie).count() == 2


@pytest.mark.parametrize("how_many", [1, 3])
def test_merging_needs_exactly_two(client, sign_in, how_many):
    people = [make("A"), make("B"), make("C")]
    sign_in("Admin")
    chosen = {"action": "merge_selected", "_selected_action": [p.pk for p in people[:how_many]]}
    page = client.post(LIST, chosen, follow=True)
    assert "Choose two contacts to merge." in page.content.decode()
    assert "Which one is kept?" not in client.get(merge_url(*people[:how_many])).content.decode()
    client.post(merge_url(*people[:how_many]), {"keep": str(people[0].pk)})
    assert not Contact.objects.exclude(merged_into=None).exists()


def test_staff_cannot_merge(client, sign_in):
    ann, annie = make(), make("Annie")
    sign_in("Staff")
    action_form = client.get(LIST).context["action_form"]
    assert "merge_selected" not in dict(action_form.fields["action"].choices)
    client.post(LIST, {"action": "merge_selected", "_selected_action": [ann.pk, annie.pk]})
    assert client.post(merge_url(ann, annie), {"keep": str(ann.pk)}).status_code == 403
    assert not Contact.objects.exclude(merged_into=None).exists()
