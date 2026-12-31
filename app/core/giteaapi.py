"""The app's own Gitea account (elevator), through Gitea's API.

It's an ordinary user with Write on each repo, and the only account allowed
to merge into protected branches: Gitea enforces who merges, and the app
decides whether (core/merging.py).
"""
import json
import urllib.error
import urllib.request

from django.conf import settings


class GiteaError(Exception):
    pass


def call(method, path, data=None):
    if not settings.GITEA_APP_TOKEN:
        raise GiteaError("GITEA_APP_TOKEN isn't set")
    request = urllib.request.Request(
        settings.GITEA_URL.rstrip("/") + "/api/v1" + path, method=method,
        data=json.dumps(data).encode() if data is not None else None,
        headers={"Authorization": f"token {settings.GITEA_APP_TOKEN}",
                 "Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            body = response.read()
            return json.loads(body) if body.strip() else None
    except urllib.error.HTTPError as e:
        raise GiteaError(f"Gitea said {e.code}: {e.read().decode(errors='replace')[:300]}")
    except urllib.error.URLError as e:
        raise GiteaError(f"can't reach Gitea: {e.reason}")


def repos():
    """Every repo the app's account can see, by name."""
    return call("GET", "/repos/search?limit=50&sort=alpha").get("data", [])


def merges(repo):
    """Who merges into repo's default branch: "worker" when it isn't protected
    (an open repo), "app" when it is and the app's account may merge (a gated
    repo, merged with the owner's grant), or "owner" when only the owner may."""
    if repo.get("empty"):
        return "worker"
    b = call("GET", f"/repos/{repo['full_name']}/branches/{repo['default_branch']}")
    if not b["protected"]:
        return "worker"
    return "app" if b["user_can_merge"] else "owner"


def open_pulls():
    """Open pull requests in every repo the app's account can write to."""
    pulls = []
    for repo in repos():
        pulls += call("GET", f"/repos/{repo['full_name']}/pulls?state=open&limit=50") or []
    return pulls


def pull(repo, number):
    return call("GET", f"/repos/{repo}/pulls/{number}")


def merge(repo, number, sha):
    """Merge, but only if the head is still sha: Gitea checks it as it merges."""
    call("POST", f"/repos/{repo}/pulls/{number}/merge",
         {"Do": "merge", "head_commit_id": sha, "MergeTitleField": f"Merge pull request #{number}"})
