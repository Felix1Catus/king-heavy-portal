"""The home page, the sidebar and the trail above each page, per role."""

import re

import pytest
from django.contrib import admin
from django.urls import reverse

from apps.contacts.models import Contact

ROLES = ("owner", "Admin", "Manager", "Staff")
HOME = "/admin/"

CAMPAIGNS = [
    "Campaigns",
    "Replies",
    "Contacts",
    "Import contacts",
    "Import from Towbook",
    "Past imports",
    "Groups",
    "Message templates",
    "Do not contact",
    "Offers sign-up page",
]
RECORDS = ["Tags", "Consent history", "Consent wording"]
LEADS = ["Leads", "Team alerts"]
MONEY = ["Leads", "Money", "Spend", "Team alerts"]
CATALOG = ["Machines", "Attachments", "Prices", "Delivery zones", "ZIP codes"]
MESSENGER = ["Messenger chats", "Messenger settings"]
ADMIN_SETTINGS = [
    "Connect your accounts",
    "Company settings",
    "People",
    "Roles",
    "Test addresses",
    "Provider keys",
]
ADMIN_TECHNICAL = ["Activity log", "Change history", "Background jobs"]

BOTH = {"SMS & email campaigns": CAMPAIGNS, "Consent & records": RECORDS}
EDITOR = "Chat editor"
RETURNS = ["New return inspection", "Return inspections"]
REGISTERS = ["Machine register", "Attachment register"]
SIDEBAR = {
    "owner": {
        "Web chat": [*MONEY, EDITOR, *CATALOG, *MESSENGER],
        **BOTH,
        "Equipment returns": [*RETURNS, *REGISTERS],
        "Settings": [*ADMIN_SETTINGS[:5], "Test mode", "Provider keys"],
        "Advanced": ["Sign-in addresses", "Authenticator apps", *ADMIN_TECHNICAL],
    },
    "Admin": {
        "Web chat": [*MONEY, EDITOR, *CATALOG, *MESSENGER],
        **BOTH,
        "Equipment returns": [*RETURNS, *REGISTERS],
        "Settings": ADMIN_SETTINGS,
        "Advanced": ADMIN_TECHNICAL,
    },
    "Manager": {
        "Web chat": [*MONEY, EDITOR, "Messenger chats"],
        **BOTH,
        "Equipment returns": RETURNS,
    },
    "Staff": {
        "Web chat": [*LEADS, "Messenger chats"],
        "SMS & email campaigns": ["Replies", "Contacts", "Groups"],
        "Equipment returns": RETURNS,
    },
}
# The home page's links: (web chat, campaigns, equipment returns, setup)
HOME_RETURNS = [*RETURNS, "Machine register"]
CAMPAIGN_CARDS = [
    "Campaigns",
    "Replies",
    "Contacts",
    "Groups",
    "Message templates",
    "Offers sign-up page",
]
HOME_LINKS = {
    "owner": (
        ["Leads", "Money", "Website chat", EDITOR, "Machines", "Prices", "Delivery zones"],
        [*CAMPAIGN_CARDS],
        HOME_RETURNS,
        [*ADMIN_SETTINGS[:5], "Test mode", "Provider keys"],
    ),
    "Admin": (
        ["Leads", "Money", "Website chat", EDITOR, "Machines", "Prices", "Delivery zones"],
        [*CAMPAIGN_CARDS],
        HOME_RETURNS,
        ADMIN_SETTINGS,
    ),
    "Manager": (
        ["Leads", "Money", "Website chat", EDITOR],
        [*CAMPAIGN_CARDS],
        RETURNS,
        [],
    ),
    "Staff": (["Leads", "Website chat"], ["Replies", "Contacts", "Groups"], RETURNS, []),
}


def sidebar(response):
    return {
        group.get("title", ""): [item["title"] for item in group["items"]]
        for group in response.context["sidebar_navigation"]
        if group["items"]
    }


def links(response):
    return [item for group in response.context["sidebar_navigation"] for item in group["items"]]


@pytest.mark.parametrize("role", ROLES)
def test_the_sidebar(role, client, sign_in):
    sign_in(role)
    assert sidebar(client.get(HOME)) == {"": ["Home"], **SIDEBAR[role]}


@pytest.mark.parametrize("role", ROLES)
def test_the_home_page(role, client, sign_in):
    sign_in(role)
    response = client.get(HOME)
    home = response.context["home"]
    web_chat, campaigns, returns = home["sections"]
    got = tuple(
        [link["title"] for link in part]
        for part in (web_chat["actions"], campaigns["actions"], returns["actions"], home["setup"])
    )
    assert got == HOME_LINKS[role]
    page = response.content.decode()
    assert "Website chat" in page
    assert ("Chat editor" in page) == (role != "Staff")
    assert page.count("<em>Coming soon</em>") == 0
    assert ('id="settings-title"' in page) == bool(HOME_LINKS[role][3])


