"""The alert email also says the customer's email, the job notes and where the lead came from."""

from django.db import migrations

OLD_END = "To: {end|not given}\n\n{lead_link}"
NEW_END = (
    "To: {end|not given}\n"
    "Email: {email|not given}\n"
    "Notes: {notes|none}\n"
    "Came from: {source}\n\n"
    "{lead_link}"
)


def add(apps, schema_editor):
    templates = apps.get_model("messaging", "Template").objects.using(schema_editor.connection.alias)
    # Wording somebody has rewritten is left as it is.
    for template in templates.filter(system_key="lead_alert_email", body__endswith=OLD_END):
        template.body = template.body.removesuffix(OLD_END) + NEW_END
        template.save(update_fields=["body"])


class Migration(migrations.Migration):
    dependencies = [("messaging", "0003_messages")]

    operations = [migrations.RunPython(add, migrations.RunPython.noop)]
