"""Every URL, requested by every kind of person (tasks.md: each new URL gets a row here).

A URL without a row fails the run, and so does a row without a URL. The rows are GETs; what may be
changed by a POST is tested with the screen it belongs to.
"""

from urllib.parse import urlsplit

import pytest
from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from auditlog.models import LogEntry
from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.test import override_settings
from django.urls import URLPattern, get_resolver
from django.utils import timezone
from procrastinate.contrib.django.models import ProcrastinateJob

from apps.catalog.models import DeliveryZone, Equipment, Price, ZipCode
from apps.consent.models import ConsentEvent, ConsentText, Suppression
from apps.contacts.models import Contact
from apps.contacts.models import Group as ContactGroup
from apps.core import jobs, tasks
from apps.core.models import ActivityEvent, Heartbeat, Secret, SiteSettings, TestAddress
from apps.flows.models import Flow
from apps.imports.models import ImportBatch
from apps.inspections import services
from apps.inspections.models import AttachmentUnit, Inspection, Unit
from apps.leads.models import Alert, Lead, Spend
from apps.messaging.models import Campaign, InboundMessage, Template
from apps.messenger.models import MessengerSettings, MessengerThread
from tests.conftest import enrol, jpeg

ROLES = ("anonymous", "Staff", "Manager", "Admin", "owner")

# What a GET answers, per role in that order. "login": sent to the sign-in page. "again": asked for
# the password once more. Signed-in users have their second code set up.
EVERYONE = ("200", "200", "200", "200", "200")
VISITORS = ("200", "302", "302", "302", "302")  # signed-in users are sent on
SIGNED_IN = ("login", "200", "200", "200", "200")
ADMINS = ("login", "403", "403", "200", "200")
MANAGERS = ("login", "403", "200", "200", "200")
OWNER = ("login", "403", "403", "403", "200")
NOBODY = ("login", "403", "403", "403", "403")
AGAIN = ("login", "again", "again", "again", "again")
SENT_ON = ("login", "302", "302", "302", "302")
ADMINS_SENT_ON = ("login", "403", "403", "302", "302")
# the flow editor's JSON: 401 rather than the sign-in page
EDITORS = ("401", "403", "200", "200", "200")
EDITORS_POST = ("401", "403", "405", "405", "405")
ANOTHERS = ("login", "404", "404", "404", "404")  # another driver's unfinished inspection


def admin_model(path, app_model, obj, *, view, add, delete):
    """The five pages every admin model has, and the bare object address that redirects."""
    base = f"/admin/{path}/"
    name = f"admin:{app_model}"
    return {
        f"{name}_changelist": (base, view),
        f"{name}_add": (f"{base}add/", add),
        f"{name}_history": (f"{base}{obj}/history/", view),
        f"{name}_delete": (f"{base}{obj}/delete/", delete),
        f"{name}_change": (f"{base}{obj}/change/", view),
        f"admin/{path}/<path:object_id>/": (f"{base}{obj}/", SENT_ON),
    }


