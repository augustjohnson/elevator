"""Tasks: sessions that run in the worker, and the questions that pause them.

The runner in the worker (worker/runner.py) claims a task, runs a Claude Code
session on a fresh clone, and reports back. A session pauses in one of two
ways, and either way it ends its turn cleanly, so it survives a reboot:

- the agent asks the owner something (the ask_owner tool), or
- it tries an action the house rules don't allow, which becomes a permission
  question for that exact action.

The owner answers; the task is then resumed in the same session with the
answers (docs/plan.md, Permission rules: no answer means it waits, and an
approval covers one exact action).
"""
import hashlib
import json

from django.db import transaction
from django.utils import timezone

from .models import Grant, LogEntry, Question, Task

# What a session may do without asking: the plan's "Allowed from the start".
# Claude Code permission rules; anything else is asked about.
ALLOWED_TOOLS = [
    "Read", "Glob", "Grep", "Write", "Edit", "MultiEdit", "NotebookEdit", "TodoWrite",
    "Bash(git *)", "Bash(ls *)", "Bash(cat *)", "Bash(head *)", "Bash(tail *)", "Bash(wc *)",
    "Bash(grep *)", "Bash(find *)", "Bash(diff *)",
    "Bash(sh test.sh)", "Bash(python3 -m unittest*)", "Bash(python3 -m pytest*)", "Bash(pytest*)",
    "mcp__elevator__ask_owner", "mcp__elevator__merge_pull",
]

RULES = """\
You're working for Elevator's owner in a fenced-in worker. The owner isn't
watching this session.

How to work:
- Work only in this clone, on its branch. Commit with short, clear messages.
- Write and change files with the Write and Edit tools, not shell
  redirection. Run one shell command at a time, not chains with && or ;:
  the house rules check each command, so a chain needs the owner's approval.
- When it's ready, open a pull request with Gitea's AGit flow, then give its
  link. Its checks run on their own. Keep the title and description on one
  line each; push options can't hold newlines.
    git push origin HEAD:refs/for/main -o topic=BRANCH -o title="..." -o description="..."
- Once the work is done and you've shown it works, merge your pull request
  with the merge_pull tool, unless the goal says to leave it for review. A
  gated repo refuses: only the owner's grant merges there, so leave it open.
- If the task needs a new repo, make it with the create_repo tool (the owner
  is asked first), clone it where the tool says, and work there the same way.
- Don't change the checks that judge your work: .gitea/workflows/, tests,
  linter config or lockfiles. If the task needs that, ask.
- When you need a decision from the owner, call the ask_owner tool with the
  question, the options, your recommendation, the cost of being wrong, and
  whether it can be undone. Then end your turn at once: you'll be resumed in
  this session with the answer, maybe hours later.
- If an action is refused because the house rules don't allow it, the owner
  has been asked about that exact action. End your turn at once; you'll be
  resumed with the answer.
- You can reach only Gitea and the model; you can't install packages or
  fetch websites unless the owner allows it.
- Finish by saying what you changed, and what shows it works.
"""


def start_prompt(task):
    out = [f"Your task, in the repo {task.repo}, cloned here on the branch {task.branch}:", "", task.goal]
    if task.out_of_scope:
        out += ["", "Out of scope:", task.out_of_scope]
    return "\n".join(out)


def resume_prompt(task, questions):
    out = ["You're resumed. The owner answered:"]
    for q in questions:
        if q.kind == Question.Kind.PERMISSION:
            verdict = {"once": "allowed it, once", "task": "allowed it for the rest of this task",
                       "no": "said no"}.get(q.answer, q.answer)
            out.append(f"- Permission for {describe(q.action)}: the owner {verdict}.")
        else:
            out.append(f"- {q.text}\n  Answer: {q.answer}")
        if q.reason:
            out.append(f"  Their reason: {q.reason}")
    out += ["", "Carry on with the task. If something was refused, find another way, or stop and say why."]
    return "\n".join(out)


def describe(action):
    """A short, readable form of an exact tool action."""
    if not action:
        return "an action"
    tool, data = action.get("tool", "?"), action.get("input", {})
    if tool == "Bash":
        return f"running `{data.get('command', '')}`"
    if tool == "mcp__elevator__create_repo":
        return f"creating the repo {data.get('name', '?')} in Gitea ({data.get('description', '')})"
    if tool == "mcp__elevator__merge_pull":
        return f"merging pull request #{data.get('number', '?')}"
    if "file_path" in data:
        return f"{tool} on {data['file_path']}"
    return f"{tool} {json.dumps(data, sort_keys=True)[:200]}"


def action_key(tool, data):
    """A grant's target for one exact action: tool:<sha256 of tool and input>."""
    canonical = json.dumps({"tool": tool, "input": data}, sort_keys=True, separators=(",", ":"))
    return "tool:" + hashlib.sha256(canonical.encode()).hexdigest()


