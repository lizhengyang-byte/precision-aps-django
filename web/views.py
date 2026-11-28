"""页面视图：看板与派工单。数据由前端调 /api 获取，页面只做首屏骨架。"""

from django.contrib.auth.decorators import login_required
from django.shortcuts import render


@login_required
def dashboard(request):
    return render(request, "gantt.html", {"username": request.user.username})


@login_required
def dispatch_page(request):
    return render(request, "dispatch.html", {"username": request.user.username})
