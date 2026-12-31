from django.db import IntegrityError, connection, transaction
from django.test import TestCase

from .models import LogEntry, Task


class LogIsAppendOnly(TestCase):
    def setUp(self):
        self.entry = LogEntry.objects.create(event="test", actor="system", details={"n": 1})

    def test_adding_works(self):
        self.assertEqual(LogEntry.objects.count(), 1)

    def test_the_model_refuses_edits(self):
        self.entry.event = "changed"
        with self.assertRaises(PermissionError):
            self.entry.save()

    def test_the_model_refuses_deletes(self):
        with self.assertRaises(PermissionError):
            self.entry.delete()

    def test_the_database_refuses_edits(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            LogEntry.objects.filter(pk=self.entry.pk).update(event="changed")
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.event, "test")

    def test_the_database_refuses_deletes(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            LogEntry.objects.filter(pk=self.entry.pk).delete()
        self.assertEqual(LogEntry.objects.count(), 1)

    def test_even_raw_sql_is_refused(self):
        with self.assertRaises(IntegrityError), transaction.atomic(), connection.cursor() as c:
            c.execute("DELETE FROM core_logentry")
        self.assertEqual(LogEntry.objects.count(), 1)

    def test_a_task_with_log_entries_cant_be_deleted(self):
        task = Task.objects.create(goal="g", repo="august/scratch", actor="august")
        LogEntry.objects.create(task=task, event="task.started", actor="system")
        with self.assertRaises(Exception):
            task.delete()


class Health(TestCase):
    def test_health(self):
        self.assertEqual(self.client.get("/health/").content, b"ok")

    def test_admin_needs_sign_in(self):
        self.assertEqual(self.client.get("/admin/").status_code, 302)
