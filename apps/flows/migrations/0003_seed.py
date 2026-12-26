"""The website chat's flow, published as version 1 from chatengine/default_flow.json."""

from django.db import migrations

from chatengine.graph import default_flow


def seed(apps, schema_editor):
    db = schema_editor.connection.alias
    flows = apps.get_model("flows", "Flow").objects.using(db)
    versions = apps.get_model("flows", "FlowVersion").objects.using(db)
    graph = default_flow()
    flow, made = flows.get_or_create(key="chat", defaults={"name": "Website chat", "draft": graph})
    if made:
        flow.published = versions.create(flow=flow, number=1, graph=graph, note="Starting flow")
        flow.save(using=db, update_fields=["published"])


class Migration(migrations.Migration):
    dependencies = [("flows", "0002_keep_versions")]

    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
