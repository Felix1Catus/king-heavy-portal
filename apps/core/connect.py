"""Settings > Connect your accounts: a box for every value or key that waits on the owner.

Nothing here is a second store. Company values are the same Settings and Messenger settings rows
the other screens write, checked by the same model rules; keys are the same encrypted provider
keys. A key is never put into the page, and a blank key box keeps the one saved (D-240).
Saving here never changes which providers are live: that is set on the server.
"""

from dataclasses import dataclass
from secrets import token_urlsafe
from zoneinfo import ZoneInfo

from allauth.mfa.models import Authenticator
from django import forms
from django.apps import apps
from django.conf import settings
from django.contrib.postgres.forms import SimpleArrayField
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError
from django.db import models, transaction
from django.http import HttpResponseBadRequest, HttpResponseRedirect
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.generic import TemplateView
from unfold.views import UnfoldModelAdminViewMixin
from unfold.widgets import (
    UnfoldAdminPasswordWidget,
    UnfoldAdminTextareaWidget,
    UnfoldAdminTextInputWidget,
)

from apps.accounts.reauth import require_authenticator

from . import activity, normalize, secrets
from .models import Secret, SiteSettings

Name = Secret.Name

# Consent wording (apps/consent): the box, and the groups it matters to.
QUOTE, TEXTS, EMAILS = "sms_quote", "sms_marketing", "email_marketing"

# How these keys begin. Twilio shows them side by side, and they are easy to swap.
STARTS = {Name.TWILIO_ACCOUNT_SID: "AC", Name.TWILIO_API_KEY_SID: "SK"}


@dataclass(frozen=True)
class Item:
    name: str  # a field of the group's model, or a Secret.Name
    label: str
    help: str = ""
    optional: bool = False

    @property
    def is_key(self):
        return self.name in Name.values


@dataclass(frozen=True)
class Group:
    key: str
    title: str
    model: str
    items: tuple
    steps: tuple
    wording: tuple = (QUOTE, TEXTS, EMAILS)


