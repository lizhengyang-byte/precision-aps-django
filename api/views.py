"""JSON 接口：排产、版本治理、甘特图调整、报工/扫码、数采、OEE、产能与审计。"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta

from django.conf import settings
from django.http import JsonResponse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from core.models import AuditLog, Material, Product, Site, WorkCenter, Worker
from execution.services import dispatch as dispatch_service
from execution.services import oee as oee_service
from execution.services import report as report_service
from execution.services import resolve_assignment
from integration.mqtt import handle_message
from planning import services
from planning.models import Assignment, Order, ScheduleVersion

log = logging.getLogger("aps.api")
ROLE_ORDER = {"viewer": 0, "operator": 1, "planner": 2, "admin": 3}


def role_of(user) -> str:
    profile = getattr(user, "profile", None)
    if profile:
        return profile.role
    return "admin" if user.is_superuser else "viewer"


def need(request, level="viewer"):
    if not request.user.is_authenticated:
        return JsonResponse({"detail": "未登录"}, status=401)
    if ROLE_ORDER.get(role_of(request.user), 0) < ROLE_ORDER[level]:
        return JsonResponse({"detail": f"需要 {level} 权限"}, status=403)
    return None


def body(request) -> dict:
    if not request.body:
        return {}
    try:
        return json.loads(request.body.decode("utf-8"))
    except Exception:
        return {}


class ApiView(View):
    level = "viewer"

    def dispatch(self, request, *args, **kwargs):
        denied = need(request, self.level)
        if denied:
            return denied
        return super().dispatch(request, *args, **kwargs)

    def json(self, data, status=200):
        return JsonResponse(data, status=status, safe=False, json_dumps_params={"ensure_ascii": False})


class StateView(ApiView):
    def get(self, request):
        version = services.current_version()
        data = services.serialize_version(version)
        data.update(role=role_of(request.user), user=request.user.username,
                    freeze_horizon_minutes=settings.FREEZE_HORIZON_MINUTES)
        data["workcenters"] = [{"id": w.id, "code": w.code, "name": w.name, "kind": w.kind, "site": w.site.code,
                                "outsource": w.is_outsource, "active": w.active}
                               for w in WorkCenter.objects.filter(active=True).select_related("site")]
        data["workers"] = [{"id": w.id, "name": w.name, "code": w.code, "site": w.site.code, "skills": w.skills}
                           for w in Worker.objects.filter(active=True).select_related("site")]
        return self.json(data)


class SolveView(ApiView):
    level = "planner"

    def post(self, request):
        payload = body(request)
        return self.json(services.run_schedule(
            strategy=payload.get("strategy", "auto"),
            time_limit=float(payload.get("time_limit") or settings.SOLVE_TIME_LIMIT),
            note=payload.get("note", ""), scope_site=payload.get("scope_site", ""),
            freeze=bool(payload.get("freeze", True)), actor=request.user))


class VersionsView(ApiView):
    def get(self, request):
        return self.json([services.serialize_version(v, with_assignments=False)
                          for v in ScheduleVersion.objects.order_by("-id")[:50]])


class DiffView(ApiView):
    def get(self, request):
        base, target = request.GET.get("base"), request.GET.get("target")
        if not base or not target:
            return self.json({"detail": "base/target 必填"}, status=400)
        return self.json(services.version_diff(int(base), int(target)))


class PlanActionView(ApiView):
    level = "planner"

    def post(self, request, version_id: int, action: str):
        targets = {"submit": "submitted", "approve": "approved", "reject": "rejected", "publish": "published"}
        if action == "rollback":
            result = services.rollback_to(version_id, request.user, body(request).get("note", ""))
        elif action not in targets:
            return self.json({"detail": "未知动作"}, status=400)
        else:
            version = services.get_version(version_id)
            if not version:
                return self.json({"detail": "版本不存在"}, status=404)
            result = services.transition(version, targets[action], request.user, body(request).get("note", ""))
        if not result.get("ok"):
            return self.json({"detail": result.get("reason")}, status=409)
        return self.json(result)


class MoveView(ApiView):
    level = "planner"

    def post(self, request, assignment_id: int):
        assignment = Assignment.objects.filter(id=assignment_id).select_related(
            "version", "order", "workcenter").first()
        if not assignment:
            return self.json({"detail": "工序不存在"}, status=404)
        payload = body(request)
        try:
            start = datetime.fromisoformat(payload["start"])
        except Exception:
            return self.json({"detail": "start 需为 ISO 时间"}, status=400)
        result = services.move_assignment(assignment, start, payload.get("workcenter"),
                                          payload.get("worker"), request.user)
        if not result.get("ok"):
            return self.json({"detail": result.get("reason")}, status=409)
        return self.json(result)


class ReportView(ApiView):
    level = "operator"

    def post(self, request, assignment_id: int):
        assignment = Assignment.objects.filter(id=assignment_id).first()
        if not assignment:
            return self.json({"detail": "工序不存在"}, status=404)
        payload = body(request)
        worker = Worker.objects.filter(id=payload.get("operator")).first() if payload.get("operator") else assignment.worker
        return self.json(report_service(assignment, payload.get("kind", "progress"), int(payload.get("good", 0)),
                                        int(payload.get("scrap", 0)), worker, payload.get("source", "manual"),
                                        payload.get("barcode", ""), payload.get("note", ""), request.user))


class ScanView(ApiView):
    level = "operator"

    def post(self, request):
        payload = body(request)
        assignment = resolve_assignment(payload.get("code", ""))
        if not assignment:
            return self.json({"detail": "扫码内容无法匹配到当前计划工序"}, status=404)
        if payload.get("workcenter") and payload["workcenter"] != assignment.workcenter.code:
            return self.json({"detail": f"扫错设备：应为 {assignment.workcenter.code}"}, status=409)
        worker = Worker.objects.filter(id=payload.get("operator")).first() if payload.get("operator") else assignment.worker
        return self.json(report_service(assignment, payload.get("kind", "finish"), int(payload.get("good", 0)),
                                        int(payload.get("scrap", 0)), worker, "barcode",
                                        payload.get("code", ""), payload.get("note", ""), request.user))


@method_decorator(csrf_exempt, name="dispatch")
class TelemetryView(ApiView):
    def dispatch(self, request, *args, **kwargs):
        token = request.headers.get("X-Device-Token", "")
        configured = getattr(settings, "DEVICE_TOKEN", "")
        if configured and token == configured:
            return View.dispatch(self, request, *args, **kwargs)
        return super().dispatch(request, *args, **kwargs)

    def post(self, request):
        result = handle_message(body(request))
        return self.json(result, status=200 if result.get("ok") else 400)


class DispatchView(ApiView):
    def get(self, request):
        return self.json(dispatch_service(request.GET.get("day")))


class OeeView(ApiView):
    def get(self, request):
        return self.json(oee_service())


class CapacityView(ApiView):
    def get(self, request):
        days = max(1, min(int(request.GET.get("days", 7)), 14))
        version = services.current_version()
        if not version:
            return self.json({"days": [], "summary": {}})
        rows = list(version.assignments.select_related("workcenter"))
        machines = sorted({a.workcenter.code for a in rows})
        today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        out = []
        for i in range(days):
            day = today + timedelta(days=i)
            util = {}
            for code in machines:
                busy = 0.0
                for a in rows:
                    if a.workcenter.code != code:
                        continue
                    start, end = max(a.start, day), min(a.end, day + timedelta(days=1))
                    if end > start:
                        busy += (end - start).total_seconds() / 60
                util[code] = round(min(1.0, busy / settings.SHIFT_MINUTES), 3)
            out.append({"date": day.date().isoformat(), "utilization": util})
        peak = max((max(d["utilization"].values()) for d in out), default=0)
        return self.json({"days": out, "summary": {"machines": machines, "peak": peak}})


class MasterView(ApiView):
    def get(self, request):
        return self.json({
            "sites": [{"code": s.code, "name": s.name, "subcontract": s.is_subcontract} for s in Site.objects.all()],
            "workcenters": [{"code": w.code, "kind": w.kind, "site": w.site.code} for w in WorkCenter.objects.all()],
            "workers": [{"code": w.code, "name": w.name, "skills": w.skills} for w in Worker.objects.all()],
            "products": [{"code": p.code, "family": p.family, "materials": p.materials} for p in Product.objects.all()],
            "orders": [{"code": o.code, "product": o.product.code, "site": o.site.code, "qty": o.qty,
                        "due": o.due_date.isoformat(timespec="minutes"), "status": o.status, "priority": o.priority,
                        "material_ready": (o.material_ready_at.isoformat(timespec="minutes")
                                           if o.material_ready_at else None)}
                       for o in Order.objects.select_related("product", "site")],
            "materials": [{"code": m.code, "stock": m.stock_qty, "lead_time": m.lead_time_hours}
                          for m in Material.objects.all()],
        })


class OrderView(ApiView):
    level = "planner"

    def post(self, request):
        payload = body(request)
        try:
            order = Order.objects.create(
                code=payload["code"], product_id=payload["product"], site_id=payload["site"],
                qty=int(payload.get("qty", 1)), due_date=datetime.fromisoformat(payload["due"]),
                priority=int(payload.get("priority", 2)), status="open")
        except Exception as exc:
            return self.json({"detail": f"建单失败：{exc}"}, status=400)
        return self.json({"ok": True, "code": order.code})

    def patch(self, request, code: str):
        payload = body(request)
        order = Order.objects.filter(code=code).first()
        if not order:
            return self.json({"detail": "订单不存在"}, status=404)
        for field, conv in (("qty", int), ("priority", int),
                            ("due", lambda v: datetime.fromisoformat(v)), ("status", str)):
            if field in payload:
                setattr(order, "due_date" if field == "due" else field, conv(payload[field]))
        order.save()
        return self.json({"ok": True})


class SplitView(ApiView):
    level = "planner"

    def post(self, request, code: str):
        order = Order.objects.filter(code=code).first()
        if not order:
            return self.json({"detail": "订单不存在"}, status=404)
        batches = services.split_order(order, int(body(request).get("batch_size", 0) or 0))
        return self.json({"ok": True, "batches": [b.code for b in batches]})


class AuditsView(ApiView):
    def get(self, request):
        limit = min(int(request.GET.get("limit", 50)), 200)
        return self.json([{"id": a.id, "actor": a.actor, "role": a.role, "action": a.action,
                           "target": a.target, "detail": a.detail,
                           "created_at": a.created_at.isoformat(timespec="seconds")}
                          for a in AuditLog.objects.all()[:limit]])


class HealthzView(View):
    def get(self, request):
        from django.db import connection
        try:
            connection.ensure_connection()
            db_ok = True
        except Exception:
            db_ok = False
        return JsonResponse({"status": "ok" if db_ok else "degraded", "db": db_ok,
                             "version": ScheduleVersion.objects.count()})