# URL name (or route, where Django gives none) -> (address to request, answers)
ROWS = {
    "healthz": ("/healthz", EVERYONE),
    "healthz_web": ("/healthz/web", EVERYONE),
    # 503 for everyone here: BACKUP_CHECK is off outside the server.
    "healthz_backup": ("/healthz/backup", ("503",) * 5),
    # the public chat: open to anyone, signed in or not; its three posts refuse a GET
    "chat:widget": ("/chat/widget.js", EVERYONE),
    "chat:frame": ("/chat/frame", EVERYONE),
    "chat:start": ("/chat/start", ("405",) * 5),
    "chat:resume": ("/chat/resume", ("405",) * 5),
    "chat:event": ("/chat/event", ("405",) * 5),
    "chat:health": ("/chat/health", EVERYONE),
    "chat:test": ("/chat/test", EVERYONE),
    # the flow editor: Admins and Managers
    "flows:edit": ("/portal/flows/{flow}/edit", MANAGERS),
    "flows:state": ("/portal/flows/{flow}/state", EDITORS),
    "flows:change": ("/portal/flows/{flow}/change", EDITORS_POST),
    "flows:ping": ("/portal/flows/{flow}/ping", EDITORS),
    "flows:publish": ("/portal/flows/{flow}/publish", EDITORS_POST),
    "flows:discard": ("/portal/flows/{flow}/discard", EDITORS_POST),
    "flows:versions": ("/portal/flows/{flow}/versions", EDITORS),
    "flows:restore": ("/portal/flows/{flow}/versions/1/restore", EDITORS_POST),
    "flows:test": ("/portal/flows/{flow}/test", MANAGERS),
    "flows:test_event": ("/portal/flows/{flow}/test/event", EDITORS_POST),
    # Meta's webhook: with no verify token saved it lets nobody in
    "messenger:webhook": ("/hooks/meta/messenger/", ("403",) * 5),
    # Google Ads: a POST only, checked by the key in its body
    "hooks:google_ads_lead_form": ("/hooks/google-ads/lead-form/", ("405",) * 5),
    # the providers' webhooks: a POST only, checked by signature or secret
    "twilio_inbound": ("/hooks/twilio/inbound/", ("405",) * 5),
    "twilio_status": ("/hooks/twilio/status/", ("405",) * 5),
    "postmark_tracking": ("/anymail/postmark/tracking/", ("403",) * 5),
    "postmark_inbound": ("/anymail/postmark/inbound/", ("403",) * 5),
    # the confirm link of an offers email: whoever holds it
    "consent:confirm": ("/c/nokey", EVERYONE),
    # the public sign-up page for offers
    "offers": ("/offers", EVERYONE),
    # ours: a POST only
    "skip_authenticator": ("/accounts/2fa/skip/", ("login", "405", "405", "405", "405")),
    # allauth
    "account_login": ("/accounts/login/", VISITORS),
    "account_logout": ("/accounts/logout/", SIGNED_IN),
    "account_inactive": ("/accounts/inactive/", EVERYONE),
    "account_signup": ("/accounts/signup/", VISITORS),  # visitors are told it is closed
    "account_reauthenticate": ("/accounts/reauthenticate/", SIGNED_IN),
    "account_request_reauthentication_code": ("/accounts/reauthenticate/code/", AGAIN),
    "account_confirm_reauthentication_code": ("/accounts/reauthenticate/code/confirm/", SENT_ON),
    "account_email": ("/accounts/email/", ("404",) * 5),  # closed: see config/urls.py
    "account_email_verification_sent": ("/accounts/confirm-email/", EVERYONE),
    "account_change_password": ("/accounts/password/change/", SIGNED_IN),
    "account_set_password": ("/accounts/password/set/", SENT_ON),
    "account_reset_password": ("/accounts/password/reset/", EVERYONE),
    "account_confirm_login_code": ("/accounts/login/code/confirm/", SENT_ON),
    "account_confirm_email": ("/accounts/confirm-email/nokey/", EVERYONE),
    "account_reset_password_from_key": ("/accounts/password/reset/key/1-nokey/", EVERYONE),
    "account_reset_password_from_key_done": ("/accounts/password/reset/key/done/", EVERYONE),
    "account_reset_password_done": ("/accounts/password/reset/done/", EVERYONE),
    "mfa_index": ("/accounts/2fa/", SIGNED_IN),
    "mfa_authenticate": ("/accounts/2fa/authenticate/", SENT_ON),
    "mfa_reauthenticate": ("/accounts/2fa/reauthenticate/", SIGNED_IN),
    "mfa_activate_totp": ("/accounts/2fa/totp/activate/", AGAIN),
    "mfa_deactivate_totp": ("/accounts/2fa/totp/deactivate/", AGAIN),
    "mfa_view_recovery_codes": ("/accounts/2fa/recovery-codes/", AGAIN),
    "mfa_generate_recovery_codes": ("/accounts/2fa/recovery-codes/generate/", AGAIN),
    "mfa_download_recovery_codes": ("/accounts/2fa/recovery-codes/download/", AGAIN),
    # admin shell
    "admin:index": ("/admin/", SIGNED_IN),
    "admin:search": ("/admin/search/", SIGNED_IN),
    "admin:login": ("/admin/login/", SENT_ON),
    "admin:logout": ("/admin/logout/", ("302", "405", "405", "405", "405")),
    "admin:password_change": ("/admin/password_change/", SIGNED_IN),
    "admin:password_change_done": ("/admin/password_change/done/", SIGNED_IN),
    "admin:autocomplete": ("/admin/autocomplete/", NOBODY),  # without a query
    "admin:jsi18n": ("/admin/jsi18n/", SIGNED_IN),
    "admin:view_on_site": ("/admin/r/{user_type}/{user}/", ("login", "404", "404", "404", "404")),
    "admin:app_list": ("/admin/accounts/", ("login", "404", "404", "200", "200")),
    "admin/(?P<url>.*)$": ("/admin/nothing-here/", ("login", "404", "404", "404", "404")),
    # settings and the test list
    "admin:core_sitesettings_changelist": ("/admin/core/sitesettings/", ADMINS_SENT_ON),
    "admin:core_sitesettings_add": ("/admin/core/sitesettings/add/", NOBODY),
    "admin:core_sitesettings_history": ("/admin/core/sitesettings/1/history/", ADMINS),
    "admin:core_sitesettings_delete": ("/admin/core/sitesettings/1/delete/", NOBODY),
    "admin:core_sitesettings_change": ("/admin/core/sitesettings/1/change/", ADMINS),
    "admin/core/sitesettings/<path:object_id>/": ("/admin/core/sitesettings/1/", SENT_ON),
    "admin:core_sitesettings_test_mode": ("/admin/core/sitesettings/test-mode/", OWNER),
    "admin:core_sitesettings_connect": ("/admin/core/sitesettings/connect/", ADMINS),
    **admin_model(
        "core/testaddress", "core_testaddress", "{entry_listed}",
        view=ADMINS, add=OWNER, delete=ADMINS,
    ),
    **admin_model("core/secret", "core_secret", "{secret}", view=ADMINS, add=ADMINS, delete=ADMINS),
    # admin models
    "admin:auth_user_password_change": ("/admin/accounts/user/{user}/password/", ADMINS),
    **admin_model(
        "accounts/user", "accounts_user", "{user}", view=ADMINS, add=ADMINS, delete=OWNER
    ),
    **admin_model("auth/group", "auth_group", "{group}", view=ADMINS, add=OWNER, delete=OWNER),
    **admin_model(
        "account/emailaddress", "account_emailaddress", "{email}",
        view=OWNER, add=OWNER, delete=OWNER,
    ),
    **admin_model(
        "mfa/authenticator", "mfa_authenticator", "{authenticator}",
        view=OWNER, add=NOBODY, delete=OWNER,
    ),
    **admin_model(
        "core/activityevent", "core_activityevent", "{activity}",
        view=ADMINS, add=NOBODY, delete=NOBODY,
    ),
    **admin_model(
        "auditlog/logentry", "auditlog_logentry", "{entry}",
        view=ADMINS, add=NOBODY, delete=NOBODY,
    ),
    **admin_model(
        "procrastinate/procrastinatejob", "procrastinate_procrastinatejob", "{job}",
        view=ADMINS, add=NOBODY, delete=NOBODY,
    ),
    # catalog
    **admin_model(
        "catalog/equipment", "catalog_equipment", "{equipment}",
        view=ADMINS, add=ADMINS, delete=OWNER,
    ),
    **admin_model(
        "catalog/attachment", "catalog_attachment", "{attachment}",
        view=ADMINS, add=ADMINS, delete=OWNER,
    ),
    **admin_model(
        "catalog/price", "catalog_price", "{price}", view=ADMINS, add=ADMINS, delete=ADMINS
    ),
    **admin_model(
        "catalog/deliveryzone", "catalog_deliveryzone", "{zone}",
        view=ADMINS, add=ADMINS, delete=ADMINS,
    ),
    **admin_model(
        "catalog/zipcode", "catalog_zipcode", "{zip}", view=ADMINS, add=OWNER, delete=OWNER
    ),
    # templates
    **admin_model(
        "messaging/template", "messaging_template", "{template}",
        view=MANAGERS, add=MANAGERS, delete=MANAGERS,
    ),
    # contacts
    **admin_model(
        "contacts/contact", "contacts_contact", "{contact}",
        view=SIGNED_IN, add=MANAGERS, delete=ADMINS,
    ),
    "admin:contacts_contact_export": ("/admin/contacts/contact/export/", MANAGERS),
    **admin_model(
        "contacts/group", "contacts_group", "{contact_group}",
        view=SIGNED_IN, add=MANAGERS, delete=MANAGERS,
    ),
    **admin_model(
        "taggit/tag", "taggit_tag", "{tag}", view=MANAGERS, add=MANAGERS, delete=MANAGERS
    ),
    # Do not contact: anyone may ask for it, only an Admin lifts it
    "admin:contacts_contact_do_not_contact": (
        "/admin/contacts/contact/do-not-contact/?id={contact}", SIGNED_IN,
    ),
    "admin:contacts_contact_allow": ("/admin/contacts/contact/{contact}/allow/", ADMINS),
    "admin:contacts_contact_merge": (
        "/admin/contacts/contact/merge/?id={contact}&id={other_contact}", MANAGERS,
    ),
    # consent
    **admin_model(
        "consent/consenttext", "consent_consenttext", "{wording}",
        view=MANAGERS, add=ADMINS, delete=ADMINS,
    ),
    **admin_model(
        "consent/consentevent", "consent_consentevent", "{event}",
        view=MANAGERS, add=NOBODY, delete=NOBODY,
    ),
    **admin_model(
        "consent/suppression", "consent_suppression", "{suppression}",
        view=MANAGERS, add=ADMINS, delete=NOBODY,
    ),
    "admin:consent_suppression_lift": ("/admin/consent/suppression/{suppression}/lift/", ADMINS),
    "admin:consent_consenttext_publish": (  # a POST only
        "/admin/consent/consenttext/{wording}/publish/", ("login", "405", "405", "405", "405"),
    ),
    # replies: read only, everyone who works leads
    **admin_model(
        "messaging/inboundmessage", "messaging_inboundmessage", "{reply}",
        view=SIGNED_IN, add=NOBODY, delete=NOBODY,
    ),
    **admin_model(
        "messaging/campaign", "messaging_campaign", "{campaign}",
        view=MANAGERS, add=MANAGERS, delete=MANAGERS,
    ),
    "admin:messaging_campaign_review": ("/admin/messaging/campaign/{campaign}/review/", MANAGERS),
    "admin:messaging_campaign_export": ("/admin/messaging/campaign/{campaign}/export/", MANAGERS),
    "admin:contacts_contact_opt_in": ("/admin/contacts/contact/{contact}/opt-in/", SIGNED_IN),
    "admin:messaging_campaign_do": (  # a POST only
        "/admin/messaging/campaign/{campaign}/do/", ("login", "405", "405", "405", "405"),
    ),
    "admin:messaging_inboundmessage_do": (  # a POST only
        "/admin/messaging/inboundmessage/{reply}/do/", ("login", "405", "405", "405", "405"),
    ),
    # imports: whoever may import
    **admin_model(
        "imports/importbatch", "imports_importbatch", "{batch}",
        view=MANAGERS, add=MANAGERS, delete=NOBODY,
    ),
    "admin:imports_importbatch_conflicts": ("/admin/imports/importbatch/conflicts/", MANAGERS),
    # leads: everyone works them
    **admin_model(
        "leads/alert", "leads_alert", "{alert}", view=SIGNED_IN, add=NOBODY, delete=NOBODY
    ),
    "admin:leads_alert_test": (  # a POST only
        "/admin/leads/alert/send-test/", ("login", "403", "403", "405", "405"),
    ),
    **admin_model(
        "leads/lead", "leads_lead", "{lead}", view=SIGNED_IN, add=SIGNED_IN, delete=ADMINS
    ),
    **admin_model(
        "leads/spend", "leads_spend", "{spend}", view=MANAGERS, add=MANAGERS, delete=MANAGERS
    ),
    "admin:leads_spend_money": ("/admin/leads/spend/money/", MANAGERS),
    "admin:leads_lead_export": ("/admin/leads/lead/export/", MANAGERS),
    "admin:leads_lead_mark": (  # a POST only
        "/admin/leads/lead/{lead}/mark/", ("login", "405", "405", "405", "405"),
    ),
    "admin:leads_lead_do_not_contact": (
        "/admin/leads/lead/{lead}/do-not-contact/", SIGNED_IN,
    ),
    "admin:imports_importbatch_towbook": ("/admin/imports/importbatch/towbook/", MANAGERS),
    # equipment returns: the driver's pages. {inspection} is someone else's unfinished one.
    "inspections:home": ("/inspect/", SIGNED_IN),
    "inspections:new": ("/inspect/new/", SIGNED_IN),
    "inspections:detail": ("/inspect/{inspection}/", SIGNED_IN),
    "inspections:machine": ("/inspect/{inspection}/machine/", ANOTHERS),
    "inspections:save": ("/inspect/{inspection}/save/", ("login", "405", "405", "405", "405")),
    "inspections:photos": ("/inspect/{inspection}/photos/", ("login", "405", "405", "405", "405")),
    "inspections:photo": ("/inspect/photo/{photo}/", SIGNED_IN),
    # the office's list and the registers. Opening or adding one goes to the driver's page.
    "admin:inspections_inspection_changelist": ("/admin/inspections/inspection/", SIGNED_IN),
    "admin:inspections_inspection_add": ("/admin/inspections/inspection/add/", SENT_ON),
    "admin:inspections_inspection_history": (
        "/admin/inspections/inspection/{inspection}/history/", SIGNED_IN,
    ),
    "admin:inspections_inspection_delete": (
        "/admin/inspections/inspection/{inspection}/delete/", OWNER,
    ),
    "admin:inspections_inspection_change": (
        "/admin/inspections/inspection/{inspection}/change/", SENT_ON,
    ),
    "admin/inspections/inspection/<path:object_id>/": (
        "/admin/inspections/inspection/{inspection}/", SENT_ON,
    ),
    **admin_model(
        "inspections/unit", "inspections_unit", "{unit}", view=ADMINS, add=ADMINS, delete=OWNER
    ),
    **admin_model(
        "inspections/attachmentunit", "inspections_attachmentunit", "{attachment_unit}",
        view=ADMINS, add=ADMINS, delete=OWNER,
    ),
    # Messenger: everyone sees who has written; only an Admin sets it up or deletes a person
    **admin_model(
        "messenger/messengerthread", "messenger_messengerthread", "{messenger_thread}",
        view=SIGNED_IN, add=NOBODY, delete=ADMINS,
    ),
    "admin:messenger_messengersettings_changelist": (
        "/admin/messenger/messengersettings/", ADMINS_SENT_ON,
    ),
    "admin:messenger_messengersettings_add": (
        "/admin/messenger/messengersettings/add/", NOBODY,
    ),
    "admin:messenger_messengersettings_history": (
        "/admin/messenger/messengersettings/1/history/", ADMINS,
    ),
    "admin:messenger_messengersettings_delete": (
        "/admin/messenger/messengersettings/1/delete/", NOBODY,
    ),
    "admin:messenger_messengersettings_change": (
        "/admin/messenger/messengersettings/1/change/", ADMINS,
    ),
    "admin/messenger/messengersettings/<path:object_id>/": (
        "/admin/messenger/messengersettings/1/", SENT_ON,
    ),
    "admin:messenger_messengersettings_page_menu": (
        "/admin/messenger/messengersettings/page-menu/", ("login", "403", "403", "405", "405"),
    ),
}  # fmt: skip