GROUPS = (
    Group(
        "company",
        "Company",
        "core.SiteSettings",
        (
            Item("legal_name", "Legal company name", "As the company is registered."),
            Item(
                "ein",
                "EIN",
                "NN-NNNNNNN. Kept here for your records only: the portal sends it nowhere. "
                "Twilio and Meta may ask you for it on their own sites.",
                optional=True,
            ),
            Item("postal_address", "Postal address", "Put at the foot of every offer email."),
            Item("office_phone", "Office phone", "The number the website chat shows."),
        ),
        (
            "Use the legal name exactly as it is on your registration and tax papers.",
            "The EIN is on the letter the IRS sent when it assigned the number.",
            "US law requires a postal address in offer emails, so offers are not sent without one.",
        ),
    ),
    Group(
        "email",
        "Email",
        "core.SiteSettings",
        (
            Item(Name.POSTMARK_SERVER_TOKEN, "Postmark server token"),
            Item(
                "email_from_alerts",
                "Sender address for alerts",
                "Lead alerts and replies to visitors come from this mailbox.",
            ),
            Item(
                "email_from_marketing",
                "Sender address for offers",
                "Offer emails are not sent without it.",
            ),
            Item(
                "email_reply_domain",
                "Reply domain",
                "Only if customers' answers should come into the portal.",
                optional=True,
            ),
            Item(
                "alert_extra_emails",
                "Extra addresses for lead alerts",
                "Separate them with commas.",
                optional=True,
            ),
        ),
        (
            "Make an account at postmarkapp.com and create a server.",
            "Copy the token from that server's API Tokens tab.",
            "Add your sending domain in Postmark and have the DNS records it shows published.",
            "For offers, check that the server has a Broadcast message stream.",
            "On both message streams, set the Delivery, Bounce, Spam complaint and Subscription "
            'change webhooks to the first address below, and turn "include raw email" off.',
            "For a reply domain, point its MX record at Postmark's inbound server, as Postmark "
            "shows it.",
        ),
        (EMAILS,),
    ),
    Group(
        "texting",
        "Texting",
        "core.SiteSettings",
        (
            Item(Name.TWILIO_ACCOUNT_SID, "Twilio account SID", "Starts with AC."),
            Item(Name.TWILIO_API_KEY_SID, "Twilio API key SID", "Starts with SK."),
            Item(Name.TWILIO_API_KEY_SECRET, "Twilio API key secret"),
            Item(
                Name.TWILIO_AUTH_TOKEN,
                "Twilio auth token",
                "Proves that replies and delivery reports really come from Twilio.",
            ),
            Item("sms_from_alerts", "Alerts text number"),
            Item("sms_from_marketing", "Offers text number"),
            Item("twilio_service_alerts", "Messaging service for alerts", "Starts with MG."),
            Item("twilio_service_marketing", "Messaging service for offers", "Starts with MG."),
            Item(
                "alert_main_number",
                "Number that receives lead alerts",
                "A US mobile that can get texts. Not one of the two sending numbers.",
            ),
        ),
        (
            "Make an account at twilio.com. The account SID and auth token are on the Console's "
            "first page.",
            "Under API keys and tokens, create an API key. Its secret is shown once, so paste it "
            "here straight away.",
            "Buy the sending numbers, then under Messaging, Services, make one service for alerts "
            "and one for offers and add a number to each.",
            "US carriers require registration before texts are sent: A2P 10DLC for local "
            "numbers, or toll-free verification. It takes a while, so start early.",
            "On both services turn on Advanced Opt-Out, set the STOP, HELP and START wording, "
            "remove YES from the opt-in words (the portal answers YES itself), and set the "
            "incoming message webhook to the address below (POST).",
        ),
        (QUOTE, TEXTS),
    ),
    Group(
        "messenger",
        "Facebook Messenger",
        "messenger.MessengerSettings",
        (
            Item(Name.META_APP_SECRET, "Meta app secret"),
            Item(Name.META_PAGE_TOKEN, "Facebook Page access token"),
            Item(
                Name.META_VERIFY_TOKEN,
                "Webhook verify token",
                "A password you make up. The same one goes into the Meta app.",
            ),
            Item(
                "page_id",
                "Facebook Page ID",
                "If set, messages for any other Page are ignored.",
                optional=True,
            ),
        ),
        (
            "At developers.facebook.com, make an app for Messenger in the business portfolio "
            "that owns your Page.",
            "The app secret is under App settings, Basic.",
            "In the app's Messenger settings, connect your Page and generate its access token, "
            "signed in as an admin of the Page.",
            "Make up a verify token (or use the button below), keep a copy, and save the three "
            "keys here. Then, in the Meta app's webhooks, paste the callback address below and "
            "that copy, and subscribe the Page to: messages, messaging_postbacks, "
            "messaging_referrals, message_echoes, standby, messaging_handovers. Meta's check "
            "only passes once the token is saved here.",
            "In Meta Business Suite, turn off the Page's automated replies (instant reply, away "
            "message, FAQs) and Meta Business Agent, or they answer over the portal and the "
            "portal goes quiet. Under Page settings, Advanced messaging, say that both a bot and "
            "people reply.",
            "Ask for Messenger to be switched to live on the server: until then nothing is sent "
            "to Facebook. While test mode is on, only people marked as testers under Messenger "
            "chats are answered; the test list does not count for Messenger.",
            "Before customers can use it Meta asks for a privacy policy page that names "
            "Messenger, data deletion instructions and, usually, App Review and Business "
            "Verification. Then switch the Meta app to Live.",
        ),
        (QUOTE, TEXTS, EMAILS),
    ),
    Group(
        "website",
        "Website and privacy",
        "core.SiteSettings",
        (
            Item("privacy_url", "Privacy policy address", "The chat links to it."),
            Item("terms_url", "Texting terms address", "The chat and sign-up page link to it."),
            Item(
                "frame_ancestors",
                "Sites that may show the chat",
                "Exact addresses, separated by commas, with and without www, for example "
                "https://www.example.com,https://example.com",
            ),
        ),
        (
            "Publish a privacy policy and texting terms as pages on your website, then paste "
            "their addresses here.",
            "Type your website's address. Until then the chat does not load on it.",
            "These take effect as soon as you save them.",
        ),
    ),
    Group(
        "optional",
        "Optional",
        "core.SiteSettings",
        (
            Item(
                "turnstile_site_key",
                "Turnstile site key",
                "A check that keeps bots out of the chat and sign-up page.",
                optional=True,
            ),
            Item(Name.TURNSTILE_SECRET, "Turnstile secret key", optional=True),
            Item(Name.GOOGLE_ADS_KEY, "Google Ads lead form key", optional=True),
        ),
        (
            "Turnstile: in the Cloudflare dashboard, open Turnstile and add a widget for your "
            "website's and the portal's addresses. It shows both keys. The check starts as soon "
            "as both are saved, so try the chat afterwards.",
            "Google Ads: in a lead form, open the webhook setting, paste the address below, make "
            "up a long random key and save the same key here.",
        ),
    ),
)


