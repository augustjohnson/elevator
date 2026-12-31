"""The five records of version 0.1 (docs/plan.md, "Records to store"), and
reports from workflows.

Every record stores who acted and when. Log entries are added, never edited
or deleted: the model refuses, and so does the database itself (migration
0002), so the rule holds whatever code touches it.
"""
from django.db import models


class Stamped(models.Model):
    actor = models.CharField(max_length=100, help_text="Who acted: the owner, a job, or the system.")
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        abstract = True


class Task(Stamped):
    class Status(models.TextChoices):
        OPEN = "open"
        DONE = "done"
        STOPPED = "stopped"

    goal = models.TextField()
    out_of_scope = models.TextField(blank=True)
    budget = models.CharField(max_length=200, blank=True)
    repo = models.CharField(max_length=200, help_text="In Gitea, as owner/name.")
    status = models.CharField(max_length=20, choices=Status, default=Status.OPEN)
    model = models.CharField(max_length=100, blank=True, help_text="The model the task used.")

    def __str__(self):
        return self.goal[:80]


class Question(Stamped):
    task = models.ForeignKey(Task, on_delete=models.PROTECT, related_name="questions")
    text = models.TextField()
    options = models.JSONField(default=list, blank=True)
    recommendation = models.TextField(blank=True)
    cost_of_being_wrong = models.TextField(blank=True)
    can_be_undone = models.BooleanField(null=True)
    answer = models.TextField(blank=True)
    reason = models.TextField(blank=True)
    answered = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return self.text[:80]


class Grant(Stamped):
    """This task may do this action to this target until this time."""

    task = models.ForeignKey(Task, on_delete=models.PROTECT, related_name="grants")
    action = models.CharField(max_length=100)
    target = models.CharField(max_length=200)
    expires = models.DateTimeField(null=True, blank=True, help_text="Empty: when the task ends.")
    question = models.ForeignKey(Question, on_delete=models.PROTECT, null=True, blank=True,
                                 help_text="The question whose answer created it.")

    def __str__(self):
        return f"{self.task_id} may {self.action} {self.target}"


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
