"""Grants, as the machine applies them.

The app decides which job gets which network grant. It writes the result to
jobs.json whenever a job or grant changes, and bin/elevator-grants on the
machine applies it: proxy rules, tokens, and each worker's settings. The app
never touches the fence itself, and never sees a job's token, only its hash.

bin/elevator-grants writes network-names.json, the names in network.toml, so
the app refuses a grant for a name that doesn't exist.
"""
import json
import os
from pathlib import Path

from django.conf import settings
from django.utils import timezone


def network_info():
    """{name: {description, hosts}} from network.toml, or {} if not written
    yet. (An older bin/elevator-grants wrote {name: description}.)"""
    try:
        data = json.loads(Path(settings.NETWORK_NAMES).read_text())
    except (OSError, ValueError):
        return {}
    return {name: (v if isinstance(v, dict) else {"description": v, "hosts": []}) for name, v in data.items()}


def network_names():
    """{name: description} from network.toml, or {} if not written yet."""
    return {name: v.get("description", "") for name, v in network_info().items()}


def export():
    """Every job and its network grants, for bin/elevator-grants."""
    from .models import Grant, Job

    jobs = {}
    for job in Job.objects.prefetch_related("grants"):
        jobs[job.name] = {"network": [
            {"name": g.target, "expires": g.expires.isoformat() if g.expires else None}
            for g in job.grants.all() if g.action == Grant.Action.REACH]}
    return {"written": timezone.now().isoformat(), "jobs": jobs}


def write_export():
    path = Path(settings.JOBS_EXPORT)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(export(), indent=2, sort_keys=True) + "\n")
    os.chmod(tmp, 0o640)
    os.replace(tmp, path)
