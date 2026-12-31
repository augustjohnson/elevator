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

    def test_a_network_grant_is_for_a_task_or_a_job(self):
        with self.assertRaises(ValidationError):
            Grant(target="model", actor="august").full_clean()

    def test_never_both(self):
        task = Task.objects.create(goal="g", repo="august/scratch", actor="august")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Grant.objects.create(task=task, job=self.job, target="model", actor="august")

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


from unittest import mock

from . import giteaapi, merging

REPO, PR, OLD, NEW = "august/scratch", 2, "a" * 40, "b" * 40


def pr(sha):
    return {"number": PR, "title": "Add goodbye.txt", "head": {"sha": sha}, "base": {"ref": "main", "repo": {"full_name": REPO}},
            "user": {"login": "worker"}, "html_url": f"http://elevator.lan:3000/{REPO}/pulls/{PR}"}


@override_settings(JOBS_EXPORT=str(EXPORT), NETWORK_NAMES=str(NAMES))
class Merging(TestCase):
    """Step 6: a merge without a grant fails, and so does a merge after the code changes."""

    def setUp(self):
        self.owner = User.objects.create_superuser("august", password="x")
        self.head = OLD
        patcher = mock.patch.multiple(giteaapi, pull=mock.DEFAULT, merge=mock.DEFAULT, open_pulls=mock.DEFAULT)
        self.gitea = patcher.start()
        self.addCleanup(patcher.stop)
        self.gitea["pull"].side_effect = lambda repo, number: pr(self.head)
        self.gitea["open_pulls"].side_effect = lambda: [pr(self.head)]

    def passing(self, sha):
        Evidence.objects.create(claim=f"{REPO}: checks / test (pull_request) passes", commit=sha,
                                result="pass", actor="gitea:checks")

    def refused(self, reason):
        with self.assertRaisesRegex(merging.Refused, reason):
            merging.merge(REPO, PR, self.owner)
        self.gitea["merge"].assert_not_called()
        self.assertTrue(LogEntry.objects.filter(event="merge.refused").exists())

    def test_without_a_grant_it_fails(self):
        self.passing(OLD)
        self.refused("No grant")

    def test_after_the_code_changes_it_fails(self):
        self.passing(OLD)
        merging.give(REPO, PR, OLD, self.owner)
        self.head = NEW
        self.passing(NEW)
        self.refused("code changed after the grant")

    def test_with_a_grant_and_passing_checks_it_merges_that_commit(self):
        self.passing(OLD)
        merging.give(REPO, PR, OLD, self.owner)
        merging.merge(REPO, PR, self.owner)
        self.gitea["merge"].assert_called_once_with(REPO, PR, OLD)
        self.assertTrue(LogEntry.objects.filter(event="merge.done", actor="august").exists())

    def test_a_grant_covers_one_merge(self):
        self.passing(OLD)
        merging.give(REPO, PR, OLD, self.owner)
        merging.merge(REPO, PR, self.owner)
        self.assertFalse(Grant.objects.filter(action="merge").exists())
        self.assertTrue(LogEntry.objects.filter(event="grant.used").exists())

    def test_a_failed_check_stops_it(self):
        self.passing(OLD)
        Evidence.objects.create(claim=f"{REPO}: lint passes", commit=OLD, result="fail", actor="gitea")
        merging.give(REPO, PR, OLD, self.owner)
        self.refused("check failed")

    def test_no_checks_stops_it(self):
        merging.give(REPO, PR, OLD, self.owner)
        self.refused("No passing checks")

    def test_another_repos_evidence_doesnt_count(self):
        Evidence.objects.create(claim="august/other: test passes", commit=OLD, result="pass", actor="gitea")
        merging.give(REPO, PR, OLD, self.owner)
        self.refused("No passing checks")

    def test_an_expired_grant_doesnt_count(self):
        self.passing(OLD)
        g = merging.give(REPO, PR, OLD, self.owner)
        Grant.objects.filter(pk=g.pk).update(expires=timezone.now() - dt.timedelta(minutes=1))
        self.refused("No grant")

    def test_granting_needs_the_commit_you_saw(self):
        self.head = NEW
        with self.assertRaisesRegex(merging.Refused, "since you looked"):
            merging.give(REPO, PR, OLD, self.owner)
        self.assertFalse(Grant.objects.exists())

    def test_gitea_refusing_is_a_refusal(self):
        self.passing(OLD)
        merging.give(REPO, PR, OLD, self.owner)
        self.gitea["merge"].side_effect = giteaapi.GiteaError("Gitea said 405: head changed")
        with self.assertRaisesRegex(merging.Refused, "Gitea didn't merge"):
            merging.merge(REPO, PR, self.owner)
        self.assertTrue(Grant.objects.filter(action="merge").exists())

    def test_a_merge_grant_names_one_commit(self):
        with self.assertRaises(ValidationError):
            Grant(action="merge", target="august/scratch#2", actor="august").full_clean()
        Grant(action="merge", target=f"august/scratch#2@{OLD}", actor="august").full_clean()

    def test_merge_grants_arent_exported_as_network_grants(self):
        self.passing(OLD)
        merging.give(REPO, PR, OLD, self.owner)
        self.assertEqual(json.loads(EXPORT.read_text())["jobs"], {})

    def test_deny_is_logged_with_the_reason_and_stops_a_merge(self):
        self.passing(OLD)
        merging.deny(REPO, PR, OLD, self.owner, "needs a test")
        e = LogEntry.objects.get(event="merge.denied")
        self.assertEqual((e.actor, e.details["reason"], e.details["commit"]), ("august", "needs a test", OLD))
        self.assertIsNotNone(merging.denial(REPO, PR, OLD))
        self.refused("No grant")

    def test_deny_takes_back_a_grant(self):
        self.passing(OLD)
        merging.give(REPO, PR, OLD, self.owner)
        merging.deny(REPO, PR, OLD, self.owner, "")
        self.assertFalse(Grant.objects.filter(action="merge").exists())
        self.refused("No grant")

    def test_a_new_commit_asks_again(self):
        merging.deny(REPO, PR, OLD, self.owner, "no")
        self.assertIsNone(merging.denial(REPO, PR, NEW))

    def test_granting_after_all_overrides_a_denial(self):
        self.passing(OLD)
        merging.deny(REPO, PR, OLD, self.owner, "no")
        merging.give(REPO, PR, OLD, self.owner)
        self.assertIsNone(merging.denial(REPO, PR, OLD))
        merging.merge(REPO, PR, self.owner)
        self.gitea["merge"].assert_called_once_with(REPO, PR, OLD)

    def test_denying_needs_the_commit_you_saw(self):
        self.head = NEW
        with self.assertRaisesRegex(merging.Refused, "since you looked"):
            merging.deny(REPO, PR, OLD, self.owner, "")
        self.assertFalse(LogEntry.objects.filter(event="merge.denied").exists())

    def test_the_page_denies(self):
        self.passing(OLD)
        self.client.force_login(self.owner)
        self.client.post(f"/pulls/august/scratch/{PR}/deny/", {"sha": OLD, "reason": "not yet"})
        page = self.client.get("/pulls/")
        self.assertContains(page, "Denied")
        self.assertContains(page, "not yet")
        self.assertContains(page, "Grant it after all")
        self.assertNotContains(page, ">Deny</button>")

    def test_the_page_is_for_the_owner_only(self):
        self.client.force_login(User.objects.create_user("someone", password="x"))
        self.assertEqual(self.client.post(f"/pulls/august/scratch/{PR}/deny/", {"sha": OLD}).status_code, 302)
        self.assertEqual(self.client.get("/pulls/").status_code, 302)
        self.assertEqual(self.client.post(f"/pulls/august/scratch/{PR}/merge/").status_code, 302)
        self.gitea["merge"].assert_not_called()

    def test_the_page_grants_and_merges(self):
        self.passing(OLD)
        self.client.force_login(self.owner)
        page = self.client.get("/pulls/")
        self.assertContains(page, "august/scratch#2")
        self.assertContains(page, "Grant merge of this commit")
        self.client.post(f"/pulls/august/scratch/{PR}/grant/", {"sha": OLD})
        self.assertContains(self.client.get("/pulls/"), "Granted until")
        self.client.post(f"/pulls/august/scratch/{PR}/merge/")
        self.gitea["merge"].assert_called_once_with(REPO, PR, OLD)


