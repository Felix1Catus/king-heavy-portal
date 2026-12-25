"""The database refuses to rewrite the record, whatever the code asks of it.

- consent events: no UPDATE and no DELETE. The retention purge alone deletes, after
  `SET LOCAL portal.allow_purge = 'on'` in its own transaction.
- published consent wording: no UPDATE and no DELETE.
- opt-outs: no DELETE. They are lifted, which is an UPDATE.
"""

from django.db import migrations

FORWARD = [
    """
    CREATE FUNCTION consent_keep_history() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF TG_OP = 'DELETE' AND current_setting('portal.allow_purge', true) = 'on' THEN
        RETURN OLD;
      END IF;
      RAISE EXCEPTION 'consent history is only added to'
        USING ERRCODE = 'integrity_constraint_violation';
    END $$
    """,
    """
    CREATE TRIGGER consentevent_append_only BEFORE UPDATE OR DELETE ON consent_consentevent
    FOR EACH ROW EXECUTE FUNCTION consent_keep_history()
    """,
    """
    CREATE FUNCTION consent_keep_row() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      RAISE EXCEPTION 'this consent row stays as it is'
        USING ERRCODE = 'integrity_constraint_violation';
    END $$
    """,
    """
    CREATE TRIGGER consenttext_published_is_fixed BEFORE UPDATE OR DELETE ON consent_consenttext
    FOR EACH ROW WHEN (OLD.published_at IS NOT NULL) EXECUTE FUNCTION consent_keep_row()
    """,
    """
    CREATE TRIGGER suppression_is_never_deleted BEFORE DELETE ON consent_suppression
    FOR EACH ROW EXECUTE FUNCTION consent_keep_row()
    """,
]

BACKWARD = [
    "DROP TRIGGER suppression_is_never_deleted ON consent_suppression",
    "DROP TRIGGER consenttext_published_is_fixed ON consent_consenttext",
    "DROP TRIGGER consentevent_append_only ON consent_consentevent",
    "DROP FUNCTION consent_keep_row()",
    "DROP FUNCTION consent_keep_history()",
]


class Migration(migrations.Migration):
    dependencies = [("consent", "0001_initial")]

    operations = [migrations.RunSQL(FORWARD, BACKWARD)]