def url_keys(patterns=None, route="", namespaces=()):
    """Every URL pattern of the site: its name, or its route when it has none."""
    for pattern in get_resolver().url_patterns if patterns is None else patterns:
        if isinstance(pattern, URLPattern):
            name = pattern.name and ":".join((*namespaces, pattern.name))
            yield name or route + str(pattern.pattern)
        else:
            inner = (*namespaces, pattern.namespace) if pattern.namespace else namespaces
            yield from url_keys(pattern.url_patterns, route + str(pattern.pattern), inner)


def missing_rows():
    return sorted(set(url_keys()) - set(ROWS))


def test_every_url_has_a_row_and_every_row_a_url():
    assert missing_rows() == []
    assert sorted(set(ROWS) - set(url_keys())) == []


@override_settings(ROOT_URLCONF="tests.db.urls_with_an_undeclared_page")
def test_an_undeclared_url_is_noticed():
    assert missing_rows() == ["somewhere-new/"]


@pytest.fixture
def things(clean_queue, make_user):
    """One object of each kind for the pages that need an id."""
    target = make_user("Staff", "target@example.com")
    enrol(target)
    SiteSettings.load()
    MessengerSettings.load()
    listed = TestAddress.objects.create(channel="sms", address="+19045550100")
    for name in ("rt", "bulk"):
        Heartbeat.objects.create(name=name, at=timezone.now())
    jobs.defer(tasks.heartbeat_rt, timestamp=0)
    machine = Equipment.objects.get(code="317g")
    contact = Contact.objects.create(first_name="Ann")
    contact.tags.add("vip")
    wording = ConsentText.objects.create(key="sms_quote", body="Text me")
    unit = Unit.objects.create(number=1, serial="FAKE317G001", equipment=machine)
    attachment_unit = AttachmentUnit.objects.create(number=2, serial="FAKEATT002")
    inspection = Inspection.objects.create(driver=target, return_call="101", unit=unit)
    return {
        "flow": Flow.objects.get(key="chat").pk,
        "unit": unit.pk,
        "attachment_unit": attachment_unit.pk,
        "inspection": inspection.pk,
        "photo": services.add_photo(inspection, "front", jpeg()).pk,
        "batch": ImportBatch.objects.create(file_name="calls.csv", status="failed").pk,
        "wording": wording.pk,
        "event": ConsentEvent.objects.create(
            channel="sms",
            address="+19045550100",
            purpose="quote",
            action="requested",
            source="staff",
        ).pk,
        "suppression": Suppression.objects.create(channel="sms", address="+19045550100").pk,
        "contact": contact.pk,
        "other_contact": Contact.objects.create(first_name="Bo").pk,
        "contact_group": ContactGroup.objects.create(name="Best").pk,
        "tag": contact.tags.get().pk,
        "reply": InboundMessage.objects.create(channel="sms", from_address="+19045550101").pk,
        "lead": Lead.objects.create(phone="+19045550100").pk,
        "alert": Alert.objects.create(kind="test", channel="email", dedupe_key="k").pk,
        "spend": Spend.objects.create(channel="other", amount=1).pk,
        "equipment": machine.pk,
        "attachment": machine.attachments.first().pk,
        "price": Price.objects.create(equipment=machine, unit="day", amount=1).pk,
        "zone": DeliveryZone.objects.create(name="Near").pk,
        "zip": ZipCode.objects.create(zip="32205", state="FL", city="Jacksonville").pk,
        "template": Template.objects.create(
            name="Offer", channel="sms", category="marketing", body="Hi"
        ).pk,
        "campaign": Campaign.objects.create(name="Offer", channel="sms", body="Hi").pk,
        "user": target.pk,
        "user_type": ContentType.objects.get_for_model(target).pk,
        "group": Group.objects.get(name="Staff").pk,
        "email": EmailAddress.objects.create(user=target, email=target.email).pk,
        "authenticator": Authenticator.objects.get(user=target, type="totp").pk,
        "activity": ActivityEvent.objects.create(verb="test").pk,
        "entry": LogEntry.objects.get_for_object(target).first().pk,
        "job": ProcrastinateJob.objects.get().pk,
        "entry_listed": listed.pk,
        "messenger_thread": MessengerThread.objects.create(psid="100200300").pk,
        "secret": Secret.objects.create(name="turnstile_secret", ciphertext=b"x").pk,
    }


