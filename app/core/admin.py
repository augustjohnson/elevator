from django.contrib import admin

from .models import Evidence, Grant, LogEntry, Question, Report, Task


@admin.register(Task)
class TaskAdmin(admin.ModelAdmin):
    list_display = ["goal", "repo", "status", "actor", "created"]
    list_filter = ["status", "repo"]


@admin.register(Question)
class QuestionAdmin(admin.ModelAdmin):
    list_display = ["text", "task", "answer", "answered"]


@admin.register(Grant)
class GrantAdmin(admin.ModelAdmin):
    list_display = ["task", "action", "target", "expires", "actor"]


@admin.register(Evidence)
class EvidenceAdmin(admin.ModelAdmin):
    list_display = ["claim", "result", "commit", "task", "created"]
    list_filter = ["result"]


@admin.register(LogEntry)
class LogEntryAdmin(admin.ModelAdmin):
    """Read only: entries are added by the app, never edited or deleted."""

    list_display = ["created", "event", "actor", "task"]
    list_filter = ["event", "actor"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Report)
class ReportAdmin(admin.ModelAdmin):
    """Read only: reports come from workflows. Read them at /reports/."""

    list_display = ["name", "day", "job", "created"]
    list_filter = ["name", "job"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
