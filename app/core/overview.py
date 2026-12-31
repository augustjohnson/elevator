"""The live indicators on the overview page (/), from what the app knows.

Each indicator has a value and a state: ok, attention (something needs the
owner), bad (something's wrong) or idle. The page shows them on its diagrams
and refreshes them from /overview.json every 10 seconds.
"""
import time

from django.utils import timezone

from django.conf import settings

from . import giteaapi, merging
from .grants import network_info
from .models import Evidence, Grant, Heartbeat, Job, LogEntry, Question, Report, Task

RUNNER_LATE_SECONDS = 60
REPORT_LATE_HOURS = 26
_pulls_cache = {"at": 0.0, "value": None}


def ago(when):
    if when is None:
        return "never"
    s = int((timezone.now() - when).total_seconds())
    if s < 60:
        return f"{s} s ago"
    if s < 3600:
        return f"{s // 60} min ago"
    if s < 86400:
        return f"{s // 3600} h ago"
    return f"{s // 86400} d ago"


def pulls():
    """Open pull requests and what each needs, cached for 30 seconds so the
    page doesn't ask Gitea on every refresh."""
    if time.monotonic() - _pulls_cache["at"] < 30 and _pulls_cache["value"] is not None:
        return _pulls_cache["value"]
    try:
        found = giteaapi.open_pulls()
    except giteaapi.GiteaError as e:
        value = {"open": None, "ready": None, "awaiting_grant": None, "error": str(e)}
    else:
        ready = awaiting = 0
        for pr in found:
            repo, sha = pr["base"]["repo"]["full_name"], pr["head"]["sha"]
            checks = merging.evidence(repo, sha)
            passing = checks.filter(result="pass").exists() and not checks.filter(result="fail").exists()
            granted = merging.live_grants(repo, pr["number"]).filter(target=merging.target(repo, pr["number"], sha)).exists()
            if passing and granted:
                ready += 1
            elif passing and not merging.denial(repo, pr["number"], sha):
                awaiting += 1
        value = {"open": len(found), "ready": ready, "awaiting_grant": awaiting, "error": None}
    _pulls_cache.update(at=time.monotonic(), value=value)
    return value


def indicators():
    now = timezone.now()
    today = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
    counts = {s: Task.objects.filter(status=s).count() for s in Task.Status.values}
    open_q = Question.objects.filter(answered__isnull=True).order_by("created")
    oldest = open_q.first()

    runner = Heartbeat.objects.filter(name="runner").first()
    runner_ok = runner is not None and (now - runner.seen).total_seconds() < RUNNER_LATE_SECONDS

    gitea_event = LogEntry.objects.filter(event__startswith="gitea.").order_by("-created").first()
    report = Report.objects.order_by("-created").first()
    report_ok = report is not None and (now - report.created).total_seconds() < REPORT_LATE_HOURS * 3600
    day_ago = now - timezone.timedelta(hours=24)
    p = pulls()

    def state(ok, attention=False):
        return "attention" if attention else ("ok" if ok else "bad")

    return {
        "updated": timezone.localtime(now).strftime("%H:%M:%S"),
        "tasks": {**counts, "done_today": LogEntry.objects.filter(event="task.done", created__gte=today).count()},
        "waiting": {"count": open_q.count(), "oldest": ago(oldest.created) if oldest else "",
                    "state": "attention" if open_q.exists() else "idle",
                    "task": oldest.task_id if oldest else None},
        "runner": {"state": state(runner_ok), "seen": ago(runner.seen if runner else None)},
        "pulls": {**p, "state": "bad" if p["error"] else ("attention" if p["awaiting_grant"] or p["ready"] else "idle")},
        "checks": {"pass": Evidence.objects.filter(created__gte=day_ago, result="pass").count(),
                   "fail": Evidence.objects.filter(created__gte=day_ago, result="fail").count()},
        "merged_today": LogEntry.objects.filter(event="merge.done", created__gte=today).count(),
        "gitea": {"state": state(p["error"] is None), "last_event": ago(gitea_event.created if gitea_event else None)},
        "report": {"state": state(report_ok), "last": ago(report.created if report else None),
                   "id": report.pk if report else None},
        "jobs": jobs(runner, runner_ok),
        "names": names(),
    }


def names():
    """Every network grant name, and where it leads."""
    info = network_info()
    out = {}
    for name in sorted(set(info) | {"gitea"}, key=lambda n: (n != "gitea", n)):
        hosts = info.get(name, {}).get("hosts", [])
        leads = {"gitea": "Gitea, on this machine", "model": "Anthropic, through the model proxy"}.get(
            name, ", ".join(hosts) or "")
        out[name] = {"leads": leads, "description": info.get(name, {}).get("description", "")}
    return out


def jobs(runner, runner_ok):
    """Each job, its network grants (with when they end), and its status
    where the app can tell: the runner's heartbeat for the task worker, the
    last report for a job that sends them."""
    now = timezone.now()
    out = []
    for j in Job.objects.prefetch_related("grants"):
        grants = sorted((g for g in j.grants.all() if g.action == Grant.Action.REACH), key=lambda g: g.target)
        status = None
        if j.name == settings.TASK_WORKER:
            status = {"state": "ok" if runner_ok else "bad", "text": f"runner {ago(runner.seen if runner else None)}"}
        else:
            last = Report.objects.filter(job=j.name).order_by("-created").first()
            if last:
                ok = (now - last.created).total_seconds() < REPORT_LATE_HOURS * 3600
                status = {"state": "ok" if ok else "bad", "text": f"report {ago(last.created)}"}
        out.append({
            "name": j.name, "description": j.description, "status": status,
            "network": [g.target for g in grants],
            "until": {g.target: timezone.localtime(g.expires).strftime("%-d %b %H:%M") for g in grants if g.expires},
        })
    return out