def answer(response):
    if response.status_code != 302:
        return str(response.status_code)
    path = urlsplit(response["Location"]).path
    if path in ("/accounts/login/", "/admin/login/"):
        return "login"
    return "again" if path == "/accounts/reauthenticate/" else "302"


@pytest.mark.parametrize("role", ROLES)
def test_who_may_open_what(role, client, sign_in, things):
    user = None if role == "anonymous" else sign_in(role)
    wrong = {}
    for key, (address, expected) in ROWS.items():
        if user is None:
            client.logout()
        else:
            client.force_login(user)  # a fresh session: no row depends on the one before
        got = answer(client.get(address.format(**things)))
        if got != expected[ROLES.index(role)]:
            wrong[key] = f"expected {expected[ROLES.index(role)]}, got {got}"
    assert wrong == {}


@pytest.mark.parametrize("role", ROLES)
def test_a_post_is_refused_wherever_a_get_is(role, client, sign_in, things):
    """A view that asked for permission on GET alone would let the POST through."""
    user = None if role == "anonymous" else sign_in(role)
    wrong = {}
    for key, (address, expected) in ROWS.items():
        if expected[ROLES.index(role)] not in ("403", "404", "login"):
            continue
        if user is None:
            client.logout()
        else:
            client.force_login(user)
        got = answer(client.post(address.format(**things)))
        if got not in ("403", "404", "405", "login"):
            wrong[key] = got
    assert wrong == {}


