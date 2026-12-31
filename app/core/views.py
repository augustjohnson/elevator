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
                     "grant": grant})
    return render(request, "core/pulls.html", {"rows": rows, "error": error})


def _act(request, owner, name, number, action):
    repo = f"{owner}/{name}"
    try:
        if action == "grant":
            merging.give(repo, number, request.POST.get("sha", ""), request.user)
            messages.success(request, f"Granted: the app may merge {repo}#{number} at this commit.")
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
def pull_merge(request, owner, name, number):
    return _act(request, owner, name, number, "merge")
