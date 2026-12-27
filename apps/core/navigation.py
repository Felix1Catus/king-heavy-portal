"""How the signed-in portal is arranged: the sidebar, the home page and the trail above each page.

Web chat, campaigns and equipment returns, then settings. Every screen belongs to one of them, and
each link shows only to someone whose model admin would let them open it. The sidebar keeps what is
used less in closed groups.
"""

from django.apps import apps
from django.conf import settings
from django.contrib import admin
from django.urls import reverse

WEB_CHAT, CAMPAIGNS, SETTINGS = "web-chat", "campaigns", "settings"
RETURNS = "returns"
SECTIONS = {
    WEB_CHAT: "Web chat",
    CAMPAIGNS: "SMS & email campaigns",
    RETURNS: "Equipment returns",
    SETTINGS: "Settings",
}

# Which section each model's screens belong to. A model not named here is under Settings.
CAMPAIGN_APPS = {"contacts", "taggit", "imports", "consent", "messaging"}
WEB_CHAT_APPS = {"catalog", "leads", "messenger"}


def section_of(opts):
    if opts.app_label == "inspections":
        return RETURNS
    if opts.app_label in CAMPAIGN_APPS:
        return CAMPAIGNS
    return WEB_CHAT if opts.app_label in WEB_CHAT_APPS else SETTINGS


def _can(request, label, what="view"):
    model_admin = admin.site.get_model_admin(apps.get_model(label))
    if not model_admin.has_module_permission(request):
        return False
    if what == "add":
        return model_admin.has_add_permission(request)
    return model_admin.has_view_permission(request) or model_admin.has_change_permission(request)


def _screen(request, title, icon, label, hint="", page="changelist"):
    """One link to a model's list or add page, or None for whoever may not open it."""
    if not _can(request, label, "add" if page == "add" else "view"):
        return None
    app_label, model = label.lower().split(".")
    link = reverse(f"admin:{app_label}_{model}_{page}")
    return {"title": title, "icon": icon, "link": link, "hint": hint}


def _test_mode(request):
    if not request.user.has_perm("accounts.disable_test_mode"):
        return None
    return {
        "title": "Test mode",
        "icon": "science",
        "link": reverse("admin:core_sitesettings_test_mode"),
        "hint": "Send to the test list only",
    }


def _connect(request, hint=""):
    """The one page with a box for everything that waits on the owner (apps/core/connect.py)."""
    if not (
        request.user.has_perm("accounts.manage_settings")
        or request.user.has_perm("accounts.manage_secrets")
    ):
        return None
    link = reverse("admin:core_sitesettings_connect")
    return {"title": "Connect your accounts", "icon": "cable", "link": link, "hint": hint}


def _money(request):
    """Spend against money back, for whoever may see what was spent."""
    if not _can(request, "leads.Spend"):
        return None
    return {
        "title": "Money",
        "icon": "monitoring",
        "link": reverse("admin:leads_spend_money"),
        "hint": "Spend, rentals and which leads converted",
    }


def _chat_editor(request, hint=""):
    """The flow editor, for whoever may publish the chat (apps/flows)."""
    if not request.user.has_perm("accounts.publish_flow"):
        return None
    flow = apps.get_model("flows.Flow").objects.filter(key="chat").only("pk").first()
    if flow is None:
        return None
    link = reverse("flows:edit", args=[flow.pk])
    return {"title": "Chat editor", "icon": "account_tree", "link": link, "hint": hint}


def _web_chat(request):
    return [
        _screen(request, "Leads", "person_add", "leads.Lead"),
        _money(request),
        _screen(request, "Spend", "payments", "leads.Spend"),
        _screen(request, "Team alerts", "notifications", "leads.Alert"),
        _chat_editor(request),
        _screen(request, "Machines", "front_loader", "catalog.Equipment"),
        _screen(request, "Attachments", "construction", "catalog.Attachment"),
        _screen(request, "Prices", "sell", "catalog.Price"),
        _screen(request, "Delivery zones", "local_shipping", "catalog.DeliveryZone"),
        _screen(request, "ZIP codes", "pin_drop", "catalog.ZipCode"),
        _screen(request, "Messenger chats", "chat_bubble", "messenger.MessengerThread"),
        _screen(request, "Messenger settings", "forum", "messenger.MessengerSettings"),
    ]


