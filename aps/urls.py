"""项目路由：业务 API + 看板页面 + 登录 + 健康检查。"""

from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

from api.views import HealthzView
from web import views as web_views

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/", include("api.urls")),
    path("healthz", HealthzView.as_view()),
    path("login/", auth_views.LoginView.as_view(template_name="login.html"), name="login"),
    path("logout/", auth_views.LogoutView.as_view(next_page="/login/"), name="logout"),
    path("", web_views.dashboard, name="dashboard"),
    path("dispatch/", web_views.dispatch_page, name="dispatch"),
]