from . import tasks as task_logic
from .models import Question

WORKER_TOKEN = "worker-secret-token"
TASK_TOKENS = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
json.dump({"worker": hashlib.sha256(WORKER_TOKEN.encode()).hexdigest(),
           "router-jobs": hashlib.sha256(TOKEN.encode()).hexdigest()}, TASK_TOKENS)
TASK_TOKENS.close()


@override_settings(JOB_TOKENS=TASK_TOKENS.name, JOBS_EXPORT=str(EXPORT), NETWORK_NAMES=str(NAMES))
class Sessions(TestCase):
    """Step 7: a session pauses on a question and resumes with the answer."""

    def setUp(self):
        self.owner = User.objects.create_superuser("august", password="x")
        self.task = Task.objects.create(goal="Add a README section", repo="august/scratch", actor="august")

    def call(self, path, data=None, token=WORKER_TOKEN):
        return self.client.post(f"/api/{path}", json.dumps(data or {}), content_type="application/json",
                                headers={"Authorization": f"Bearer {token}"})

    def next(self):
        return self.call("tasks/next").json()["task"]

    def answer(self, q, value, reason=""):
        self.client.force_login(self.owner)
        return self.client.post(f"/questions/{q}/answer/", {"answer": value, "reason": reason})

    def status(self):
        self.task.refresh_from_db()
        return self.task.status

    def test_only_the_worker_runs_tasks(self):
        self.assertEqual(self.call("tasks/next", token=TOKEN).status_code, 403)
        self.assertEqual(self.call("tasks/next", token="nope").status_code, 401)

    def test_claiming_starts_it_once(self):
        t = self.next()
        self.assertEqual((t["action"], t["branch"], t["repo"]), ("start", f"task-{self.task.pk}", "august/scratch"))
        self.assertIn("Add a README section", t["prompt"])
        self.assertIn("ask_owner", t["rules"])
        self.assertEqual(self.status(), "running")
        self.assertIsNone(self.next())

    def test_finishing_with_no_questions_is_done(self):
        self.next()
        self.call(f"tasks/{self.task.pk}/done", {"result": "Opened PR #9.", "session_id": "s-1"})
        self.assertEqual(self.status(), "done")
        self.assertEqual((self.task.result, self.task.session_id), ("Opened PR #9.", "s-1"))

    def test_a_question_pauses_and_the_answer_resumes_the_same_session(self):
        self.next()
        q = self.call(f"tasks/{self.task.pk}/questions", {
            "question": "Which heading?", "options": ["Setup", "Install"], "recommendation": "Setup",
            "cost_of_being_wrong": "A rename", "can_be_undone": True}).json()["id"]
        self.call(f"tasks/{self.task.pk}/done", {"result": "Asked about the heading.", "session_id": "s-1"})
        self.assertEqual(self.status(), "waiting")
        self.assertIsNone(self.next(), "no answer means it waits")
        self.answer(q, "Install", "matches the other repos")
        self.assertEqual(self.status(), "answered")
        t = self.next()
        self.assertEqual((t["action"], t["session_id"]), ("resume", "s-1"))
        self.assertIn("Answer: Install", t["prompt"])
        self.assertIn("matches the other repos", t["prompt"])
        self.assertTrue(Question.objects.get(pk=q).delivered)

    def test_an_answer_is_given_to_the_session_once(self):
        self.next()
        q = self.call(f"tasks/{self.task.pk}/questions", {"question": "A?"}).json()["id"]
        self.call(f"tasks/{self.task.pk}/done", {"session_id": "s-1"})
        self.answer(q, "yes")
        self.next()
        b = self.call(f"tasks/{self.task.pk}/questions", {"question": "B?"}).json()["id"]
        self.call(f"tasks/{self.task.pk}/done", {})
        self.answer(b, "no")
        prompt = self.next()["prompt"]
        self.assertIn("B?", prompt)
        self.assertNotIn("A?", prompt)

    def test_an_action_outside_the_rules_asks_for_that_exact_action(self):
        self.next()
        r = self.call(f"tasks/{self.task.pk}/permission", {"tool": "Bash", "input": {"command": "pip install requests"}}).json()
        self.assertFalse(r["allowed"])
        q = Question.objects.get(pk=r["question"])
        self.assertEqual((q.kind, q.action["input"]["command"]), ("permission", "pip install requests"))
        again = self.call(f"tasks/{self.task.pk}/permission", {"tool": "Bash", "input": {"command": "pip install requests"}}).json()
        self.assertEqual(again["question"], q.pk, "the same action isn't asked twice")

    def test_merging_its_own_pull_request_is_allowed_but_creating_a_repo_asks(self):
        t = self.next()
        self.assertIn("mcp__elevator__merge_pull", t["allowed_tools"])
        self.assertNotIn("mcp__elevator__create_repo", t["allowed_tools"])
        r = self.call(f"tasks/{self.task.pk}/permission",
                      {"tool": "mcp__elevator__create_repo", "input": {"name": "listen", "description": "Sounds"}}).json()
        self.assertFalse(r["allowed"])
        self.assertEqual(Question.objects.get(pk=r["question"]).text,
                         "May the task do this: creating the repo listen in Gitea (Sounds)?")

    def test_once_allows_that_action_one_time(self):
        self.next()
        action = {"tool": "Bash", "input": {"command": "pip install requests"}}
        q = self.call(f"tasks/{self.task.pk}/permission", action).json()["question"]
        self.call(f"tasks/{self.task.pk}/done", {"session_id": "s-1"})
        self.answer(q, "once")
        self.assertIn("allowed it, once", self.next()["prompt"])
        self.assertTrue(self.call(f"tasks/{self.task.pk}/permission", action).json()["allowed"])
        self.assertFalse(self.call(f"tasks/{self.task.pk}/permission", action).json()["allowed"])

    def test_once_covers_only_the_exact_action(self):
        self.next()
        q = self.call(f"tasks/{self.task.pk}/permission", {"tool": "Bash", "input": {"command": "pip install requests"}}).json()["question"]
        self.call(f"tasks/{self.task.pk}/done", {})
        self.answer(q, "once")
        self.next()
        other = {"tool": "Bash", "input": {"command": "pip install requests flask"}}
        self.assertFalse(self.call(f"tasks/{self.task.pk}/permission", other).json()["allowed"])

    def test_for_this_task_allows_it_until_the_task_ends(self):
        self.next()
        action = {"tool": "WebFetch", "input": {"url": "https://example.com"}}
        q = self.call(f"tasks/{self.task.pk}/permission", action).json()["question"]
        self.call(f"tasks/{self.task.pk}/done", {})
        self.answer(q, "task")
        self.next()
        for _ in range(3):
            self.assertTrue(self.call(f"tasks/{self.task.pk}/permission", action).json()["allowed"])
        self.call(f"tasks/{self.task.pk}/done", {})
        self.assertEqual(self.status(), "done")
        self.assertFalse(Grant.objects.filter(task=self.task).exists(), "grants end with the task")

    def test_no_is_passed_on(self):
        self.next()
        q = self.call(f"tasks/{self.task.pk}/permission", {"tool": "Bash", "input": {"command": "rm -rf /"}}).json()["question"]
        self.call(f"tasks/{self.task.pk}/done", {})
        self.answer(q, "no", "never")
        self.assertIn("the owner said no", self.next()["prompt"])
        self.assertFalse(Grant.objects.filter(task=self.task).exists())

    def test_a_permission_answer_must_be_no_once_or_task(self):
        self.next()
        q = self.call(f"tasks/{self.task.pk}/permission", {"tool": "Bash", "input": {"command": "x"}}).json()["question"]
        self.answer(q, "sure")
        self.assertIsNone(Question.objects.get(pk=q).answered)

    def test_a_restart_resumes_the_running_task(self):
        self.next()
        self.call(f"tasks/{self.task.pk}/session", {"session_id": "s-1"})
        self.call("runner/started")
        self.assertEqual(self.status(), "answered")
        t = self.next()
        self.assertEqual((t["action"], t["session_id"]), ("resume", "s-1"))
        self.assertIn("worker restarted", t["prompt"])

    def test_a_restart_before_a_session_starts_it_again(self):
        self.next()
        self.call("runner/started")
        self.assertEqual(self.status(), "queued")

    def test_stopping(self):
        self.client.force_login(self.owner)
        self.client.post(f"/tasks/{self.task.pk}/stop/")
        self.assertEqual(self.status(), "stopped")
        self.assertIsNone(self.next())

    def test_every_step_is_logged(self):
        self.next()
        q = self.call(f"tasks/{self.task.pk}/questions", {"question": "Q?"}).json()["id"]
        self.call(f"tasks/{self.task.pk}/done", {})
        self.answer(q, "yes")
        self.next()
        events = list(LogEntry.objects.filter(task=self.task).order_by("pk").values_list("event", flat=True))
        self.assertEqual(events, ["task.started", "question.asked", "task.waiting", "question.answered", "task.resumed"])

    def test_the_owner_starts_a_task_from_the_page(self):
        self.client.force_login(self.owner)
        r = self.client.post("/tasks/", {"repo": "august/scratch", "goal": "Fix the typo"})
        new = Task.objects.get(goal="Fix the typo")
        self.assertRedirects(r, f"/tasks/{new.pk}/")
        self.assertEqual(new.status, "queued")

    def test_a_repo_copied_from_gitea_loses_its_spaces(self):
        self.client.force_login(self.owner)
        self.client.post("/tasks/", {"repo": "august / router-analysis", "goal": "Look at the report"})
        self.assertEqual(Task.objects.get(goal="Look at the report").repo, "august/router-analysis")

    def test_the_task_page_shows_open_questions(self):
        self.next()
        self.call(f"tasks/{self.task.pk}/questions", {"question": "Which heading?", "options": ["Setup", "Install"]})
        self.client.force_login(self.owner)
        page = self.client.get(f"/tasks/{self.task.pk}/")
        self.assertContains(page, "Which heading?")
        self.assertContains(page, 'value="Install"')

    def test_pages_are_for_the_owner_only(self):
        self.client.force_login(User.objects.create_user("someone", password="x"))
        self.assertEqual(self.client.get("/tasks/").status_code, 302)

    def tasks_page(self, gated=(), owner_only=(), empty=(), down=False):
        """The tasks page, with a fake Gitea holding default/listen and default/scratch."""
        names = ["default/listen", "default/scratch"]
        def call(method, path, data=None):
            if down:
                raise giteaapi.GiteaError("can't reach Gitea")
            if path.startswith("/repos/search"):
                return {"data": [{"full_name": n, "html_url": f"http://elevator.lan:3000/{n}", "description": "",
                                  "default_branch": "main", "empty": n in empty} for n in names]}
            name = path.removeprefix("/repos/").split("/branches/")[0]
            return {"protected": name in gated + owner_only, "user_can_merge": name in gated}
        self.client.force_login(self.owner)
        with mock.patch.object(giteaapi, "call", side_effect=call):
            return self.client.get("/tasks/")

    def test_the_tasks_page_lists_repos_with_their_tasks(self):
        Task.objects.filter(pk=self.task.pk).update(repo="default/scratch")
        page = self.tasks_page()
        self.assertEqual([r["name"] for r in page.context["repos"]], ["default/scratch", "default/listen"])
        self.assertEqual(page.context["repos"][0]["tasks"], [self.task])
        self.assertContains(page, 'name="repo" value="default/listen"')

    def test_the_tasks_page_says_who_merges(self):
        page = self.tasks_page(gated=("default/scratch",), empty=("default/listen",))
        merges = {r["name"]: r.get("merges") for r in page.context["repos"]}
        self.assertEqual((merges["default/listen"], merges["default/scratch"]), ("worker", "app"))
        self.assertContains(page, "Open: the worker merges into main.")
        self.assertContains(page, "Gated: the app merges into main, with your grant.")
        page = self.tasks_page(owner_only=("default/scratch",))
        self.assertContains(page, "main is protected and only you merge there.")

    def test_a_task_whose_repo_is_gone_still_shows(self):
        page = self.tasks_page()
        gone = next(r for r in page.context["repos"] if r["name"] == "august/scratch")
        self.assertTrue(gone["gone"])
        self.assertNotContains(page, 'name="repo" value="august/scratch"')

    def test_without_gitea_the_tasks_page_still_shows_tasks(self):
        page = self.tasks_page(down=True)
        self.assertContains(page, "Can't list repos: can&#x27;t reach Gitea")
        self.assertContains(page, 'name="repo" value="august/scratch"')