def log(task, event, actor, **details):
    LogEntry.objects.create(task=task, event=event, actor=actor, details=details)


def claim(worker):
    """The next task for the worker to start or resume, marked running."""
    with transaction.atomic():
        task = (Task.objects.select_for_update()
                .filter(status__in=[Task.Status.QUEUED, Task.Status.ANSWERED]).order_by("updated").first())
        if task is None:
            return None
        if task.status == Task.Status.QUEUED:
            action = "start"
            task.branch = task.branch or f"task-{task.pk}"
            prompt = start_prompt(task)
        else:
            action = "resume"
            answers = list(task.questions.filter(answered__isnull=False, delivered=False).order_by("pk"))
            prompt = resume_prompt(task, answers)
            Question.objects.filter(pk__in=[q.pk for q in answers]).update(delivered=True)
        task.status = Task.Status.RUNNING
        task.save()
    log(task, f"task.{'started' if action == 'start' else 'resumed'}", worker)
    return {"id": task.pk, "action": action, "repo": task.repo, "branch": task.branch,
            "session_id": task.session_id, "prompt": prompt,
            "rules": RULES.replace("BRANCH", task.branch), "allowed_tools": ALLOWED_TOOLS}


def finished(task, worker, result, is_error, session_id=""):
    """The session ended its turn: waiting if a question is open, else done."""
    if session_id:
        task.session_id = session_id
    task.result = result or task.result
    if task.status == Task.Status.STOPPED:
        pass
    elif task.open_questions.exists():
        task.status = Task.Status.WAITING
    else:
        task.status = Task.Status.FAILED if is_error else Task.Status.DONE
    task.save()
    log(task, f"task.{task.status}", worker, error=is_error)
    if task.status in (Task.Status.DONE, Task.Status.FAILED, Task.Status.STOPPED):
        end_grants(task)


def end_grants(task):
    """Grants end with the task."""
    task.grants.all().delete()


def ask(task, worker, data):
    q = Question.objects.create(
        task=task, kind=Question.Kind.ASK, actor=worker, text=str(data.get("question", ""))[:5000],
        options=[str(o)[:500] for o in data.get("options", [])][:10],
        recommendation=str(data.get("recommendation", ""))[:2000],
        cost_of_being_wrong=str(data.get("cost_of_being_wrong", ""))[:2000],
        can_be_undone=data.get("can_be_undone") if isinstance(data.get("can_be_undone"), bool) else None)
    log(task, "question.asked", worker, question=q.pk, kind="ask")
    return q


def permission(task, worker, tool, data):
    """Whether this exact action is allowed. If not, ask the owner."""
    key = action_key(tool, data)
    grant = task.grants.filter(action=Grant.Action.TOOL, target=key).first()
    if grant:
        log(task, "permission.allowed", worker, grant=grant.pk, action=describe({"tool": tool, "input": data}))
        if grant.once:
            grant.delete()
        return {"allowed": True}
    action = {"tool": tool, "input": data}
    q = task.open_questions.filter(kind=Question.Kind.PERMISSION, action=action).first()
    if q is None:
        q = Question.objects.create(
            task=task, kind=Question.Kind.PERMISSION, actor=worker, action=action,
            text=f"May the task do this: {describe(action)}?",
            options=["no", "once", "task"],
            cost_of_being_wrong="It's outside the house rules, so it wasn't allowed from the start.")
        log(task, "question.asked", worker, question=q.pk, kind="permission", action=describe(action))
    return {"allowed": False, "question": q.pk}


def answer(question, user, answer, reason):
    """The owner answers. A permission answer of once or task becomes a grant
    for that exact action. When no question is open, the task resumes."""
    actor = user.get_username()
    question.answer, question.reason, question.answered = answer, reason, timezone.now()
    question.save()
    task = question.task
    if question.kind == Question.Kind.PERMISSION and answer in ("once", "task"):
        a = question.action or {}
        Grant.objects.create(task=task, action=Grant.Action.TOOL, target=action_key(a.get("tool"), a.get("input")),
                             question=question, once=(answer == "once"), actor=actor)
    log(task, "question.answered", actor, question=question.pk, answer=answer)
    if task.status == Task.Status.WAITING and not task.open_questions.exists():
        task.status = Task.Status.ANSWERED
        task.save()


def recover(worker):
    """The worker restarted: tasks it was running resume where they were."""
    for task in Task.objects.filter(status=Task.Status.RUNNING):
        if task.session_id:
            task.status = Task.Status.ANSWERED
            Question.objects.create(task=task, kind=Question.Kind.ASK, actor="system", delivered=False,
                                    text="(The worker restarted while this task was running.)",
                                    answer="Carry on from where you were.", answered=timezone.now())
        else:
            task.status = Task.Status.QUEUED
        task.save()
        log(task, "task.recovered", worker)