def missing_wording():
    """{box key: (label, status)} of the consent wording."""
    wording = apps.get_model("consent.ConsentText")
    found = {}
    for key, label in wording.Key.choices:
        rows = wording.objects.filter(key=key)
        published = rows.filter(published_at__isnull=False).order_by("-version").first()
        if published:
            status = f"version {published.version} is published"
        elif rows.exists():
            status = "written, not published yet"
        else:
            status = "not written yet"
        found[key] = (label, status)
    return found


class GroupForm(forms.ModelForm):
    """One group's boxes. `keys` are the key boxes this person may use."""

    def __init__(self, *args, user, group, keys, **kwargs):
        super().__init__(*args, prefix=group.key, **kwargs)
        self.user, self.group, self.keys = user, group, keys
        # Set once this person is known to be allowed to save what they typed in key boxes.
        self.keys_allowed = False
        self.typed_keys, self.kept = False, []
        for item in group.items:
            if item.name in keys:
                saved = keys[item.name]
                self.fields[item.name] = forms.CharField(
                    label=item.label,
                    required=False,
                    max_length=4000,
                    widget=UnfoldAdminPasswordWidget(
                        attrs={
                            "autocomplete": "new-password",
                            "placeholder": "Leave blank to keep the saved one" if saved else "",
                        }
                    ),
                )
        for item in group.items:
            if item.name in self.fields:
                self.fields[item.name].label = item.label
                self.fields[item.name].help_text = item.help

    @sensitive_variables()
    def clean(self):
        cleaned = super().clean()
        typed = [
            item.name
            for item in self.group.items
            if item.is_key and self.data.get(self.add_prefix(item.name), "").strip()
        ]
        self.typed_keys = bool(typed)
        if typed:  # the same two safeguards as Provider keys
            if not self.user.has_perm("accounts.manage_secrets"):
                raise ValidationError("You may not save keys. Nothing was saved.")
            require_authenticator(self.user)
            self.keys_allowed = True
        for name, start in STARTS.items():
            if cleaned.get(name) and not cleaned[name].startswith(start):
                self.add_error(name, f"This one starts with {start}. Check which value you copied.")
        if public := cleaned.get("turnstile_site_key"):
            private = cleaned.get(Name.TURNSTILE_SECRET) or secrets.get(Name.TURNSTILE_SECRET)
            if public == private:
                self.add_error(
                    "turnstile_site_key",
                    "This is the secret key. The site key is the other one Cloudflare shows, "
                    "and it is the only one that may be public.",
                )
        return cleaned

    def _update_errors(self, errors):
        """The model checks the whole row: what is wrong in another group must not stop this one."""
        if hasattr(errors, "error_dict"):
            errors = ValidationError(
                {
                    name: found
                    for name, found in errors.error_dict.items()
                    if name in self.fields or name == NON_FIELD_ERRORS
                }
            )
        super()._update_errors(errors)


