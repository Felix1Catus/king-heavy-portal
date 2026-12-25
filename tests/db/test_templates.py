"""A14: templates on screen. Only Admins edit what the portal and the public chat send."""

import pytest
from auditlog.models import LogEntry
from django.core.exceptions import ValidationError

from apps.messaging.models import Template

pytestmark = pytest.mark.django_db

TEMPLATES = "/admin/messaging/template/"


def data(**changes):
    return {
        "name": "Spring offer",
        "channel": "sms",
        "category": "marketing",
        "subject": "",
        "body": "Hi {first_name|there}",
    } | changes


def marketing(**changes):
    return Template.objects.create(**data(**changes))


def system(key="stop_ack"):
    return Template.objects.get(system_key=key)


def post_change(client, template, **changes):
    posted = {
        name: getattr(template, name) for name in ("name", "channel", "category", "subject", "body")
    }
    return client.post(f"{TEMPLATES}{template.pk}/change/", posted | changes)


def test_every_system_template_is_there_and_valid():
    seeded = Template.objects.exclude(system_key=None)
    assert sorted(seeded.values_list("system_key", flat=True)) == sorted(Template.Key.values)
    for template in seeded:
        template.full_clean()
        assert template.admin_only


@pytest.mark.parametrize("field", ["body", "subject"])
def test_an_unknown_field_is_rejected_by_the_model(field):
    template = Template(**data(channel="email", subject="Hello") | {field: "Hi {nickname}"})
    with pytest.raises(ValidationError) as caught:
        template.full_clean()
    assert field in caught.value.message_dict


def test_an_unknown_field_is_rejected_on_the_screen(client, sign_in):
    sign_in("Manager")
    page = client.post(f"{TEMPLATES}add/", data(body="Hi {nickname}"))
    assert "is not a field" in str(page.context["adminform"].form.errors["body"])
    assert not Template.objects.filter(name="Spring offer").exists()


@pytest.mark.parametrize(
    "changes",
    [{"channel": "email", "subject": ""}, {"channel": "sms", "subject": "Hello"}],
)
def test_email_has_a_subject_and_a_text_has_none(changes):
    with pytest.raises(ValidationError) as caught:
        Template(**data(**changes)).full_clean()
    assert "subject" in caught.value.message_dict


def test_a_browsers_line_breaks_count_once():
    template = Template(**data(body="a\r\nb"))
    template.full_clean()
    assert template.body == "a\nb"


def test_a_manager_makes_and_changes_marketing_templates(client, sign_in):
    manager = sign_in("Manager")
    assert client.post(f"{TEMPLATES}add/", data()).status_code == 302
    template = Template.objects.get(name="Spring offer")
    assert template.updated_by == manager
    assert post_change(client, template, body="New words").status_code == 302
    template.refresh_from_db()
    assert template.body == "New words"
    assert LogEntry.objects.get_for_object(template).first().actor == manager


@pytest.mark.parametrize("key", Template.Key.values)
def test_a_manager_cannot_change_a_system_template(client, sign_in, key):
    sign_in("Manager")
    template = system(key)
    before = template.body
    assert post_change(client, template, body="Buy now").status_code == 403
    assert client.post(f"{TEMPLATES}{template.pk}/delete/", {"post": "yes"}).status_code == 403
    template.refresh_from_db()
    assert template.body == before


def test_a_manager_cannot_touch_or_make_a_visitor_template(client, sign_in):
    sign_in("Manager")
    own = marketing(name="Visitor note", category="visitor")
    assert post_change(client, own, body="Buy now").status_code == 403
    assert client.post(f"{TEMPLATES}{own.pk}/delete/", {"post": "yes"}).status_code == 403

    page = client.post(f"{TEMPLATES}add/", data(category="visitor"))
    assert "category" in page.context["adminform"].form.errors
    mine = marketing()
    page = post_change(client, mine, category="visitor")
    assert "category" in page.context["adminform"].form.errors
    mine.refresh_from_db()
    assert mine.category == "marketing"


def test_an_admin_changes_system_and_visitor_templates(client, sign_in):
    sign_in("Admin")
    template = system()
    response = post_change(client, template, body="Stopped.", channel="email", category="marketing")
    assert response.status_code == 302
    template.refresh_from_db()
    # The words changed; what the portal relies on did not.
    assert (template.body, template.channel, template.category) == (
        "Stopped.",
        "sms",
        "confirmation",
    )
    assert client.post(f"{TEMPLATES}add/", data(category="visitor")).status_code == 302


@pytest.mark.parametrize("role", ["Admin", "owner"])
def test_a_system_template_is_not_deleted_on_screen(client, sign_in, role):
    sign_in(role)
    template = system()
    assert client.post(f"{TEMPLATES}{template.pk}/delete/", {"post": "yes"}).status_code == 403
    client.post(
        TEMPLATES, {"action": "delete_selected", "_selected_action": [template.pk], "post": "yes"}
    )
    assert Template.objects.filter(pk=template.pk).exists()


def test_bulk_delete_is_not_offered(client, sign_in):
    sign_in("Manager")
    template = system()
    client.post(
        TEMPLATES, {"action": "delete_selected", "_selected_action": [template.pk], "post": "yes"}
    )
    assert Template.objects.filter(pk=template.pk).exists()


def test_staff_have_no_template_screens(client, sign_in):
    sign_in("Staff")
    assert client.get(TEMPLATES).status_code == 403
