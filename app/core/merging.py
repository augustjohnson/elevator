"""Merging, the app's one protected action (docs/plan.md, step 6).

A merge needs a grant for that pull request at its exact head commit, and
passing evidence for that commit with none failing. A grant covers one
merge: it's used up when the merge happens, and a new commit needs a new
grant. Every merge and every refusal is logged.
"""
import datetime as dt

from django.utils import timezone

from . import giteaapi
from .models import Evidence, Grant, LogEntry

GRANT_HOURS = 24


class Refused(Exception):
    pass


def target(repo, number, sha):
    return f"{repo}#{number}@{sha}"


def live_grants(repo, number):
    now = timezone.now()
    return Grant.objects.filter(action=Grant.Action.MERGE, target__startswith=f"{repo}#{number}@").exclude(
        expires__lte=now)


def evidence(repo, sha):
    return Evidence.objects.filter(commit=sha, claim__startswith=f"{repo}: ")


def log(event, repo, number, actor, **details):
    LogEntry.objects.create(event=event, actor=actor, details={"repo": repo, "number": number, **details})


def give(repo, number, shown_sha, user):
    """Grant the merge of the commit the owner saw, if it's still the head."""
    actor = user.get_username()
    head = giteaapi.pull(repo, number)["head"]["sha"]
    if head != shown_sha:
        log("merge.grant_refused", repo, number, actor, shown=shown_sha, head=head,
            reason="the pull request changed since you looked")
        raise Refused("The pull request has new commits since you looked. Look again.")
    grant = Grant.objects.create(action=Grant.Action.MERGE, target=target(repo, number, head), actor=actor,
                                 expires=timezone.now() + dt.timedelta(hours=GRANT_HOURS))
    log("grant.given", repo, number, actor, grant=grant.pk, action="merge", target=grant.target,
        expires=grant.expires.isoformat())
    return grant


def denial(repo, number, sha):
    """The owner's denial of this exact commit, if any: the latest log entry
    saying so, unless a grant was given after it."""
    t = target(repo, number, sha)
    denied = LogEntry.objects.filter(event="merge.denied", details__target=t).order_by("-created").first()
    if denied is None:
        return None
    later = LogEntry.objects.filter(event="grant.given", details__target=t, created__gt=denied.created).exists()
    return None if later else denied


def deny(repo, number, shown_sha, user, reason):
    """Deny the merge of the commit the owner saw. A grant for it is taken
    back; a new commit asks again."""
    actor = user.get_username()
    head = giteaapi.pull(repo, number)["head"]["sha"]
    if head != shown_sha:
        raise Refused("The pull request has new commits since you looked. Look again.")
    t = target(repo, number, head)
    for grant in live_grants(repo, number).filter(target=t):
        log("grant.taken_away", repo, number, actor, grant=grant.pk, target=t)
        grant.delete()
    log("merge.denied", repo, number, actor, target=t, commit=head, reason=reason)


def merge(repo, number, user):
    """Merge if a grant covers the head commit and its evidence passes."""
    actor = user.get_username()
    head = giteaapi.pull(repo, number)["head"]["sha"]

    def refuse(reason, **details):
        log("merge.refused", repo, number, actor, head=head, reason=reason, **details)
        raise Refused(reason)

    grants = live_grants(repo, number)
    if not grants.exists():
        refuse("No grant to merge this pull request.")
    grant = grants.filter(target=target(repo, number, head)).first()
    if grant is None:
        refuse("The code changed after the grant: it covers another commit, not the head.",
               granted=[g.target.rsplit("@", 1)[1] for g in grants])
    checks = evidence(repo, head)
    if checks.filter(result=Evidence.Result.FAIL).exists():
        refuse("A check failed for this commit.")
    if not checks.filter(result=Evidence.Result.PASS).exists():
        refuse("No passing checks for this commit yet.")

    try:
        giteaapi.merge(repo, number, head)
    except giteaapi.GiteaError as e:
        refuse(f"Gitea didn't merge it: {e}")
    log("merge.done", repo, number, actor, commit=head, grant=grant.pk)
    log("grant.used", repo, number, actor, grant=grant.pk, target=grant.target)
    grant.delete()
