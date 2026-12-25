"""The machines, the attachments and which takes which (implementation plan, default flow).

No prices and no delivery zones: nothing about money is known well enough to seed.
"""

from django.db import migrations

ATTACHMENTS = {
    "hammer": "Hydraulic hammer",
    "grapple": "Rock grapple",
    "forks": "Pallet forks",
    "bucket": "Digging bucket",
}
LOADER_TAKES = ("hammer", "grapple", "forks", "bucket")
# code, name, kind, units (the website's availability feed), what it takes
EQUIPMENT = (
    ("317g", "317G", "Compact track loader", 4, LOADER_TAKES),
    ("325g", "325G", "Compact track loader", 3, LOADER_TAKES),
    ("35p", "35P", "Compact excavator", 1, ("hammer", "bucket")),
)


def seed(apps, schema_editor):
    db = schema_editor.connection.alias
    attachments = apps.get_model("catalog", "Attachment").objects.using(db)
    equipment = apps.get_model("catalog", "Equipment").objects.using(db)
    made = {
        code: attachments.get_or_create(code=code, defaults={"name": name})[0]
        for code, name in ATTACHMENTS.items()
    }
    for sort, (code, name, kind, units, takes) in enumerate(EQUIPMENT, start=1):
        machine, _ = equipment.get_or_create(
            code=code, defaults={"name": name, "kind": kind, "units": units, "sort": sort}
        )
        machine.attachments.set([made[item] for item in takes])


class Migration(migrations.Migration):
    dependencies = [("catalog", "0001_initial")]

    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
