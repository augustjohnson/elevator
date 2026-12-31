import html

import markdown
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, render
from django.utils.safestring import mark_safe

from .models import Report


def render_markdown(text):
    """Markdown with every bit of HTML in it escaped first: reports carry text
    from the network, such as device names anyone can choose."""
    return mark_safe(markdown.markdown(html.escape(text, quote=False), extensions=["tables"]))


@login_required
def report_list(request):
    return render(request, "core/report_list.html", {"reports": Report.objects.all()[:100]})


@login_required
def report_detail(request, pk):
    report = get_object_or_404(Report, pk=pk)
    return render(request, "core/report_detail.html", {"report": report, "body": render_markdown(report.body)})


from django.contrib import messages
from django.contrib.auth.decorators import user_passes_test
from django.shortcuts import redirect
from django.views.decorators.http import require_POST

from . import giteaapi, merging

owner_only = user_passes_test(lambda u: u.is_active and u.is_superuser)


@owner_only
def pulls(request):
    try:
        found = giteaapi.open_pulls()
        error = None
    except giteaapi.GiteaError as e:
        found, error = [], str(e)
    rows = []
    for pr in found:
        repo, sha = pr["base"]["repo"]["full_name"], pr["head"]["sha"]
        checks = merging.evidence(repo, sha)
        grant = merging.live_grants(repo, pr["number"]).filter(target=merging.target(repo, pr["number"], sha)).first()
        rows.append({"repo": repo, "owner": repo.split("/")[0], "name": repo.split("/")[1], "pr": pr, "sha": sha,
                     "checks": checks, "passing": checks.filter(result="pass").exists() and not checks.filter(result="fail").exists(),
                     "grant": grant, "denied": merging.denial(repo, pr["number"], sha)})
    return render(request, "core/pulls.html", {"rows": rows, "error": error})


def _act(request, owner, name, number, action):
    repo = f"{owner}/{name}"
    try:
        if action == "grant":
            merging.give(repo, number, request.POST.get("sha", ""), request.user)
            messages.success(request, f"Granted: the app may merge {repo}#{number} at this commit.")
        elif action == "deny":
            merging.deny(repo, number, request.POST.get("sha", ""), request.user, request.POST.get("reason", "").strip())
            messages.success(request, f"Denied {repo}#{number} at this commit. A new commit will ask again.")
        else:
            merging.merge(repo, number, request.user)
            messages.success(request, f"Merged {repo}#{number}.")
    except (merging.Refused, giteaapi.GiteaError) as e:
        messages.error(request, f"{repo}#{number}: {e}")
    return redirect("pulls")


@owner_only
@require_POST
def pull_grant(request, owner, name, number):
    return _act(request, owner, name, number, "grant")


@owner_only
@require_POST
def pull_deny(request, owner, name, number):
    return _act(request, owner, name, number, "deny")


@owner_only
@require_POST
def pull_merge(request, owner, name, number):
    return _act(request, owner, name, number, "merge")


from . import tasks as task_logic
from .models import LogEntry, Question, Task


@owner_only
def task_list(request):
    if request.method == "POST":
        # Gitea shows a repo as "owner / name"; its names never have spaces.
        repo = "".join(request.POST.get("repo", "").split())
        goal = request.POST.get("goal", "").strip()
        if not (repo.count("/") == 1 and goal):
            messages.error(request, "A task needs a repo (owner/name) and a goal.")
        else:
            task = Task.objects.create(repo=repo, goal=goal, out_of_scope=request.POST.get("out_of_scope", "").strip(),
                                       actor=request.user.get_username())
            task_logic.log(task, "task.created", task.actor, repo=repo)
            return redirect("task", task.pk)
    try:
        found, error = giteaapi.repos(), None
    except giteaapi.GiteaError as e:
        found, error = [], str(e)
    repos = {}
    for r in found:
        try:
            merges = giteaapi.merges(r)
        except giteaapi.GiteaError:
            merges = None
        repos[r["full_name"]] = {"name": r["full_name"], "url": r["html_url"], "description": r["description"],
                                 "branch": r["default_branch"], "merges": merges, "tasks": []}
    for t in Task.objects.order_by("-updated")[:200]:
        repos.setdefault(t.repo, {"name": t.repo, "url": "", "description": "", "tasks": [], "gone": not error})
        repos[t.repo]["tasks"].append(t)
    # Repos with recent work first, then the rest by name.
    rows = sorted(repos.values(), key=lambda r: (not r["tasks"], -r["tasks"][0].updated.timestamp() if r["tasks"] else 0, r["name"]))
    return render(request, "core/task_list.html", {"repos": rows, "error": error, "picked": request.POST.get("repo", "")})


@owner_only
def task_detail(request, pk):
    task = get_object_or_404(Task, pk=pk)
    return render(request, "core/task_detail.html", {
        "task": task, "open": task.open_questions.order_by("pk"),
        "answered": task.questions.filter(answered__isnull=False).order_by("-answered"),
        "log": LogEntry.objects.filter(task=task).order_by("-created")[:50],
        "result": render_markdown(task.result) if task.result else ""})


@owner_only
@require_POST
def task_stop(request, pk):
    task = get_object_or_404(Task, pk=pk)
    if task.status not in (Task.Status.DONE, Task.Status.FAILED, Task.Status.STOPPED):
        task.status = Task.Status.STOPPED
        task.save()
        task_logic.end_grants(task)
        task_logic.log(task, "task.stopped", request.user.get_username())
    return redirect("task", pk)


@owner_only
@require_POST
def question_answer(request, pk):
    q = get_object_or_404(Question, pk=pk, answered__isnull=True)
    answer = request.POST.get("answer", "").strip()
    if q.kind == Question.Kind.PERMISSION and answer not in ("no", "once", "task"):
        messages.error(request, "Answer no, once, or for this task.")
    elif not answer:
        messages.error(request, "An answer is needed. Silence is never approval.")
    else:
        task_logic.answer(q, request.user, answer, request.POST.get("reason", "").strip())
    return redirect("task", q.task_id)


from django.http import JsonResponse

from . import overview as overview_logic


@owner_only
def overview(request):
    return render(request, "core/overview.html", {"ind": overview_logic.indicators()})


@owner_only
def overview_json(request):
    return JsonResponse(overview_logic.indicators())
