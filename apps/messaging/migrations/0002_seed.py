"""The templates the portal sends. Draft wording until the lawyer has approved it (errand X5)."""

from django.db import migrations

WHO = "King Heavy Equipment"
# system_key, name, channel, category, subject, body
TEMPLATES = (
    (
        "lead_alert_sms",
        "New lead alert (text)",
        "sms",
        "staff",
        "",
        "New lead: {name|no name}, {phone|no phone}, {machine|machine not chosen}, "
        "from {start|no date}. {lead_link}",
    ),
    (
        "lead_alert_email",
        "New lead alert (email)",
        "email",
        "staff",
        "New lead: {name|no name}, {machine|machine not chosen}",
        "A new lead came in.\n\n"
        "Name: {name|not given}\n"
        "Phone: {phone|not given}\n"
        "Machine: {machine|not chosen}\n"
        "Attachments: {attachments|none}\n"
        "Operator: {operator|not said}\n"
        "Delivery or pickup: {delivery|not said}\n"
        "ZIP: {zip|not given}\n"
        "From: {start|not given}\n"
        "To: {end|not given}\n\n"
        "{lead_link}",
    ),
    (
        "sms_confirm",
        "Offers: reply YES",
        "sms",
        "confirmation",
        "",
        f"{WHO}: Reply YES to get offers, up to 4 msgs/mo. Msg & data rates may apply. "
        "Reply HELP for help, STOP to cancel.",
    ),
    (
        "sms_signed_up",
        "Offers: signed up",
        "sms",
        "confirmation",
        "",
        f"{WHO}: You're signed up for offers. Reply STOP to cancel.",
    ),
    (
        "stop_ack",
        "Opt-out acknowledgement",
        "sms",
        "confirmation",
        "",
        f"{WHO}: You're unsubscribed and will get no more texts.",
    ),
    (
        "email_confirm",
        "Offers: confirm email",
        "email",
        "confirmation",
        f"Please confirm: offers from {WHO}",
        f"You asked for news and offers from {WHO}. Please confirm your email address. "
        "If you did not ask, ignore this email and you will get nothing more.",
    ),
    (
        "visitor_quote",
        "Quote request received",
        "sms",
        "visitor",
        "",
        f"{WHO}: thanks {{first_name|there}}, we got your quote request and will be in touch. "
        "Reply STOP to cancel, HELP for help.",
    ),
)


def seed(apps, schema_editor):
    templates = apps.get_model("messaging", "Template").objects.using(schema_editor.connection.alias)
    for key, name, channel, category, subject, body in TEMPLATES:
        templates.get_or_create(
            system_key=key,
            defaults={
                "name": name,
                "channel": channel,
                "category": category,
                "subject": subject,
                "body": body,
            },
        )


class Migration(migrations.Migration):
    dependencies = [("messaging", "0001_initial")]

    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
