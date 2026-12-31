from django.contrib import admin

from .grants import network_names
from .models import Evidence, Grant, Job, LogEntry, Question, Report, Task


@admin.register(Task)
class TaskAdmin(admin.ModelAdmin):
    list_display = ["goal", "repo", "status", "actor", "created"]
    list_filter = ["status", "repo"]


@admin.register(Question)
class QuestionAdmin(admin.ModelAdmin):
    list_display = ["text", "task", "answer", "answered"]


def log_grant(event, grant, user):
    LogEntry.objects.create(task=grant.task, event=event, actor=user.get_username(), details={
        "grant": grant.pk, "job": grant.job.name if grant.job else None, "action": grant.action,
        "target": grant.target, "expires": grant.expires.isoformat() if grant.expires else None})


class GrantChanges:
    """Grants are stamped with, and logged under, the person who changed them."""

    def save_grant(self, request, grant, change):
        grant.actor = request.user.get_username()
        grant.save()
        log_grant("grant.changed" if change else "grant.given", grant, request.user)

    def delete_grant(self, request, grant):
        log_grant("grant.taken_away", grant, request.user)
        grant.delete()


@admin.register(Grant)
class GrantAdmin(GrantChanges, admin.ModelAdmin):
    list_display = ["__str__", "job", "task", "action", "target", "expires", "actor"]
    list_filter = ["job", "action", "target"]
    exclude = ["actor"]

    def get_form(self, request, obj=None, **kwargs):
        names = network_names()
        if names:
            kwargs.setdefault("help_texts", {})["target"] = "Network grants: " + "; ".join(
                f"{n} ({d})" if d else n for n, d in sorted(names.items()))
        return super().get_form(request, obj, **kwargs)

    def save_model(self, request, obj, form, change):
        self.save_grant(request, obj, change)

    def delete_model(self, request, obj):
        self.delete_grant(request, obj)

    def delete_queryset(self, request, queryset):
        for grant in queryset:
            self.delete_grant(request, grant)


class GrantInline(admin.TabularInline):
    model = Grant
    fields = ["action", "target", "expires"]
    extra = 1


@admin.register(Job)
class JobAdmin(GrantChanges, admin.ModelAdmin):
    list_display = ["name", "description", "network_grants"]
    exclude = ["actor"]
    inlines = [GrantInline]

    @admin.display(description="Network grants")
    def network_grants(self, job):
        return ", ".join(g.target for g in job.grants.filter(action=Grant.Action.REACH)) or "gitea only"

    def save_model(self, request, obj, form, change):
        obj.actor = request.user.get_username()
        obj.save()
        LogEntry.objects.create(event="job.changed" if change else "job.added", actor=obj.actor,
                                details={"job": obj.name})

    def delete_model(self, request, obj):
        LogEntry.objects.create(event="job.removed", actor=request.user.get_username(), details={"job": obj.name})
        obj.delete()

    def save_formset(self, request, form, formset, change):
        for grant in formset.save(commit=False):
            grant.job = form.instance
            self.save_grant(request, grant, grant.pk is not None)
        for grant in formset.deleted_objects:
            self.delete_grant(request, grant)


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