def test_a_driver_reaches_the_driver_pages_and_no_portal_screen(client, sign_in, things):
    driver = sign_in("Driver")
    wrong = {}
    for key, (address, _) in ROWS.items():
        address = address.format(**things)
        client.force_login(driver)
        if address.startswith("/admin/"):
            for response in (client.get(address, follow=True), client.post(address, follow=True)):
                ended = (response.request["PATH_INFO"], response.status_code)
                if ended != ("/inspect/", 200):  # sent to their own start page
                    wrong[key] = ended
    assert wrong == {}

    expected = {
        "inspections:home": "200",
        "inspections:new": "200",
        "inspections:detail": "404",  # it is someone else's
        "inspections:machine": "404",
        "inspections:save": "405",
        "inspections:photos": "405",
        "inspections:photo": "404",
    }
    client.force_login(driver)
    got = {key: answer(client.get(ROWS[key][0].format(**things))) for key in expected}
    assert got == expected


def test_another_driver_cannot_post_to_an_inspection(client, sign_in, things):
    sign_in("Driver")
    base = f"/inspect/{things['inspection']}"
    for address in (f"{base}/", f"{base}/machine/", f"{base}/save/", f"{base}/photos/"):
        assert client.post(address, {"delete": things["photo"]}).status_code == 404, address
    assert Inspection.objects.get(pk=things["inspection"]).photos.count() == 1
