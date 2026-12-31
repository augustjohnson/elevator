#!/usr/bin/env python3
"""Elevator's runner, in the worker VM: runs the app's tasks with Claude Code.

It asks the app for work (app/core/tasks_api.py) with the worker job's token,
clones the task's repo, and runs a session with the Claude Agent SDK. The app
writes the prompt and the house rules; this only runs them.

A session pauses by ending its turn: after asking the owner something
(ask_owner), or when an action outside the house rules is refused and the
owner is asked about it. The app marks the task waiting; once the owner
answers, the task comes back here as a resume of the same session.

The session also gets two Gitea tools, run here with the worker's own Gitea
token (from ~/.git-credentials) so the agent never handles it: merge_pull
merges the task's pull request, which Gitea refuses in a gated repo, and
create_repo makes a repo in the organization, which the owner is asked about
first because the house rules don't allow it.

Settings come from /etc/elevator/env (bin/elevator-grants): ELEVATOR_API and
ELEVATOR_TOKEN for the app, and the model proxy and its token for Claude Code.
"""
import asyncio
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from claude_agent_sdk import (
    ClaudeAgentOptions,
    ClaudeSDKClient,
    PermissionResultAllow,
    PermissionResultDeny,
    ResultMessage,
    create_sdk_mcp_server,
    tool,
)

API = os.environ.get("ELEVATOR_API", "")
TOKEN = os.environ.get("ELEVATOR_TOKEN", "")
GITEA = os.environ.get("ELEVATOR_GITEA", "http://elevator.lan:3000")
ORG = os.environ.get("ELEVATOR_ORG", "default")
CLAUDE = "/usr/local/bin/claude"
TASKS = Path.home() / "tasks"
POLL_SECONDS = 10

ASK_OWNER_SCHEMA = {
    "type": "object",
    "properties": {
        "question": {"type": "string", "description": "What you need decided."},
        "options": {"type": "array", "items": {"type": "string"}, "description": "The choices, if there are some."},
        "recommendation": {"type": "string", "description": "What you'd do, and why."},
        "cost_of_being_wrong": {"type": "string", "description": "What happens if the choice turns out wrong."},
        "can_be_undone": {"type": "boolean", "description": "Whether the choice can be undone later."},
    },
    "required": ["question"],
}

MERGE_PULL_SCHEMA = {
    "type": "object",
    "properties": {"number": {"type": "integer", "description": "The pull request's number."}},
    "required": ["number"],
}

CREATE_REPO_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "description": "The new repo's name, without the organization."},
        "description": {"type": "string", "description": "One line on what it's for."},
    },
    "required": ["name", "description"],
}


def log(msg):
    print(f"elevator-runner: {msg}", flush=True)


def api(path, data=None):
    request = urllib.request.Request(
        f"{API}/{path}", data=json.dumps(data or {}).encode(), method="POST",
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read())


def gitea_token():
    """The worker's Gitea token, from git's credential store."""
    host = urllib.parse.urlsplit(GITEA).netloc
    for line in (Path.home() / ".git-credentials").read_text().splitlines():
        url = urllib.parse.urlsplit(line)
        if urllib.parse.unquote(url.netloc.rpartition("@")[2]) == host and url.password:
            return urllib.parse.unquote(url.password)
    raise RuntimeError(f"no Gitea token for {host} in ~/.git-credentials")


def gitea(method, path, data=None):
    """Gitea's API as the worker. Raises RuntimeError with Gitea's message."""
    request = urllib.request.Request(
        f"{GITEA}/api/v1{path}", method=method, data=json.dumps(data).encode() if data is not None else None,
        headers={"Authorization": f"token {gitea_token()}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = response.read()
            return json.loads(body) if body.strip() else None
    except urllib.error.HTTPError as e:
        try:
            message = json.loads(e.read()).get("message", "")
        except ValueError:
            message = ""
        raise RuntimeError(f"Gitea said {e.code}: {message}".rstrip(": ")) from None


def text(message, error=False):
    return {"content": [{"type": "text", "text": message}], **({"is_error": True} if error else {})}


def merge_pull(repo, number, head):
    """Merge the pull request if it's open and its head is head (this clone's)."""
    pr = gitea("GET", f"/repos/{repo}/pulls/{number}")
    if pr["state"] != "open":
        return text(f"{repo}#{number} isn't open.", error=True)
    if pr["head"]["sha"] != head:
        return text(f"{repo}#{number}'s head is {pr['head']['sha'][:10]}, not this clone's {head[:10]}. "
                    "Merge only your own pull request, once it has your latest commit.", error=True)
    try:
        gitea("POST", f"/repos/{repo}/pulls/{number}/merge",
              {"Do": "merge", "head_commit_id": head, "MergeTitleField": f"Merge pull request #{number}"})
    except RuntimeError as e:
        return text(f"Gitea didn't merge {repo}#{number} ({e}). If the repo is gated, only the owner's grant "
                    "merges it, on Elevator's Pull requests page: leave it open, and say so when you finish.",
                    error=True)
    return text(f"Merged {repo}#{number}.")


def create_repo(name, description, folder):
    repo = gitea("POST", f"/orgs/{ORG}/repos", {"name": name, "description": description, "private": True,
                                                 "auto_init": True, "readme": "Default", "default_branch": "main"})
    return text(f"Made {repo['full_name']}, with a README on main: {repo['html_url']}. Clone it into this "
                f"task's folder for new repos to work in it: git clone {GITEA}/{repo['full_name']}.git {folder / name}")


def checkout(task):
    """The task's own clone, on its branch. A resume reuses it."""
    path = TASKS / f"task-{task['id']}"
    if not (path / ".git").exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "-q", f"{GITEA}/{task['repo']}.git", str(path)], check=True)
        subprocess.run(["git", "-C", str(path), "switch", "-q", "-c", task["branch"]], check=True)
    return path


