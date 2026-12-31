"""Gitea's webhooks: every event in every repo, from one system webhook.

Each delivery is signed with GITEA_WEBHOOK_SECRET (HMAC-SHA256 of the body,
in X-Gitea-Signature); anything unsigned or wrongly signed is refused. Every
event is logged once (a repeated delivery is ignored), and check results
become evidence for the exact commit they ran on.
"""
import hashlib
import hmac
import json

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .models import Evidence, LogEntry

# Commit status states, and workflow conclusions, as evidence results.
RESULTS = {
    "success": Evidence.Result.PASS,
    "failure": Evidence.Result.FAIL,
    "error": Evidence.Result.FAIL,
    "cancelled": Evidence.Result.FAIL,
}


def signed(request):
    secret = settings.GITEA_WEBHOOK_SECRET
    given = request.headers.get("X-Gitea-Signature", "")
    if not secret or not given:
        return False
    expected = hmac.new(secret.encode(), request.body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, given)


def summary(event, data):
    """The parts of a payload worth keeping in the log."""
    repo = (data.get("repository") or {}).get("full_name")
    out = {"repo": repo, "action": data.get("action")}
    if "pull_request" in data:
        pr = data["pull_request"]
        out.update(number=data.get("number") or pr.get("number"), title=pr.get("title"),
                   head=(pr.get("head") or {}).get("sha"), base=(pr.get("base") or {}).get("ref"),
                   merged=pr.get("merged"), url=pr.get("html_url"))
    if event == "push":
        out.update(ref=data.get("ref"), before=data.get("before"), after=data.get("after"),
                   commits=len(data.get("commits") or []))
    if event == "status":
        out.update(sha=data.get("sha"), context=data.get("context"), state=data.get("state"),
                   url=data.get("target_url"))
    for key in ("workflow_run", "workflow_job"):
        if key in data:
            run = data[key]
            out.update(name=run.get("name"), sha=run.get("head_sha"), status=run.get("status"),
                       conclusion=run.get("conclusion"), url=run.get("html_url"))
    return {k: v for k, v in out.items() if v not in (None, "")}


def record_evidence(event, data, actor):
    """A check's result, as evidence for the commit it ran on."""
    repo = (data.get("repository") or {}).get("full_name", "?")
    if event == "status":
        name, sha, state, url = data.get("context"), data.get("sha"), data.get("state"), data.get("target_url")
    elif event == "workflow_run" and data.get("action") == "completed":
        run = data["workflow_run"]
        name, sha, state, url = run.get("name"), run.get("head_sha"), run.get("conclusion"), run.get("html_url")
    else:
        return
    if not (name and sha):
        return
    Evidence.objects.update_or_create(
        claim=f"{repo}: {name} passes", commit=sha,
        defaults={"result": RESULTS.get(state, Evidence.Result.UNKNOWN), "check_run": url or "",
                  "stale_when": "the code at this commit changes", "actor": actor})


@csrf_exempt
@require_POST
def webhook(request):
    if not signed(request):
        return JsonResponse({"error": "bad or missing signature"}, status=401)
    if len(request.body) > settings.MAX_WEBHOOK_BYTES:
        return JsonResponse({"error": "too large"}, status=413)
    try:
        data = json.loads(request.body)
    except ValueError:
        return JsonResponse({"error": "not JSON"}, status=400)

    delivery = request.headers.get("X-Gitea-Delivery", "")
    if delivery and LogEntry.objects.filter(details__delivery=delivery).exists():
        return HttpResponse(status=204)

    event = request.headers.get("X-Gitea-Event-Type") or request.headers.get("X-Gitea-Event", "unknown")
    sender = (data.get("sender") or {}).get("login") or "gitea"
    actor = f"gitea:{sender}"
    details = summary(request.headers.get("X-Gitea-Event", event), data)
    if delivery:
        details["delivery"] = delivery
    action = f".{data['action']}" if isinstance(data.get("action"), str) else ""
    LogEntry.objects.create(event=f"gitea.{event}{action}"[:100], actor=actor[:100], details=details)
    record_evidence(request.headers.get("X-Gitea-Event", event), data, actor[:100])
    return HttpResponse(status=204)