@pytest.mark.parametrize("role", ROLES)
def test_every_screen_a_person_may_open_is_in_the_sidebar(role, client, sign_in, rf):
    """What Django's own list of models would offer: nothing may be lost from it."""
    user = sign_in(role)
    response = client.get(HOME)
    offered = {item["link"] for item in links(response)}
    request = rf.get(HOME)
    request.user = user
    for app in admin.site.get_app_list(request):
        for model in app["models"]:
            assert model["admin_url"] in offered, model["name"]
    for link in offered:
        assert client.get(link, follow=True).status_code == 200, link


@pytest.mark.parametrize(
    ("contacts", "role", "title"),
    [
        (0, "Manager", "Start here: import your contacts"),
        (0, "Staff", "No contacts yet"),
        (1, "Manager", "Find a customer"),
    ],
)
def test_the_first_thing_to_do(contacts, role, title, client, sign_in):
    for _ in range(contacts):
        Contact.objects.create(first_name="Ann")
    sign_in(role)
    assert client.get(HOME).context["home"]["start"]["title"] == title


def trail(response):
    found = re.search(r'<h1 class="portal-trail[^>]*>(.*?)</h1>', response.content.decode(), re.S)
    parts = re.findall(r"<(?:a href=\"[^\"]*\"|span)>(.*?)</(?:a|span)>", found[1])
    return [part.replace("&amp;", "&") for part in parts]


def test_the_trail_names_the_section(client, sign_in):
    ann = Contact.objects.create(first_name="Ann")
    sign_in("owner")
    campaigns = ["Home", "SMS & email campaigns"]
    for name, args, expected in [
        ("index", (), ["Home"]),
        ("contacts_contact_changelist", (), [*campaigns, "Contacts"]),
        ("contacts_contact_add", (), [*campaigns, "Contacts", "Add"]),
        ("contacts_contact_change", (ann.pk,), [*campaigns, "Contacts", "Ann"]),
        ("imports_importbatch_add", (), [*campaigns, "Past imports", "Import contacts"]),
        ("imports_importbatch_towbook", (), [*campaigns, "Past imports", "Import from Towbook"]),
        ("catalog_price_changelist", (), ["Home", "Web chat", "Prices"]),
        ("procrastinate_procrastinatejob_changelist", (), ["Home", "Settings", "Background jobs"]),
        ("core_sitesettings_test_mode", (), ["Home", "Settings", "Company settings", "Test mode"]),
        ("password_change", (), ["Home", "Password change"]),
        ("contacts_contact_history", (ann.pk,), [*campaigns, "Contacts", "Ann", "History"]),
        ("contacts_contact_delete", (ann.pk,), [*campaigns, "Contacts", "Ann", "Delete"]),
        ("contacts_contact_export", (), [*campaigns, "Contacts", "Export"]),
        ("core_sitesettings_change", (1,), ["Home", "Settings", "Company settings"]),
        (
            "core_sitesettings_connect",
            (),
            ["Home", "Settings", "Connect your accounts"],
        ),
        ("consent_suppression_changelist", (), [*campaigns, "Do not contact"]),
        ("core_testaddress_changelist", (), ["Home", "Settings", "Test addresses"]),
        ("contacts_group_changelist", (), [*campaigns, "Groups"]),
        (
            "inspections_inspection_changelist",
            (),
            ["Home", "Equipment returns", "Return inspections"],
        ),
        ("inspections_unit_add", (), ["Home", "Equipment returns", "Machine register", "Add"]),
    ]:
        assert trail(client.get(reverse(f"admin:{name}", args=args))) == expected, name


def test_the_entry_of_the_page_shown_is_the_only_one_marked(client, sign_in):
    sign_in("owner")
    for name, title in [
        ("index", "Home"),
        ("imports_importbatch_add", "Import contacts"),
        ("imports_importbatch_towbook", "Import from Towbook"),
        ("imports_importbatch_changelist", "Past imports"),
        ("core_sitesettings_test_mode", "Test mode"),
        ("core_sitesettings_connect", "Connect your accounts"),
    ]:
        marked = [i["title"] for i in links(client.get(reverse(f"admin:{name}"))) if i["active"]]
        assert marked == [title]


@pytest.mark.parametrize("contacts", [0, 1])
def test_the_import_is_offered_once(contacts, client, sign_in):
    for _ in range(contacts):
        Contact.objects.create(first_name="Ann")
    sign_in("Manager")
    home = client.get(HOME).context["home"]
    offered = [home["start"].get("link")] + [a["link"] for a in home["sections"][1]["actions"]]
    assert offered.count("/admin/imports/importbatch/add/") == 1


def test_a_refused_page_and_a_missing_one_lead_back(client, sign_in):
    sign_in("Staff")
    for url, status in [("/admin/core/secret/", 403), ("/nothing-here/", 404)]:
        response = client.get(url)
        assert response.status_code == status
        assert 'href="/admin/">Back to the portal</a>' in response.content.decode()