class Addresses(SimpleArrayField):
    """Email addresses separated by commas, naming the one that is wrong."""

    def to_python(self, value):
        found = [part.strip() for part in str(value or "").split(",") if part.strip()]
        for part in found:
            if not normalize.email(part):
                raise ValidationError(
                    '"%(part)s" is not an email address. Separate addresses with commas.',
                    params={"part": part},
                )
        return found


def _box(db_field, **kwargs):
    if isinstance(db_field, models.URLField):
        kwargs["assume_scheme"] = "https"  # an address typed without one
    long = isinstance(db_field, models.TextField)
    widget = UnfoldAdminTextareaWidget if long else UnfoldAdminTextInputWidget
    kwargs["widget"] = widget(attrs={"autocomplete": "off", **({"rows": 3} if long else {})})
    if db_field.name == "alert_extra_emails":
        kwargs["form_class"] = Addresses
    return db_field.formfield(**kwargs)


@method_decorator(sensitive_post_parameters(), name="dispatch")
class ConnectView(UnfoldModelAdminViewMixin, TemplateView):
    title = "Connect your accounts"
    permission_required = ()
    template_name = "admin/core/connect.html"
    own_menu_entry = True  # the trail does not go through Company settings

    def has_permission(self):
        return self.may_save_settings() or self.may_save_keys()

    def may_save_settings(self):
        return self.request.user.has_perm("accounts.manage_settings")

    def may_save_keys(self):
        return self.request.user.has_perm("accounts.manage_secrets")

    def has_app(self):
        return Authenticator.objects.filter(
            user=self.request.user, type=Authenticator.Type.TOTP
        ).exists()

    def form(self, group, saved, data=None):
        model = apps.get_model(group.model)
        fields = [i.name for i in group.items if not i.is_key] if self.may_save_settings() else []
        keys = {}
        if self.may_save_keys() and self.has_app():
            keys = {i.name: i.name in saved for i in group.items if i.is_key}
        form_class = forms.modelform_factory(
            model, form=GroupForm, fields=fields, formfield_callback=_box
        )
        return form_class(
            data, instance=model.load(), user=self.request.user, group=group, keys=keys
        )

    @sensitive_variables()
    def post(self, request, *args, **kwargs):
        group = next((g for g in GROUPS if g.key == request.POST.get("group")), None)
        if group is None:
            return HttpResponseBadRequest("Unknown group")
        model = apps.get_model(group.model)
        row = model.load()
        before = {i.name: getattr(row, i.name) for i in group.items if not i.is_key}
        form = self.form(group, _saved(), request.POST)
        if not form.is_valid():
            # Some keys are shown only once by their provider: a fault in another box must not
            # lose them.
            if form.keys_allowed:
                form.kept = self.save_keys(form)
            return self.render_to_response(self.get_context_data(bound=form))
        self.save(form, before)
        url = reverse("admin:core_sitesettings_connect")
        return HttpResponseRedirect(f"{url}?saved={group.key}#{group.key}")

    @sensitive_variables()
    @transaction.atomic
    def save(self, form, before):
        row = form.instance
        # Only what differs is written, so this page can never write another setting back.
        changed = [n for n in before if n in form.fields and getattr(row, n) != before[n]]
        if changed:
            row.save(update_fields=changed)
            activity.log("settings.changed", request=self.request, obj=row, fields=changed)
        self.save_keys(form)

    @sensitive_variables()
    @transaction.atomic
    def save_keys(self, form):
        """Save the key boxes that hold a good value. Returns their labels."""
        kept = []
        for name in form.keys:
            value = form.cleaned_data.get(name)
            if not value:
                continue  # blank keeps what is saved
            secret, _ = Secret.objects.update_or_create(
                name=name,
                defaults={"ciphertext": secrets.encrypt(value), "updated_by": self.request.user},
            )
            activity.log("secret.set", request=self.request, obj=secret, name=name)
            kept.append(Name(name).label)
        return kept

    def get_context_data(self, bound=None, **kwargs):
        saved = _saved()
        rows = {"core.SiteSettings": SiteSettings.load()}
        rows["messenger.MessengerSettings"] = apps.get_model("messenger.MessengerSettings").load()
        wording = missing_wording()
        zone = ZoneInfo(rows["core.SiteSettings"].business_tz)
        may_read_wording = self.request.user.has_perm("consent.view_consenttext")
        groups, missing = [], []
        for group in GROUPS:
            form = bound if bound and bound.group == group else self.form(group, saved)
            items = []
            for item in group.items:
                if item.is_key:
                    secret = saved.get(item.name)
                    there = secret is not None
                    note = _when(secret, zone) if secret else ""
                else:
                    there = bool(getattr(rows[group.model], item.name))
                    note = _note(item, rows[group.model])
                if there:
                    state = "saved"
                else:
                    state = "optional" if item.optional else "missing"
                if state == "missing":
                    missing.append((group, item))
                items.append(
                    {
                        "item": item,
                        "state": state,
                        "note": note,
                        "field": form[item.name] if item.name in form.fields else None,
                    }
                )
            groups.append(
                {
                    "group": group,
                    "form": form,
                    "items": items,
                    "wording": [wording[key] for key in group.wording],
                    "just_saved": not bound and self.request.GET.get("saved") == group.key,
                }
            )
        base = settings.PUBLIC_BASE_URL
        host = base.partition("://")[2]
        return super().get_context_data(
            groups=groups,
            missing=missing,
            may_read_wording=may_read_wording,
            may_save_keys=self.may_save_keys(),
            may_save_settings=self.may_save_settings(),
            has_app=self.has_app(),
            # Made for this page view and kept nowhere: only what is typed and saved counts.
            suggested_token=token_urlsafe(32),
            addresses={
                "texting": [("Twilio incoming message webhook", base + reverse("twilio_inbound"))],
                "email": [
                    (
                        "Postmark delivery, bounce, spam and subscription webhooks",
                        f"https://USER:PASSWORD@{host}{reverse('postmark_tracking')}",
                    ),
                    (
                        "Postmark inbound webhook",
                        f"https://USER:PASSWORD@{host}{reverse('postmark_inbound')}",
                    ),
                ],
                "messenger": [
                    ("Meta webhook callback address", base + reverse("messenger:webhook"))
                ],
                "optional": [
                    ("Google Ads webhook address", base + reverse("hooks:google_ads_lead_form"))
                ],
            },
            server=_server(),
            **kwargs,
        )


def _saved():
    """{name: row} of the keys saved. The stored key itself is not read."""
    rows = Secret.objects.defer("ciphertext").select_related("updated_by")
    return {row.name: row for row in rows}


def _when(secret, zone):
    when = timezone.localtime(secret.updated_at, zone).strftime("%Y-%m-%d %H:%M %Z")
    return f"on {when} by {secret.updated_by or 'someone since removed'}"


def _note(item, row):
    if item.name == "alert_main_number" and row.alert_main_number:
        if not row.alert_main_number_tested_at:
            return "no test text sent to it yet"
    return ""


def _server():
    """What is set on the server and not on this page."""
    providers = (
        ("Email", settings.PROVIDER_EMAIL),
        ("Texts", settings.PROVIDER_SMS),
        ("Messenger", settings.PROVIDER_MESSENGER),
    )
    return {
        "providers": [(name, value == "live") for name, value in providers],
        "test_mode": settings.FORCE_TEST_MODE or SiteSettings.load().test_mode,
        "postmark_password": bool(settings.ANYMAIL.get("WEBHOOK_SECRET")),
        "error_mail": bool(settings.ADMINS),
        "address": settings.PUBLIC_BASE_URL,
    }
