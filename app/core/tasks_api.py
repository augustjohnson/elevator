"""The API the runner in the worker calls (worker/runner.py), signed in with
the worker job's token. Only the job named in TASK_WORKER may use it."""
import json

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import tasks
from .api import job_for
from .models import Heartbeat, Task


def worker_only(view):
    @csrf_exempt
    @require_POST
    def wrapped(request, *args, **kwargs):
        job = job_for(request)
        if job is None:
            return JsonResponse({"error": "a job token is needed"}, status=401)
        if job != settings.TASK_WORKER:
            return JsonResponse({"error": f"only {settings.TASK_WORKER} runs tasks"}, status=403)
        try:
            data = json.loads(request.body or b"{}")
        except ValueError:
            return JsonResponse({"error": "not JSON"}, status=400)
        if not isinstance(data, dict):
            return JsonResponse({"error": "send a JSON object"}, status=400)
        return view(request, job, data, *args, **kwargs)
    return wrapped


@worker_only
def started(request, job, data):
    tasks.recover(job)
    return JsonResponse({"ok": True})


@worker_only
def next_task(request, job, data):
    Heartbeat.beat("runner")
    return JsonResponse({"task": tasks.claim(job)})


def running(pk):
    return get_object_or_404(Task, pk=pk)


@worker_only
def session(request, job, data, pk):
    task = running(pk)
    task.session_id = str(data.get("session_id", ""))[:100]
    task.save(update_fields=["session_id", "updated"])
    return JsonResponse({"ok": True})


@worker_only
def done(request, job, data, pk):
    task = running(pk)
    tasks.finished(task, job, str(data.get("result") or "")[:50000], bool(data.get("is_error")),
                   str(data.get("session_id", ""))[:100])
    return JsonResponse({"status": task.status})


@worker_only
def question(request, job, data, pk):
    q = tasks.ask(running(pk), job, data)
    return JsonResponse({"id": q.pk})


@worker_only
def permission(request, job, data, pk):
    tool, given = data.get("tool"), data.get("input")
    if not isinstance(tool, str) or not isinstance(given, dict):
        return JsonResponse({"error": 'send {"tool": ..., "input": {...}}'}, status=400)
    return JsonResponse(tasks.permission(running(pk), job, tool, given))