def _campaigns(request):
    return [
        _screen(request, "Campaigns", "send", "messaging.Campaign"),
        _screen(request, "Replies", "forum", "messaging.InboundMessage"),
        _screen(request, "Contacts", "contacts", "contacts.Contact"),
        _screen(request, "Import contacts", "upload_file", "imports.ImportBatch", page="add"),
        _screen(
            request, "Import from Towbook", "cloud_download", "imports.ImportBatch", page="towbook"
        ),
        _screen(request, "Past imports", "history", "imports.ImportBatch"),
        _screen(request, "Groups", "groups", "contacts.Group"),
        _screen(request, "Message templates", "description", "messaging.Template"),
        _screen(request, "Do not contact", "block", "consent.Suppression"),
        _signup_page(request),
    ]


def _signup_page(request, hint=""):
    """The public page where people ask for offers: its address goes on a QR code or in an email."""
    if not _can(request, "messaging.Campaign"):
        return None
    return {
        "title": "Offers sign-up page",
        "icon": "qr_code_2",
        "link": reverse("offers"),
        "hint": hint,
    }


def _new_inspection(request, hint=""):
    """The driver's own form, which is not an admin screen."""
    if not request.user.has_perm("inspections.add_inspection"):
        return None
    link = reverse("inspections:new")
    return {"title": "New return inspection", "icon": "fact_check", "link": link, "hint": hint}


def _returns(request):
    return [
        _new_inspection(request),
        _screen(request, "Return inspections", "assignment_return", "inspections.Inspection"),
        _screen(request, "Machine register", "tag", "inspections.Unit"),
        _screen(request, "Attachment register", "hardware", "inspections.AttachmentUnit"),
    ]


def _records(request):
    """Looked at now and then."""
    return [
        _screen(request, "Tags", "label", "taggit.Tag"),
        _screen(request, "Consent history", "fact_check", "consent.ConsentEvent"),
        _screen(request, "Consent wording", "gavel", "consent.ConsentText"),
    ]


def _setup(request):
    """The everyday settings, on the home page too."""
    return [
        _connect(request),
        _screen(request, "Company settings", "business", "core.SiteSettings"),
        _screen(request, "People", "person", "accounts.User"),
        _screen(request, "Roles", "badge", "auth.Group"),
        _screen(request, "Test addresses", "mark_email_read", "core.TestAddress"),
        _test_mode(request),
        _screen(request, "Provider keys", "key", "core.Secret"),
    ]


def _technical(request):
    return [
        _screen(request, "Sign-in addresses", "alternate_email", "account.EmailAddress"),
        _screen(request, "Authenticator apps", "phonelink_lock", "mfa.Authenticator"),
        _screen(request, "Activity log", "list_alt", "core.ActivityEvent"),
        _screen(request, "Change history", "manage_history", "auditlog.LogEntry"),
        _screen(request, "Background jobs", "settings_suggest", "procrastinate.ProcrastinateJob"),
    ]


def _group(title, items, closed=False):
    """A sidebar group of what this person may open. A closed one opens on its own pages."""
    items = [item for item in items if item]
    return {"title": title, "separator": True, "collapsible": closed, "items": items}


def sidebar(request):
    """UNFOLD["SIDEBAR"]["navigation"]. A group with nothing in it is not drawn."""
    home = reverse("admin:index")
    groups = [
        {"items": [{"title": "Home", "icon": "home", "link": home}]},
        _group(SECTIONS[WEB_CHAT], _web_chat(request)),
        _group(SECTIONS[CAMPAIGNS], _campaigns(request)),
        _group(SECTIONS[RETURNS], _returns(request)),
        _group("Consent & records", _records(request), closed=True),
        _group(SECTIONS[SETTINGS], _setup(request), closed=True),
        _group("Advanced", _technical(request), closed=True),
    ]
    # Exactly one entry is marked: the longest address the page is under. Unfold's own guess would
    # mark "Past imports" on the upload page, and "Company settings" on the test mode page.
    items = [item for group in groups for item in group["items"]]
    under = [
        item["link"]
        for item in items
        if (request.path == item["link"] or item["link"] != home != request.path)
        and request.path.startswith(item["link"])
    ]
    current = max(under, key=len, default=None)
    for item in items:
        item["active"] = item["link"] == current
    return groups


