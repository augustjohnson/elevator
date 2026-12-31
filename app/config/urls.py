from django.contrib import admin
from django.http import HttpResponse
from django.urls import path

from core import api, gitea, tasks_api, views

urlpatterns = [
    path("", views.overview, name="overview"),
    path("overview.json", views.overview_json, name="overview-json"),
    path("reports/", views.report_list, name="reports"),
    path("reports/<int:pk>/", views.report_detail, name="report"),
    path("pulls/", views.pulls, name="pulls"),
    path("pulls/<str:owner>/<str:name>/<int:number>/grant/", views.pull_grant, name="pull-grant"),
    path("pulls/<str:owner>/<str:name>/<int:number>/merge/", views.pull_merge, name="pull-merge"),
    path("pulls/<str:owner>/<str:name>/<int:number>/deny/", views.pull_deny, name="pull-deny"),
    path("api/reports", api.reports),
    path("api/gitea", gitea.webhook),
    path("api/runner/started", tasks_api.started),
    path("api/tasks/next", tasks_api.next_task),
    path("api/tasks/<int:pk>/session", tasks_api.session),
    path("api/tasks/<int:pk>/done", tasks_api.done),
    path("api/tasks/<int:pk>/questions", tasks_api.question),
    path("api/tasks/<int:pk>/permission", tasks_api.permission),
    path("tasks/", views.task_list, name="tasks"),
    path("tasks/<int:pk>/", views.task_detail, name="task"),
    path("tasks/<int:pk>/stop/", views.task_stop, name="task-stop"),
    path("questions/<int:pk>/answer/", views.question_answer, name="question-answer"),
    path("admin/", admin.site.urls),
    path("health/", lambda request: HttpResponse("ok", content_type="text/plain")),
]