async def run(task):
    pk = task["id"]

    @tool("ask_owner", "Ask Elevator's owner a question, then end your turn: you're resumed with the answer.",
          ASK_OWNER_SCHEMA)
    async def ask_owner(args):
        q = api(f"tasks/{pk}/questions", args)
        return {"content": [{"type": "text", "text": (
            f"Asked the owner (question {q['id']}). End your turn now. You'll be resumed in this session "
            "with the answer, maybe hours from now.")}]}

    @tool("merge_pull", "Merge this task's pull request into its base branch, in Gitea. Gated repos refuse it.",
          MERGE_PULL_SCHEMA)
    async def merge_pull_tool(args):
        head = subprocess.run(["git", "-C", str(TASKS / f"task-{pk}"), "rev-parse", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
        try:
            return merge_pull(task["repo"], args["number"], head)
        except RuntimeError as e:
            return text(str(e), error=True)

    @tool("create_repo", f"Create a private repo in Gitea's {ORG} organization, with a README on main. "
          "The owner is asked first.", CREATE_REPO_SCHEMA)
    async def create_repo_tool(args):
        try:
            return create_repo(args["name"], args["description"], new_repos)
        except RuntimeError as e:
            return text(f"Gitea didn't make the repo: {e}", error=True)

    async def can_use_tool(tool_name, input_data, context):
        # Only actions the house rules don't allow get here.
        r = api(f"tasks/{pk}/permission", {"tool": tool_name, "input": input_data})
        if r.get("allowed"):
            return PermissionResultAllow(updated_input=input_data)
        return PermissionResultDeny(interrupt=True, message=(
            "The house rules don't allow this, so the owner has been asked about this exact action "
            f"(question {r['question']}). End your turn now; you'll be resumed with the answer."))

    new_repos = TASKS / f"task-{pk}-repos"  # where repos made by create_repo are cloned
    new_repos.mkdir(parents=True, exist_ok=True)
    result, is_error, session = "", False, task.get("session_id") or ""
    try:
        options = ClaudeAgentOptions(
            cwd=str(checkout(task)),
            add_dirs=[str(new_repos)],
            cli_path=CLAUDE,
            resume=session or None,
            allowed_tools=task["allowed_tools"],
            can_use_tool=can_use_tool,
            permission_mode="default",
            mcp_servers={"elevator": create_sdk_mcp_server(name="elevator", version="1.0.0", tools=[ask_owner, merge_pull_tool, create_repo_tool])},
            system_prompt={"type": "preset", "preset": "claude_code", "append": task["rules"]},
        )
        async with ClaudeSDKClient(options=options) as client:
            await client.query(task["prompt"])
            async for message in client.receive_response():
                data = getattr(message, "data", None)
                sid = getattr(message, "session_id", None) or (data.get("session_id") if isinstance(data, dict) else None)
                if sid and sid != session:
                    session = sid
                    api(f"tasks/{pk}/session", {"session_id": sid})
                if isinstance(message, ResultMessage):
                    result, is_error = message.result or "", message.is_error
    except Exception as e:  # noqa: BLE001 - any failure ends the task, with why
        result, is_error = f"The session failed: {type(e).__name__}: {e}", True
        log(f"task {pk}: {result}")
    status = api(f"tasks/{pk}/done", {"result": result, "is_error": is_error, "session_id": session})["status"]
    log(f"task {pk}: {status}")


def main():
    if not (API and TOKEN):
        log("ELEVATOR_API and ELEVATOR_TOKEN aren't set")
        return 1
    while True:
        try:
            api("runner/started")
            break
        except (OSError, urllib.error.URLError) as e:
            log(f"can't reach the app yet: {e}")
            time.sleep(30)
    log("waiting for tasks")
    while True:
        try:
            task = api("tasks/next")["task"]
        except (OSError, urllib.error.URLError, ValueError) as e:
            log(f"can't reach the app: {e}")
            time.sleep(30)
            continue
        if not task:
            time.sleep(POLL_SECONDS)
            continue
        log(f"task {task['id']}: {task['action']}")
        asyncio.run(run(task))


if __name__ == "__main__":
    sys.exit(main())
