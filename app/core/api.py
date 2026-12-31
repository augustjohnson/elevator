"""The API that workflows call, signed in with their job's token.

A job's token can report a result. It can never grant anything or answer a
question (docs/plan.md, "Django and Gitea").
"""
import datetime as dt
import hashlib
import hmac
import json
from pathlib import Path

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .models import LogEntry, Report


def job_for(request):
    """The job whose token signed this request, or None."""
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return None
    presented = hashlib.sha256(auth[7:].strip().encode()).hexdigest()
    try:
        hashes = json.loads(Path(settings.JOB_TOKENS).read_text())
    except (OSError, ValueError):
        return None
    for job, digest in hashes.items():
        if hmac.compare_digest(presented, digest):
            return job
    return None


def error(status, message):
    return JsonResponse({"error": message}, status=status)


@csrf_exempt
@require_POST
def reports(request):
    job = job_for(request)
    if job is None:
        return error(401, "a job token is needed")
    if len(request.body) > settings.MAX_REPORT_BYTES:
        return error(413, "report too large")
    try:
        data = json.loads(request.body)
        name, body = data["name"], data["body"]
        if not (isinstance(name, str) and isinstance(body, str) and name.strip() and body.strip()):
            raise ValueError
        day = dt.date.fromisoformat(data["day"]) if data.get("day") else None
        run_url = data.get("run_url") or ""
        if not isinstance(run_url, str) or (run_url and not run_url.startswith(("http://", "https://"))):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        return error(400, 'send JSON: {"name": ..., "body": ..., "day": "YYYY-MM-DD", "run_url": ...}')

    report = Report.objects.create(job=job, actor=job, name=name[:100], day=day,
                                   body=body, run_url=run_url[:200])
    LogEntry.objects.create(event="report.received", actor=job,
                            details={"report": report.pk, "name": report.name,
                                     "day": str(day) if day else None})
    return JsonResponse({"id": report.pk}, status=201)