from . import overview as overview_logic
from .models import Heartbeat


@override_settings(JOB_TOKENS=TASK_TOKENS.name, JOBS_EXPORT=str(EXPORT), NETWORK_NAMES=str(NAMES))
class Overview(TestCase):
    def setUp(self):
        self.owner = User.objects.create_superuser("august", password="x")
        overview_logic._pulls_cache.update(at=0.0, value=None)
        patcher = mock.patch.object(giteaapi, "open_pulls", return_value=[pr(OLD)])
        self.open_pulls = patcher.start()
        self.addCleanup(patcher.stop)

    def json(self):
        self.client.force_login(self.owner)
        overview_logic._pulls_cache.update(at=0.0, value=None)
        return self.client.get("/overview.json").json()

    def test_for_the_owner_only(self):
        self.client.force_login(User.objects.create_user("someone", password="x"))
        self.assertEqual(self.client.get("/").status_code, 302)
        self.assertEqual(self.client.get("/overview.json").status_code, 302)

    def test_tasks_waiting_on_you(self):
        task = Task.objects.create(goal="g", repo=REPO, actor="august", status="waiting")
        Question.objects.create(task=task, text="Which?", actor="worker")
        d = self.json()
        self.assertEqual((d["waiting"]["count"], d["waiting"]["state"], d["waiting"]["task"]), (1, "attention", task.pk))
        self.assertEqual(d["tasks"]["waiting"], 1)

    def test_nothing_waiting(self):
        self.assertEqual(self.json()["waiting"]["state"], "idle")

    def test_the_runner_is_alive_while_it_asks_for_work(self):
        self.assertEqual(self.json()["runner"]["state"], "bad")
        self.client.post("/api/tasks/next", "{}", content_type="application/json",
                         headers={"Authorization": f"Bearer {WORKER_TOKEN}"})
        self.assertEqual(self.json()["runner"]["state"], "ok")
        Heartbeat.objects.filter(name="runner").update(seen=timezone.now() - dt.timedelta(minutes=5))
        self.assertEqual(self.json()["runner"]["state"], "bad")

    def test_pull_requests_to_grant(self):
        Evidence.objects.create(claim=f"{REPO}: checks passes", commit=OLD, result="pass", actor="gitea")
        d = self.json()
        self.assertEqual((d["pulls"]["open"], d["pulls"]["awaiting_grant"], d["pulls"]["ready"], d["pulls"]["state"]),
                         (1, 1, 0, "attention"))
        Grant.objects.create(
            action="merge", target=merging.target(REPO, PR, OLD), actor="august",
            expires=timezone.now() + dt.timedelta(hours=1))
        d = self.json()
        self.assertEqual((d["pulls"]["awaiting_grant"], d["pulls"]["ready"]), (0, 1))

    def test_a_denied_pull_request_isnt_waiting_on_you(self):
        Evidence.objects.create(claim=f"{REPO}: checks passes", commit=OLD, result="pass", actor="gitea")
        with mock.patch.object(giteaapi, "pull", return_value=pr(OLD)):
            merging.deny(REPO, PR, OLD, self.owner, "no")
        d = self.json()
        self.assertEqual((d["pulls"]["awaiting_grant"], d["pulls"]["ready"], d["pulls"]["state"]), (0, 0, "idle"))

    def test_gitea_down_is_shown_not_hidden(self):
        self.open_pulls.side_effect = giteaapi.GiteaError("can't reach Gitea")
        d = self.json()
        self.assertEqual((d["pulls"]["open"], d["pulls"]["state"], d["gitea"]["state"]), (None, "bad", "bad"))

    def test_a_late_report_is_shown(self):
        self.assertEqual(self.json()["report"]["state"], "bad")
        Report.objects.create(job="router-jobs", actor="router-jobs", name="router-daily", body="x")
        self.assertEqual(self.json()["report"]["state"], "ok")

    def test_the_page_renders_the_diagrams_with_live_values(self):
        task = Task.objects.create(goal="g", repo=REPO, actor="august", status="waiting")
        Question.objects.create(task=task, text="Which?", actor="worker")
        Job.objects.create(name="router-jobs", actor="august")
        self.client.force_login(self.owner)
        page = self.client.get("/").content.decode()
        self.assertIn("A task, start to finish", page)
        self.assertIn('data-v="waiting.count">1<', page)
        self.assertIn("1</span> waiting on you", page)
        self.assertIn("router-jobs", page)
        self.assertEqual(page.count("<svg"), 4)
        self.assertIn('id="overview-data"', page)

    def test_jobs_with_their_grants_status_and_expiry(self):
        NAMES.write_text(json.dumps({"gitea": {"description": "", "hosts": []},
                                     "model": {"description": "Inference", "hosts": []},
                                     "python-packages": {"description": "PyPI", "hosts": ["pypi.org"]}}))
        self.addCleanup(NAMES.write_text, json.dumps({"gitea": "", "model": "Inference", "python-packages": "PyPI"}))
        worker = Job.objects.create(name="worker", actor="august")
        reporter = Job.objects.create(name="router-jobs", actor="august")
        Grant.objects.create(job=worker, target="model", actor="august")
        Grant.objects.create(job=reporter, target="python-packages", actor="august",
                             expires=timezone.now() + dt.timedelta(hours=2))
        Report.objects.create(job="router-jobs", actor="router-jobs", name="router-daily", body="x")
        d = self.json()
        jobs = {j["name"]: j for j in d["jobs"]}
        self.assertEqual(jobs["worker"]["network"], ["model"])
        self.assertEqual(jobs["worker"]["status"]["state"], "bad")
        self.assertEqual(jobs["router-jobs"]["status"]["state"], "ok")
        self.assertIn("python-packages", jobs["router-jobs"]["until"])
        self.assertEqual(list(d["names"]), ["gitea", "model", "python-packages"])
        self.assertEqual(d["names"]["python-packages"]["leads"], "pypi.org")
        self.assertEqual(d["names"]["model"]["leads"], "Anthropic, through the model proxy")
