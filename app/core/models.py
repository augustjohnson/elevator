"""The five records of version 0.1 (docs/plan.md, "Records to store"), and
reports from workflows.

Every record stores who acted and when. Log entries are added, never edited
or deleted: the model refuses, and so does the database itself (migration
0002), so the rule holds whatever code touches it.
"""
import re

from django.db import models

# owner/repo#number@commit, the one commit a merge grant covers.
MERGE_TARGET = re.compile(r"[\w.-]+/[\w.-]+#\d+@[0-9a-f]{7,64}")


class Stamped(models.Model):
    actor = models.CharField(max_length=100, help_text="Who acted: the owner, a job, or the system.")
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        abstract = True


class Task(Stamped):
    """A piece of work a session does in the worker, from a goal.

    queued -> running -> done, or -> waiting (a question is open) -> answered
    -> running again, resuming the same session with the answer."""

    class Status(models.TextChoices):
        QUEUED = "queued"
        RUNNING = "running"
        WAITING = "waiting", "waiting for the owner"
        ANSWERED = "answered", "answered, to resume"
        DONE = "done"
        FAILED = "failed"
        STOPPED = "stopped"

    goal = models.TextField()
    out_of_scope = models.TextField(blank=True)
    budget = models.CharField(max_length=200, blank=True)
    repo = models.CharField(max_length=200, help_text="In Gitea, as owner/name.")
    status = models.CharField(max_length=20, choices=Status, default=Status.QUEUED)
    model = models.CharField(max_length=100, blank=True, help_text="The model the task used.")
    session_id = models.CharField(max_length=100, blank=True, help_text="The worker's session, for resuming.")
    branch = models.CharField(max_length=100, blank=True)
    result = models.TextField(blank=True, help_text="What the session said when it finished.")
    updated = models.DateTimeField(auto_now=True)

    @property
    def open_questions(self):
        return self.questions.filter(answered__isnull=True)

    def __str__(self):
        return self.goal[:80]


class Question(Stamped):
    class Kind(models.TextChoices):
        ASK = "ask", "a question from the agent"
        PERMISSION = "permission", "permission for an exact action"

    task = models.ForeignKey(Task, on_delete=models.PROTECT, related_name="questions")
    kind = models.CharField(max_length=20, choices=Kind, default=Kind.ASK)
    text = models.TextField()
    action = models.JSONField(null=True, blank=True, help_text="For permission: the exact tool and input.")
    options = models.JSONField(default=list, blank=True)
    recommendation = models.TextField(blank=True)
    cost_of_being_wrong = models.TextField(blank=True)
    can_be_undone = models.BooleanField(null=True)
    answer = models.TextField(blank=True)
    reason = models.TextField(blank=True)
    answered = models.DateTimeField(null=True, blank=True)
    delivered = models.BooleanField(default=False, help_text="Whether the session has been given the answer.")

    def __str__(self):
        return self.text[:80]


