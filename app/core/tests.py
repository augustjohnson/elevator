import hashlib
import json
import tempfile

from django.contrib.auth.models import User
from django.db import IntegrityError, connection, transaction
from django.test import TestCase, override_settings

from .models import Evidence, LogEntry, Report, Task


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


SECRET = "webhook-secret"


@override_settings(GITEA_WEBHOOK_SECRET=SECRET)
class GiteaWebhooks(TestCase):
    REPO = {"full_name": "august/scratch"}

    def send(self, event, data, secret=SECRET, delivery="d-1", event_type=None):
        body = json.dumps(data).encode()
        headers = {"X-Gitea-Event": event, "X-Gitea-Delivery": delivery}
        if event_type:
            headers["X-Gitea-Event-Type"] = event_type
        if secret:
            import hmac as _hmac
            headers["X-Gitea-Signature"] = _hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        return self.client.generic("POST", "/api/gitea", body, content_type="application/json", headers=headers)

    def status(self, state, delivery):
        return self.send("status", {"sha": "abc123", "context": "checks / test (pull_request)", "state": state,
                                    "target_url": "http://elevator.lan:3000/august/scratch/actions/runs/3",
                                    "repository": self.REPO, "sender": {"login": "checks"}}, delivery=delivery)

    def test_refuses_unsigned(self):
        self.assertEqual(self.send("push", {}, secret=None).status_code, 401)
        self.assertEqual(LogEntry.objects.count(), 0)

    def test_refuses_a_forged_signature(self):
        self.assertEqual(self.send("push", {}, secret="guess").status_code, 401)

    @override_settings(GITEA_WEBHOOK_SECRET="")
    def test_refuses_everything_without_a_secret(self):
        self.assertEqual(self.send("push", {}, secret="").status_code, 401)

    def test_logs_a_push(self):
        r = self.send("push", {"ref": "refs/heads/main", "before": "a", "after": "b", "commits": [{}, {}],
                               "repository": self.REPO, "sender": {"login": "august"}})
        self.assertEqual(r.status_code, 204)
        e = LogEntry.objects.get()
        self.assertEqual((e.event, e.actor), ("gitea.push", "gitea:august"))
        self.assertEqual((e.details["repo"], e.details["after"], e.details["commits"]), ("august/scratch", "b", 2))

    def test_logs_a_pull_request(self):
        self.send("pull_request", {"action": "opened", "number": 3, "repository": self.REPO,
                                   "sender": {"login": "worker"},
                                   "pull_request": {"title": "Add hello", "head": {"sha": "abc123"},
                                                    "base": {"ref": "main"}, "merged": False}},
                  event_type="pull_request")
        e = LogEntry.objects.get()
        self.assertEqual(e.event, "gitea.pull_request.opened")
        self.assertEqual((e.details["number"], e.details["head"], e.actor), (3, "abc123", "gitea:worker"))

    def test_a_repeated_delivery_is_ignored(self):
        self.send("push", {"repository": self.REPO})
        self.assertEqual(self.send("push", {"repository": self.REPO}).status_code, 204)
        self.assertEqual(LogEntry.objects.count(), 1)

    def test_a_check_becomes_evidence_and_is_updated(self):
        self.status("pending", "d-1")
        ev = Evidence.objects.get()
        self.assertEqual((ev.claim, ev.commit, ev.result), ("august/scratch: checks / test (pull_request) passes", "abc123", "unknown"))
        self.status("success", "d-2")
        ev = Evidence.objects.get()
        self.assertEqual(ev.result, "pass")
        self.assertEqual(ev.stale_when, "the code at this commit changes")
        self.assertEqual(LogEntry.objects.count(), 2)

    def test_a_failed_check(self):
        self.status("failure", "d-1")
        self.assertEqual(Evidence.objects.get().result, "fail")

    def test_a_finished_workflow_run_becomes_evidence(self):
        self.send("workflow_run", {"action": "completed", "repository": self.REPO,
                                   "workflow_run": {"name": "daily report", "head_sha": "def456",
                                                    "conclusion": "success", "html_url": "http://x/run/9"}})
        ev = Evidence.objects.get()
        self.assertEqual((ev.claim, ev.commit, ev.result, ev.check_run),
                         ("august/scratch: daily report passes", "def456", "pass", "http://x/run/9"))

    def test_other_events_are_logged_without_evidence(self):
        self.send("issues", {"action": "opened", "repository": self.REPO})
        self.assertEqual(LogEntry.objects.get().event, "gitea.issues.opened")
        self.assertEqual(Evidence.objects.count(), 0)

    def test_refuses_non_json(self):
        body = b"not json"
        import hmac as _hmac
        sig = _hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
        r = self.client.generic("POST", "/api/gitea", body, headers={"X-Gitea-Signature": sig})
        self.assertEqual(r.status_code, 400)


