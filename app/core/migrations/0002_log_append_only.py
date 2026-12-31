"""The database itself refuses to edit or delete log entries.

SQLite drops a table's triggers with the table, and Django rebuilds SQLite
tables for some changes. core.tests.LogIsAppendOnly fails if a later
migration loses these, so put them back in that migration.
"""
from django.db import migrations

TRIGGERS = {
    "core_logentry_no_update": "UPDATE",
    "core_logentry_no_delete": "DELETE",
}


class Migration(migrations.Migration):
    dependencies = [("core", "0001_initial")]

    operations = [
        migrations.RunSQL(
            sql=[
                f"CREATE TRIGGER {name} BEFORE {op} ON core_logentry "
                f"BEGIN SELECT RAISE(ABORT, 'log entries are added, never edited or deleted'); END"
                for name, op in TRIGGERS.items()
            ],
            reverse_sql=[f"DROP TRIGGER {name}" for name in TRIGGERS],
        ),
    ]