class Job(Stamped):
    """A worker that holds grants of its own: a VM or container, by its name,
    such as router-jobs. Its token is kept on the machine; see grants.py."""

    name = models.SlugField(max_length=40, unique=True, help_text="The worker VM or container's name.")
    description = models.TextField(blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Grant(Stamped):
    """This task (or job) may do this action to this target until this time."""

    class Action(models.TextChoices):
        REACH = "reach", "reach (a network grant)"
        MERGE = "merge", "merge (a pull request at one commit)"
        TOOL = "tool", "use a tool (one exact action)"

    task = models.ForeignKey(Task, on_delete=models.PROTECT, null=True, blank=True, related_name="grants")
    job = models.ForeignKey(Job, on_delete=models.CASCADE, null=True, blank=True, related_name="grants")
    action = models.CharField(max_length=100, choices=Action, default=Action.REACH)
    target = models.CharField(max_length=200, help_text="For reach: a name from network.toml. "
                              "For merge: owner/repo#number@commit.")
    expires = models.DateTimeField(null=True, blank=True,
                                   help_text="Empty: when the task ends, or for good for a job.")
    question = models.ForeignKey(Question, on_delete=models.PROTECT, null=True, blank=True,
                                 help_text="The question whose answer created it.")
    once = models.BooleanField(default=False, help_text="Used up by the first action it allows.")

    class Meta:
        constraints = [
            # A task's or a job's, or (for merges) the app's own: never both.
            models.CheckConstraint(condition=~models.Q(task__isnull=False, job__isnull=False),
                                   name="grant_not_for_both_a_task_and_a_job"),
        ]

    def clean(self):
        from django.core.exceptions import ValidationError

        from .grants import network_names

        if self.task_id is not None and self.job_id is not None:
            raise ValidationError("A grant is for a task or a job, not both.")
        if self.action == self.Action.TOOL:
            if self.task_id is None:
                raise ValidationError("A tool grant is for a task.")
            return
        if self.action == self.Action.MERGE:
            if not MERGE_TARGET.fullmatch(self.target):
                raise ValidationError({"target": "A merge grant names owner/repo#number@commit."})
            return
        if self.task_id is None and self.job_id is None:
            raise ValidationError("A network grant is for a task or a job.")
        names = network_names()
        if self.action == self.Action.REACH and names and self.target not in names:
            raise ValidationError({"target": f"No network grant named {self.target!r}. "
                                             f"There are: {', '.join(sorted(names))}."})

    def __str__(self):
        who = self.job or (f"task {self.task_id}" if self.task_id else "the app")
        until = f" until {self.expires:%Y-%m-%d %H:%M}" if self.expires else ""
        return f"{who} may {self.action} {self.target}{until}"


class Evidence(Stamped):
    class Result(models.TextChoices):
        PASS = "pass"
        FAIL = "fail"
        UNKNOWN = "unknown"

    task = models.ForeignKey(Task, on_delete=models.PROTECT, null=True, blank=True, related_name="evidence")
    claim = models.TextField()
    check_run = models.URLField(blank=True)
    commit = models.CharField(max_length=64, blank=True)
    result = models.CharField(max_length=20, choices=Result, default=Result.UNKNOWN)
    stale_when = models.TextField(blank=True, help_text="What makes this evidence stale.")

    class Meta:
        verbose_name_plural = "evidence"

    def __str__(self):
        return self.claim[:80]


class LogEntry(models.Model):
    task = models.ForeignKey(Task, on_delete=models.PROTECT, null=True, blank=True, related_name="log")
    event = models.CharField(max_length=100)
    details = models.JSONField(default=dict, blank=True)
    actor = models.CharField(max_length=100)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = "log entries"
        ordering = ["-created"]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise PermissionError("log entries are never edited")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError("log entries are never deleted")

    def __str__(self):
        return f"{self.created:%Y-%m-%d %H:%M} {self.event}"


class Report(Stamped):
    """A workflow's result, such as the daily router report. The actor is the
    job that sent it, known from its token."""

    job = models.CharField(max_length=100)
    name = models.CharField(max_length=100, help_text="Which report, such as router-daily.")
    day = models.DateField(null=True, blank=True)
    body = models.TextField(help_text="Markdown. Shown with all HTML escaped.")
    run_url = models.URLField(blank=True, help_text="The workflow run that made it.")

    class Meta:
        ordering = ["-created"]

    def __str__(self):
        return f"{self.name} {self.day or self.created:%Y-%m-%d}"


class Heartbeat(models.Model):
    """When a part of the system last checked in, such as the runner asking
    for work, so the overview can tell whether it's alive."""

    name = models.CharField(max_length=50, primary_key=True)
    seen = models.DateTimeField()

    @classmethod
    def beat(cls, name, every_seconds=20):
        from django.utils import timezone

        now = timezone.now()
        if not cls.objects.filter(name=name, seen__gte=now - timezone.timedelta(seconds=every_seconds)).exists():
            cls.objects.update_or_create(name=name, defaults={"seen": now})

    def __str__(self):
        return f"{self.name} {self.seen:%Y-%m-%d %H:%M:%S}"
