from django.contrib import admin
from django.http import HttpResponse
from django.urls import path
from django.views.generic import RedirectView

from core import api, gitea, views

urlpatterns = [
    path("", RedirectView.as_view(url="/reports/")),
    path("reports/", views.report_list, name="reports"),
    path("reports/<int:pk>/", views.report_detail, name="report"),
    path("pulls/", views.pulls, name="pulls"),
    path("pulls/<str:owner>/<str:name>/<int:number>/grant/", views.pull_grant, name="pull-grant"),
    path("pulls/<str:owner>/<str:name>/<int:number>/merge/", views.pull_merge, name="pull-merge"),
    path("api/reports", api.reports),
    path("api/gitea", gitea.webhook),
    path("admin/", admin.site.urls),
    path("health/", lambda request: HttpResponse("ok", content_type="text/plain")),
]