import datetime as dt
import io
from pathlib import Path

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.utils import timezone

from .models import Grant, Job

GRANTS_DIR = tempfile.mkdtemp()
NAMES = Path(GRANTS_DIR) / "network-names.json"
NAMES.write_text(json.dumps({"gitea": "", "model": "Inference", "python-packages": "PyPI"}))
EXPORT = Path(GRANTS_DIR) / "jobs.json"


@override_settings(JOBS_EXPORT=str(EXPORT), NETWORK_NAMES=str(NAMES))
class Grants(TestCase):
    def setUp(self):
        self.job = Job.objects.create(name="router-jobs", actor="august")

    def exported(self):
        return json.loads(EXPORT.read_text())["jobs"]

    def test_a_job_with_no_grants_is_exported(self):
        self.assertEqual(self.exported(), {"router-jobs": {"network": []}})

    def test_giving_a_grant_rewrites_the_export_at_once(self):
        Grant.objects.create(job=self.job, target="python-packages", actor="august")
        self.assertEqual(self.exported()["router-jobs"]["network"], [{"name": "python-packages", "expires": None}])

    def test_expiry_is_exported(self):
        when = timezone.now() + dt.timedelta(hours=2)
        Grant.objects.create(job=self.job, target="model", expires=when, actor="august")
        self.assertEqual(self.exported()["router-jobs"]["network"][0]["expires"], when.isoformat())

    def test_taking_a_grant_away_rewrites_it(self):
        g = Grant.objects.create(job=self.job, target="model", actor="august")
        g.delete()
        self.assertEqual(self.exported()["router-jobs"]["network"], [])

    def test_removing_a_job_takes_its_grants(self):
        Grant.objects.create(job=self.job, target="model", actor="august")
        self.job.delete()
        self.assertEqual(self.exported(), {})

    def test_a_grant_is_for_a_task_or_a_job(self):
        with self.assertRaises(ValidationError):
            Grant(target="model", actor="august").full_clean()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Grant.objects.create(target="model", actor="august")

    def test_only_network_names_that_exist(self):
        with self.assertRaises(ValidationError):
            Grant(job=self.job, target="the-whole-internet", actor="august").full_clean()
        Grant(job=self.job, target="python-packages", actor="august").full_clean()

    def test_the_admin_logs_who_gave_a_grant(self):
        self.client.force_login(User.objects.create_superuser("august", password="x"))
        r = self.client.post("/admin/core/grant/add/", {"job": self.job.pk, "action": "reach", "target": "model"})
        self.assertEqual(r.status_code, 302, r.content[:500])
        g = Grant.objects.get()
        self.assertEqual(g.actor, "august")
        e = LogEntry.objects.get(event="grant.given")
        self.assertEqual((e.actor, e.details["job"], e.details["target"]), ("august", "router-jobs", "model"))

    def test_the_admin_refuses_an_unknown_name(self):
        self.client.force_login(User.objects.create_superuser("august", password="x"))
        r = self.client.post("/admin/core/grant/add/", {"job": self.job.pk, "action": "reach", "target": "everything"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "No network grant named")
        self.assertEqual(Grant.objects.count(), 0)

    def test_the_admin_logs_taking_a_grant_away(self):
        g = Grant.objects.create(job=self.job, target="model", actor="august")
        self.client.force_login(User.objects.create_superuser("august", password="x"))
        self.client.post(f"/admin/core/grant/{g.pk}/delete/", {"post": "yes"})
        self.assertEqual(Grant.objects.count(), 0)
        self.assertEqual(LogEntry.objects.get(event="grant.taken_away").details["target"], "model")

    def test_import_jobs_toml(self):
        toml = '[worker]\nnetwork = ["model"]\n\n[checks]\nnetwork = []\n\n[router-jobs]\nnetwork = ["python-packages"]\n'
        call_command("import_jobs", stdin=io.StringIO(toml), stdout=io.StringIO())
        jobs = self.exported()
        self.assertEqual(jobs["worker"]["network"], [{"name": "model", "expires": None}])
        self.assertEqual(jobs["checks"]["network"], [])
        self.assertEqual(jobs["router-jobs"]["network"], [{"name": "python-packages", "expires": None}])
        call_command("import_jobs", stdin=io.StringIO(toml), stdout=io.StringIO())
        self.assertEqual(Grant.objects.count(), 2)
