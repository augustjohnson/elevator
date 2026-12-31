import hashlib
import json
import tempfile

from django.contrib.auth.models import User
from django.db import IntegrityError, connection, transaction
from django.test import TestCase, override_settings

from .models import LogEntry, Report, Task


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


TOKEN = "router-jobs-secret-token"
TOKENS = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
json.dump({"router-jobs": hashlib.sha256(TOKEN.encode()).hexdigest()}, TOKENS)
TOKENS.close()


@override_settings(JOB_TOKENS=TOKENS.name)
class ReportsApi(TestCase):
    def post(self, data, token=TOKEN):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return self.client.post("/api/reports", json.dumps(data), content_type="application/json", headers=headers)

    def report(self, **extra):
        return {"name": "router-daily", "day": "2026-12-30", "body": "# Hi", **extra}

    def test_needs_a_token(self):
        self.assertEqual(self.post(self.report(), token=None).status_code, 401)

    def test_refuses_a_wrong_token(self):
        self.assertEqual(self.post(self.report(), token="guess").status_code, 401)
        self.assertEqual(Report.objects.count(), 0)

    def test_stores_a_report_from_its_job(self):
        response = self.post(self.report(run_url="http://elevator.lan:3000/run/1"))
        self.assertEqual(response.status_code, 201)
        r = Report.objects.get()
        self.assertEqual((r.job, r.actor, r.name, str(r.day)), ("router-jobs", "router-jobs", "router-daily", "2026-12-30"))

    def test_logs_it(self):
        self.post(self.report())
        entry = LogEntry.objects.get()
        self.assertEqual((entry.event, entry.actor, entry.details["name"]), ("report.received", "router-jobs", "router-daily"))

    def test_refuses_bad_reports(self):
        for bad in ({"name": "x"}, self.report(body=""), self.report(day="yesterday"), self.report(run_url="javascript:alert(1)")):
            self.assertEqual(self.post(bad).status_code, 400, bad)
        self.assertEqual(Report.objects.count(), 0)

    def test_works_from_the_workers_gateway(self):
        response = self.client.post("/api/reports", json.dumps(self.report()), content_type="application/json",
                                    headers={"Authorization": f"Bearer {TOKEN}"}, HTTP_HOST="10.77.0.1:8081")
        self.assertEqual(response.status_code, 201)

    def test_only_post(self):
        self.assertEqual(self.client.get("/api/reports").status_code, 405)


class ReportPages(TestCase):
    def setUp(self):
        self.report = Report.objects.create(
            job="router-jobs", actor="router-jobs", name="router-daily",
            body="| Device | MAC |\n| --- | --- |\n| <script>alert(1)</script> | aa |\n")

    def test_need_sign_in(self):
        self.assertEqual(self.client.get("/reports/").status_code, 302)
        self.assertEqual(self.client.get(f"/reports/{self.report.pk}/").status_code, 302)

    def test_renders_tables_and_escapes_html(self):
        self.client.force_login(User.objects.create_superuser("august", password="x"))
        page = self.client.get(f"/reports/{self.report.pk}/").content.decode()
        self.assertIn("<table>", page)
        self.assertNotIn("<script>alert", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)

    def test_list(self):
        self.client.force_login(User.objects.create_superuser("august", password="x"))
        self.assertContains(self.client.get("/reports/"), "router-daily")