def _uncontacted(request):
    """How many leads still wait for a first contact, or None for whoever may not see them."""
    if not _can(request, "leads.Lead"):
        return None
    lead = apps.get_model("leads.Lead")
    return lead.objects.filter(lead.uncontacted()).count()


def _website_chat(request):
    """The chat's practice page, for whoever works its leads."""
    if not _can(request, "leads.Lead"):
        return None
    return {
        "title": "Website chat",
        "icon": "chat",
        "link": reverse("chat:test"),
        "hint": "Live: try it on a practice page",
    }


def _failed_alerts(request):
    """A warning when the team was not told of something, or None."""
    if not _can(request, "leads.Alert"):
        return None
    failed = apps.get_model("leads.Alert").recent_failures()
    count = failed.count()
    if not count:
        return None
    what = "1 alert to the team" if count == 1 else f"{count} alerts to the team"
    return {
        "title": f"{what} failed in the last week",
        "text": "Somebody may not have heard of a lead. Check the Leads tab, then see why.",
        "action": "See why",
        "link": reverse("admin:leads_alert_changelist") + "?status__exact=failed",
    }


def _start_here(request, waiting):
    """What to do first, on the home page. A waiting customer comes before everything else."""
    if waiting:
        leads = "1 lead is" if waiting == 1 else f"{waiting} leads are"
        return {
            "title": f"{leads} not contacted yet",
            "text": "Call or email them now. The longer they wait, the less likely they rent.",
            "action": "Open leads",
            "link": reverse("admin:leads_lead_changelist") + "?contacted=no",
        }
    if _can(request, "messaging.InboundMessage"):
        replies = apps.get_model("messaging.InboundMessage").objects.waiting().count()
        if replies:
            what = "1 reply is" if replies == 1 else f"{replies} replies are"
            return {
                "title": f"{what} waiting for an answer",
                "text": "Somebody wrote back. Answer while they are still interested.",
                "action": "Read replies",
                "link": reverse("admin:messaging_inboundmessage_changelist") + "?todo=answer",
            }
    if not _can(request, "contacts.Contact"):
        return None
    contacts = apps.get_model("contacts.Contact").objects.filter(merged_into=None)
    if contacts.exists():
        return {
            "title": "Find a customer",
            "text": "Search the contacts by name, company, phone or email.",
            "action": "Open contacts",
            "link": reverse("admin:contacts_contact_changelist"),
        }
    if _can(request, "imports.ImportBatch", "add"):
        return {
            "title": "Start here: import your contacts",
            "text": "There are no contacts yet. Upload a Towbook export or another spreadsheet.",
            "action": "Import contacts",
            "link": reverse("admin:imports_importbatch_add"),
        }
    return {
        "title": "No contacts yet",
        "text": "A manager or an admin imports them. They will appear under Contacts.",
    }


def _gaps(request):
    """What still has to be set before a customer can reach the team, for whoever can set it."""
    if not _can(request, "core.SiteSettings"):
        return []
    row = apps.get_model("core.SiteSettings").load()
    gaps = []
    if settings.PROVIDER_EMAIL != "live":
        gaps.append("Nobody is emailed: no real email provider is on. Watch the Leads tab.")
    elif not (row.email_from_alerts and _has_key("postmark_server_token")):
        gaps.append("Nobody is emailed: save the Postmark key and the alerts sender email.")
    if row.test_mode or settings.FORCE_TEST_MODE:
        TestAddress = apps.get_model("core.TestAddress")
        users = (
            apps.get_model("accounts.User")
            .objects.filter(is_active=True, is_staff=True)
            .order_by("email")
        )
        extra = row.alert_extra_emails or []
        missed = [
            address
            for address in [*users.values_list("email", flat=True), *extra]
            if not TestAddress.has("email", address.casefold())
        ]
        if missed:
            gaps.append(
                "Test mode is on, so these get no alert until they are added to the test "
                f"addresses: {', '.join(missed)}."
            )
    if not (row.alert_main_number and row.alert_main_number_tested_at):
        gaps.append("No alert text is sent: set the main number and send the test alert.")
    if not row.office_phone:
        gaps.append("The chat shows no phone number: add the office phone.")
    if not row.frame_ancestors:
        gaps.append("The chat will not load on the website: add it to the sites that may show it.")
    if not row.privacy_url:
        gaps.append("Add the privacy policy address, which the chat links to.")
    from apps.consent import signup  # it needs the apps loaded

    for channel, needed in signup.missing().items():
        what = "texts" if channel == "sms" else "emails"
        gaps.append(f"Nobody can sign up for offer {what} yet: {'; '.join(needed)}.")
    return gaps


