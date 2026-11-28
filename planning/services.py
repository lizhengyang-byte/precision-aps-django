"""排产服务：物料齐套、拆批、求解落库、甘特图手工调整校验与计划治理。"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import datetime, timedelta

from django.conf import settings
from django.db import transaction

from core.models import AuditLog, Material, Routing
from planning import engine
from planning.engine import ShopCalendar, build_problem, setup_minutes, solve_cpsat, solve_heuristic
from planning.models import Assignment, Order, ScheduleVersion

log = logging.getLogger("aps.planning")


# ---------------------------------------------------------------- 物料与拆批
def allocate_materials(orders=None) -> int:
    """按交期顺序扣减库存并写回齐套时间；缺料订单按最长缺料提前期顺延。"""
    now = datetime.now().replace(second=0, microsecond=0)
    if orders is None:
        orders = Order.objects.filter(status__in=["open", "scheduled"])
    else:
        orders = Order.objects.filter(id__in=[o.id for o in orders])
    orders = orders.order_by("due_date", "priority")
    booked: dict[str, float] = defaultdict(float)
    touched = 0
    for order in orders:
        need_total: dict[str, float] = defaultdict(float)
        for item in order.product.materials or []:
            need_total[item.get("code")] += float(item.get("qty_per", 1)) * order.qty
        ready = order.release_at or now
        for code, need in need_total.items():
            mat = Material.objects.filter(code=code).first()
            if not mat:
                continue
            available = mat.stock_qty - booked[code]
            if available < need:
                ready = max(ready, now + timedelta(hours=mat.lead_time_hours))
            booked[code] += need
        order.material_ready_at = ready
        order.save(update_fields=["material_ready_at"])
        touched += 1
    return touched


def split_order(order: Order, batch_size: int) -> list[Order]:
    """按批量拆单：拆出的子订单继承交期/优先级，物料按批次顺序消耗。"""
    if batch_size <= 0 or order.qty <= batch_size:
        return [order]
    batches = []
    remaining = order.qty
    no = 1
    while remaining > 0:
        qty = min(batch_size, remaining)
        batches.append(Order.objects.create(
            code=f"{order.code}-B{no}", product=order.product, site=order.site, qty=qty,
            due_date=order.due_date, priority=order.priority, status="open",
            release_at=order.release_at, parent=order, batch_no=no, source=order.source,
        ))
        remaining -= qty
        no += 1
    order.status = "split"
    order.save(update_fields=["status"])
    allocate_materials(batches)
    return batches


# ---------------------------------------------------------------- 求解
def _advise(problem) -> dict:
    tasks = problem.tasks
    if not tasks:
        return {"strategy": "balanced", "reason": "无待排任务", "weights": {}}
    families = len({t.family for t in tasks})
    urgent = sum(1 for t in tasks if t.priority == 3)
    tight = sum(1 for t in tasks if t.due_wm < problem.calendar.to_wm(datetime.now()) + 720)
    if families >= 4 and tight >= 3:
        return {"strategy": "changeover", "reason": f"{families} 个产品族且 {tight} 道工序在 12 小时内到期，先减少换型",
                "weights": {"tardiness": 80, "makespan": 2, "start": 1}}
    if urgent >= 2:
        return {"strategy": "due_date", "reason": f"{urgent} 道紧急工序，优先保交期",
                "weights": {"tardiness": 160, "makespan": 1, "start": 1}}
    return {"strategy": "balanced", "reason": "交期与产能均衡", "weights": {"tardiness": 100, "makespan": 2, "start": 1}}


def run_schedule(strategy: str = "auto", time_limit: float | None = None, note: str = "",
                 scope_site: str = "", freeze: bool = True, actor=None) -> dict:
    time_limit = time_limit or settings.SOLVE_TIME_LIMIT
    allocate_materials()  # 每次排产前按最新库存重算齐套时间
    latest = current_version()
    preview = build_problem(None, scope_site=scope_site or None)
    advice = _advise(preview)
    if strategy == "auto":
        strategy = advice["strategy"]
    weights = advice["weights"]
    problem = build_problem(None, scope_site=scope_site or None,
                            freeze_version=latest if freeze else None)

    if strategy == "changeover":
        result = solve_heuristic(problem, group_families=True)
    else:
        result = solve_cpsat(problem, weights=weights, time_limit=time_limit)
        if not result or not result.get("assignments"):
            fallback = solve_heuristic(problem)
            fallback["status"] = f"{(result or {}).get('status', 'NO_SOLVER')}→HEURISTIC"
            result = fallback
    engine.apply_sequence_setup(problem, result["assignments"])
    metrics = engine.compute_metrics(problem, result["assignments"])

    version = ScheduleVersion.objects.create(
        strategy=strategy, solver=result["solver"], status="ok",
        time_limit=time_limit, solve_seconds=result.get("solve_seconds", 0),
        horizon_start=problem.calendar.start, note=note,
        parent=latest, scope=f"site:{scope_site}" if scope_site else "global",
        metrics={"kpis": metrics["kpis"], "orders": metrics["orders"],
                 "tardy_orders": metrics["tardy_orders"], "unscheduled": metrics["unscheduled"],
                 "warnings": metrics["warnings"], "advice": advice,
                 "freeze_horizon_minutes": settings.FREEZE_HORIZON_MINUTES if freeze else 0,
                 "calendar": {"start": problem.calendar.start.isoformat(timespec="minutes"),
                              "windows": [[b.isoformat(timespec="minutes"), e.isoformat(timespec="minutes")]
                                          for b, e, _s, _e2 in problem.calendar.windows[:14]]}},
    )
    task_map = {t.key: t for t in problem.tasks}
    orders = {o.id: o for o in Order.objects.filter(id__in=[t.order_id for t in problem.tasks])}
    frozen_keys = {t.key for t in problem.tasks if t.fixed_start is not None}
    keep = {}
    if latest:
        for a in latest.assignments.select_related("order"):
            if a.status in ("doing", "done") or a.frozen:
                keep[f"{a.order.code}-{a.seq}"] = a
    rows = []
    for key, a in result["assignments"].items():
        t = task_map.get(key)
        if not t:
            continue
        wc = problem.workcenters[a["wc"]]
        old = keep.get(key)
        rows.append(Assignment(
            version=version, order=orders[t.order_id], seq=t.seq, op_name=t.name, process_type=t.process_type,
            workcenter=wc, worker=problem.workers.get(a["worker"]) if a.get("worker") else None,
            start=problem.calendar.to_dt(a["start"]), end=problem.calendar.to_dt(a["end"]),
            qty=t.qty, priority=t.priority,
            status=old.status if old else "planned",
            frozen=key in frozen_keys or bool(old and old.status in ("doing", "done")),
            setup_minutes=int(a.get("setup", 0)), is_outsource=bool(a.get("outsource")),
            good_qty=old.good_qty if old else 0, scrap_qty=old.scrap_qty if old else 0,
        ))
    Assignment.objects.bulk_create(rows)
    for order in orders.values():
        if order.status == "open":
            order.status = "scheduled"
    Order.objects.bulk_update(list(orders.values()), ["status"])
    AuditLog.record(actor, "schedule.solve", f"version#{version.id}",
                    {"strategy": strategy, "solver": version.solver, "assignments": len(rows)})
    log.info("plan solved: version=%s strategy=%s solver=%s assignments=%s",
             version.id, strategy, version.solver, len(rows))
    return serialize_version(version)


def apply_sequence_setup(problem, assignments):
    return engine.apply_sequence_setup(problem, assignments)


# ---------------------------------------------------------------- 版本
def current_version() -> ScheduleVersion | None:
    return ScheduleVersion.objects.order_by("-id").first()


def get_version(version_id: int) -> ScheduleVersion | None:
    return ScheduleVersion.objects.filter(id=version_id).first()


def serialize_assignment(a: Assignment) -> dict:
    return {
        "id": a.id,
        "order": a.order.code,
        "product": a.order.product.code,
        "family": a.order.product.family,
        "seq": a.seq,
        "op": a.op_name,
        "site": a.workcenter.site.code,
        "workcenter": a.workcenter.code,
        "workcenter_name": a.workcenter.name,
        "kind": a.workcenter.kind,
        "worker": a.worker.name if a.worker else "",
        "worker_id": a.worker_id,
        "start": a.start.isoformat(timespec="minutes"),
        "end": a.end.isoformat(timespec="minutes"),
        "qty": a.qty,
        "priority": a.priority,
        "status": a.status,
        "frozen": a.frozen,
        "setup": a.setup_minutes,
        "outsource": a.is_outsource,
        "manual": a.manual_moved,
        "good": a.good_qty,
        "scrap": a.scrap_qty,
    }


def serialize_version(version: ScheduleVersion | None, with_assignments: bool = True) -> dict:
    if version is None:
        return {}
    data = {
        "id": version.id, "strategy": version.strategy, "solver": version.solver,
        "status": version.status, "created_at": version.created_at.isoformat(timespec="seconds"),
        "solve_seconds": version.solve_seconds, "scope": version.scope, "note": version.note,
        "parent": version.parent_id, "metrics": version.metrics,
    }
    if with_assignments:
        data["assignments"] = [serialize_assignment(a) for a in version.assignments.select_related(
            "order__product", "workcenter__site", "worker").order_by("start", "workcenter__code")]
    return data


def version_diff(base_id: int, target_id: int) -> dict:
    base = get_version(base_id)
    target = get_version(target_id)
    if not base or not target:
        return {}
    bmap = {f"{a.order.code}-{a.seq}": a for a in base.assignments.select_related("order", "workcenter", "worker")}
    tmap = {f"{a.order.code}-{a.seq}": a for a in target.assignments.select_related("order", "workcenter", "worker")}
    added = [serialize_assignment(a) for k, a in tmap.items() if k not in bmap]
    removed = [serialize_assignment(a) for k, a in bmap.items() if k not in tmap]
    changed = []
    for key, a in tmap.items():
        b = bmap.get(key)
        if not b:
            continue
        if a.workcenter_id != b.workcenter_id or a.worker_id != b.worker_id or abs((a.start - b.start).total_seconds()) >= 600:
            changed.append({"task": key, "order": a.order.code, "op": a.op_name,
                            "before": {"workcenter": b.workcenter.code, "worker": b.worker.name if b.worker else "",
                                       "start": b.start.isoformat(timespec="minutes")},
                            "after": {"workcenter": a.workcenter.code, "worker": a.worker.name if a.worker else "",
                                      "start": a.start.isoformat(timespec="minutes")}})
    return {"base": base_id, "target": target_id, "added": added, "removed": removed, "changed": changed,
            "summary": {"added": len(added), "removed": len(removed), "changed": len(changed),
                        "kept": len(tmap) - len(added) - len(changed)}}


# ---------------------------------------------------------------- 甘特图手工调整
def _routing_for(assignment: Assignment) -> Routing | None:
    return Routing.objects.filter(product=assignment.order.product, seq=assignment.seq).first()


def validate_move(assignment: Assignment, new_start: datetime, wc_id: int | None = None,
                  worker_id: int | None = None, now: datetime | None = None) -> dict:
    """校验手工拖动：设备能力、人员技能、日历、同设备/同人冲突、工艺先后、换型间隔与冻结。"""
    now = now or datetime.now().replace(second=0, microsecond=0)
    if assignment.frozen or assignment.status in ("doing", "done"):
        return {"ok": False, "reason": "该工序已冻结或已开工，不能拖动"}
    target_wc = assignment.workcenter if not wc_id else assignment.workcenter.__class__.objects.filter(id=wc_id).first()
    if not target_wc:
        return {"ok": False, "reason": "设备不存在"}
    routing = _routing_for(assignment)
    if routing:
        allowed_kinds = {alt.get("kind", routing.process_type) for alt in routing.machines_for()}
        allowed_precision = max(int(alt.get("precision", routing.min_precision)) for alt in routing.machines_for())
        if target_wc.kind not in allowed_kinds or target_wc.precision > allowed_precision:
            return {"ok": False, "reason": f"{target_wc.code} 不满足该工序的工艺/精度要求"}
    worker = assignment.worker
    if worker_id:
        from core.models import Worker
        worker = Worker.objects.filter(id=worker_id).first()
    if routing and worker and worker.skills.get(routing.process_type, 0) < routing.required_level:
        return {"ok": False, "reason": f"{worker.name} 的 {routing.process_type} 技能等级不足"}

    duration = max(10, assignment.duration_minutes)
    calendar = ShopCalendar(now)
    start_wm = calendar.to_wm(new_start)
    placed_start, placed_end = calendar.place(start_wm, duration)
    new_start_dt = calendar.to_dt(placed_start)
    new_end_dt = calendar.to_dt(placed_end)

    # 同订单工艺先后（语义错误优先于资源冲突暴露）
    prev = assignment.version.assignments.filter(order=assignment.order, seq__lt=assignment.seq).order_by("-seq").first()
    nxt = assignment.version.assignments.filter(order=assignment.order, seq__gt=assignment.seq).order_by("seq").first()
    if prev and new_start_dt < prev.end:
        return {"ok": False, "reason": f"早于上道工序 {prev.op_name} 完工时间"}
    if nxt and new_end_dt > nxt.start:
        return {"ok": False, "reason": f"晚于下道工序 {nxt.op_name} 开工时间"}

    others = assignment.version.assignments.exclude(id=assignment.id).select_related("workcenter", "worker", "order")
    # 同设备/同人冲突
    for other in others:
        if other.workcenter_id == target_wc.id or (worker and other.worker_id == worker.id):
            if new_start_dt < other.end and new_end_dt > other.start:
                return {"ok": False, "reason": f"与 {other.order.code}-{other.seq}（{other.workcenter.code}）时间重叠"}

    # 换型间隔：取同设备前后相邻工序，要求留出 SetupRule 分钟
    same_wc = [o for o in others if o.workcenter_id == target_wc.id]
    before = [o for o in same_wc if o.end <= new_start_dt]
    after = [o for o in same_wc if o.start >= new_end_dt]
    prev_task = max(before, key=lambda o: o.end) if before else None
    next_task = min(after, key=lambda o: o.start) if after else None
    setup_in = 0
    if prev_task:
        setup_in = setup_minutes(target_wc.kind, target_wc.id, prev_task.order.product.family,
                                assignment.order.product.family)
        if (new_start_dt - prev_task.end).total_seconds() < setup_in * 60:
            return {"ok": False, "reason": f"与前一工序换型不足，需要 {setup_in} 分钟"}
    setup_out = 0
    if next_task:
        setup_out = setup_minutes(target_wc.kind, target_wc.id, assignment.order.product.family,
                                  next_task.order.product.family)
        if (next_task.start - new_end_dt).total_seconds() < setup_out * 60:
            return {"ok": False, "reason": f"与后一工序换型不足，需要 {setup_out} 分钟"}

    return {"ok": True, "start": new_start_dt, "end": new_end_dt,
            "setup": setup_in, "next_setup": setup_out,
            "workcenter": target_wc, "worker": worker}


def move_assignment(assignment: Assignment, new_start: datetime, wc_id=None, worker_id=None, actor=None) -> dict:
    check = validate_move(assignment, new_start, wc_id, worker_id)
    if not check["ok"]:
        return check
    with transaction.atomic():
        assignment.start = check["start"]
        assignment.end = check["end"]
        assignment.workcenter = check["workcenter"]
        assignment.worker = check["worker"]
        assignment.setup_minutes = check["setup"]
        assignment.manual_moved = True
        assignment.save(update_fields=["start", "end", "workcenter", "worker", "setup_minutes", "manual_moved"])
        nxt = assignment.version.assignments.filter(workcenter=assignment.workcenter, seq__gt=0).exclude(id=assignment.id)
        after = [a for a in nxt if a.start >= assignment.end]
        if after:
            first = min(after, key=lambda a: a.start)
            first.setup_minutes = check["next_setup"]
            first.save(update_fields=["setup_minutes"])
        AuditLog.record(actor, "plan.manual_move", f"assignment#{assignment.id}",
                        {"start": check["start"].isoformat(timespec="minutes"),
                         "workcenter": check["workcenter"].code})
    _refresh_metrics(assignment.version)
    return {"ok": True, "assignment": serialize_assignment(assignment)}


def _refresh_metrics(version: ScheduleVersion) -> None:
    rows = list(version.assignments.select_related("order"))
    on_time = 0
    orders = defaultdict(lambda: {"end": None, "due": None})
    for a in rows:
        cell = orders[a.order.code]
        cell["due"] = a.order.due_date
        cell["end"] = max(cell["end"], a.end) if cell["end"] else a.end
    for cell in orders.values():
        if cell["end"] and cell["end"] <= cell["due"]:
            on_time += 1
    kpis = dict(version.metrics.get("kpis", {}))
    kpis.update({"orders_total": len(orders), "orders_on_time": on_time,
                 "orders_late": len(orders) - on_time,
                 "on_time_rate": round(on_time / len(orders), 3) if orders else 1.0,
                 "changeovers": sum(1 for a in rows if a.setup_minutes),
                 "setup_minutes": sum(a.setup_minutes for a in rows),
                 "manual_moves": sum(1 for a in rows if a.manual_moved)})
    version.metrics = {**version.metrics, "kpis": kpis}
    version.save(update_fields=["metrics"])


# ---------------------------------------------------------------- 计划治理
_ALLOWED = {"ok": ["submitted"], "submitted": ["approved", "rejected"], "approved": ["published"],
            "rejected": ["submitted"], "published": ["archived"]}


def transition(version: ScheduleVersion, to: str, actor=None, note: str = "") -> dict:
    current = version.status
    if to not in _ALLOWED.get(current, []):
        return {"ok": False, "reason": f"状态 {current} 不能变更为 {to}"}
    if to == "published":
        for other in ScheduleVersion.objects.filter(status="published"):
            other.status = "archived"
            other.save(update_fields=["status"])
    version.status = to
    version.save(update_fields=["status"])
    AuditLog.record(actor, f"plan.{to}", f"version#{version.id}", {"from": current, "note": note})
    return {"ok": True, "version": serialize_version(version, with_assignments=False)}


def rollback_to(version_id: int, actor=None, note: str = "") -> dict:
    target = get_version(version_id)
    if not target:
        return {"ok": False, "reason": "版本不存在"}
    current = current_version()
    clone = ScheduleVersion.objects.create(
        strategy=target.strategy, solver=target.solver, status="published", time_limit=target.time_limit,
        solve_seconds=0, horizon_start=target.horizon_start, parent=current,
        note=f"回滚至 #{target.id} {note}".strip(), scope=target.scope, metrics=target.metrics)
    rows = []
    for a in target.assignments.select_related("order", "workcenter", "worker"):
        rows.append(Assignment(version=clone, order=a.order, seq=a.seq, op_name=a.op_name,
                               process_type=a.process_type, workcenter=a.workcenter, worker=a.worker,
                               start=a.start, end=a.end, qty=a.qty, priority=a.priority,
                               status=a.status, frozen=True, setup_minutes=a.setup_minutes,
                               is_outsource=a.is_outsource, good_qty=a.good_qty, scrap_qty=a.scrap_qty))
    Assignment.objects.bulk_create(rows)
    for other in ScheduleVersion.objects.filter(status="published").exclude(id=clone.id):
        other.status = "archived"
        other.save(update_fields=["status"])
    AuditLog.record(actor, "plan.rolled_back", f"version#{clone.id}", {"from": target.id, "note": note})
    return {"ok": True, "version": serialize_version(clone, with_assignments=False)}
