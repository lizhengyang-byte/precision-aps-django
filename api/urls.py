"""API 路由。所有业务接口挂在 /api 下，页面与静态资源由 web 提供。"""

from django.urls import path

from api import views
from api.capacity_site import SiteCapacityView

urlpatterns = [
    path("state", views.StateView.as_view()),
    path("solve", views.SolveView.as_view()),
    path("versions", views.VersionsView.as_view()),
    path("diff", views.DiffView.as_view()),
    path("plan/<int:version_id>/<str:action>", views.PlanActionView.as_view()),
    path("assignments/<int:assignment_id>/move", views.MoveView.as_view()),
    path("assignments/<int:assignment_id>/report", views.ReportView.as_view()),
    path("scan", views.ScanView.as_view()),
    path("telemetry", views.TelemetryView.as_view()),
    path("dispatch", views.DispatchView.as_view()),
    path("oee", views.OeeView.as_view()),
    path("capacity", views.CapacityView.as_view()),
    path("capacity/site", SiteCapacityView.as_view()),
    path("master", views.MasterView.as_view()),
    path("orders", views.OrderView.as_view()),
    path("orders/<str:code>", views.OrderView.as_view()),
    path("orders/<str:code>/split", views.SplitView.as_view()),
    path("audits", views.AuditsView.as_view()),
]
