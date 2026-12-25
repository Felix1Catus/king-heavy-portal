"""The database refuses to change or delete a published flow version, whatever the code asks."""

from django.db import migrations

FORWARD = [
    """
    CREATE FUNCTION flows_keep_version() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      -- Writing a row back exactly as it was changes nothing (reloading saved data does it).
      IF TG_OP = 'UPDATE' THEN
        IF NEW IS NOT DISTINCT FROM OLD THEN
          RETURN NEW;
        END IF;
      END IF;
      RAISE EXCEPTION 'a published flow version stays as it is'
        USING ERRCODE = 'integrity_constraint_violation';
    END $$
    """,
    """
    CREATE TRIGGER flowversion_is_fixed BEFORE UPDATE OR DELETE ON flows_flowversion
    FOR EACH ROW EXECUTE FUNCTION flows_keep_version()
    """,
]

BACKWARD = [
    "DROP TRIGGER flowversion_is_fixed ON flows_flowversion",
    "DROP FUNCTION flows_keep_version()",
]


class Migration(migrations.Migration):
    dependencies = [("flows", "0001_initial")]

    operations = [migrations.RunSQL(FORWARD, BACKWARD)]