def _has_key(name):
    return apps.get_model("core.Secret").objects.filter(name=name).exists()


def home(request):
    waiting = _uncontacted(request)
    start = _start_here(request, waiting)
    leads = f"{waiting} not contacted yet" if waiting else "Everyone has been contacted"
    web_chat = [
        _screen(request, "Leads", "person_add", "leads.Lead", leads),
        _money(request),
        _website_chat(request),
        _chat_editor(request, "Change what the chat asks and answers"),
        _screen(
            request, "Machines", "front_loader", "catalog.Equipment", "What the chat will offer"
        ),
        _screen(request, "Prices", "sell", "catalog.Price", "Rates for machines and attachments"),
        _screen(
            request,
            "Delivery zones",
            "local_shipping",
            "catalog.DeliveryZone",
            "Delivery fees by area",
        ),
    ]
    campaigns = [
        _screen(
            request, "Campaigns", "send", "messaging.Campaign", "Send a text or an email offer"
        ),
        _screen(request, "Replies", "forum", "messaging.InboundMessage", "What people wrote back"),
        _screen(request, "Contacts", "contacts", "contacts.Contact", "Everyone we know"),
        _screen(
            request,
            "Import contacts",
            "upload_file",
            "imports.ImportBatch",
            "From Towbook or a spreadsheet",
            page="add",
        ),
        _screen(
            request, "Groups", "groups", "contacts.Group", "Lists of contacts to send to later"
        ),
        _screen(
            request,
            "Message templates",
            "description",
            "messaging.Template",
            "The wording of texts and emails",
        ),
        _signup_page(request, "Put its address on a counter QR code"),
    ]
    returns = [
        _new_inspection(request, "For the driver, on a phone"),
        _screen(
            request,
            "Return inspections",
            "assignment_return",
            "inspections.Inspection",
            "What drivers reported",
        ),
        _screen(
            request, "Machine register", "tag", "inspections.Unit", "Sticker and serial numbers"
        ),
    ]
    # Not offered twice: the banner above the cards may already lead there.
    banner = start and start.get("link")
    campaigns = [item for item in campaigns if item and item["link"] != banner]
    web_chat = [item for item in web_chat if item]
    return {
        "start": start,
        "failed_alerts": _failed_alerts(request),
        "gaps": _gaps(request),
        "connect": _connect(request),
        "sections": [
            {
                "key": WEB_CHAT,
                "title": SECTIONS[WEB_CHAT],
                "icon": "forum",
                "purpose": "Answer visitors on the website and collect new leads.",
                "actions": web_chat,
                "coming": [],
            },
            {
                "key": CAMPAIGNS,
                "title": SECTIONS[CAMPAIGNS],
                "icon": "campaign",
                "purpose": "Keep the contact list and write to customers who agreed to it.",
                "actions": campaigns,
                "coming": [],
            },
            {
                "key": RETURNS,
                "title": SECTIONS[RETURNS],
                "icon": "front_loader",
                "purpose": "Record the condition of each machine that comes back.",
                "actions": [item for item in returns if item],
                "coming": [],
            },
        ],
        "setup": [item for item in _setup(request) if item],  # no technical ones
    }


def dashboard(request, context):
    """UNFOLD["DASHBOARD_CALLBACK"]."""
    context["home"] = home(request)
    return context
