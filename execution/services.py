"""执行层服务：扫码报工、派工单、数采入库与实际节拍 OEE。"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from core.models import AuditLog, Routing
from execution.models import DowntimeEvent, Telemetry, WorkReport
from planning.models import Assignment, ScheduleVersion


# ---------------------------------------------------------------- 扫码 / 报工
def parse_barcode(code: str) -> dict:
    """支持 ORD|20261128-001|3 与 ASG|123 两种扫码内容。"""
    parts = [p.strip() for p in code.replace(":", "|").split("|") if p.strip()]
    if not parts:
        return {}
    if parts[0].upper() in ("ASG", "ASSIGNMENT") and len(parts) >= 2 and parts[1].isdigit():
        return {"assignment_id": int(parts[1])}
    if len(parts) >= 2:
        seq = int(parts[-1]) if parts[-1].isdigit() else None
        order_code = parts[1] if len(parts) >= 3 or parts[0].upper() == "ORD" else parts[0]
        return {"order_code": order_code, "seq": seq}
    return {"order_code": parts[0]}


def resolve_assignment(code: str, version: ScheduleVersion | None = None) -> Assignment | None:
    parsed = parse_barcode(code)
    if not parsed:
        return None
    version = version or ScheduleVersion.objects.order_by("-id").first()
    if not version:
        return None
    qs = version.assignments.select_related("order", "workcenter", "worker")
    if parsed.get("assignment_id"):
        return qs.filter(id=parsed["assignment_id"]).first()
    qs = qs.filter(order__code=parsed.get("order_code"))
    if parsed.get("seq"):
        qs = qs.filter(seq=parsed["seq"])
    return qs.first()


def report(assignment: Assignment, kind: str, good: int = 0, scrap: int = 0, operator=None,
           source: str = "manual", barcode: str = "", note: str = "", actor=None) -> dict:
    now = datetime.now().replace(second=0, microsecond=0)
    if kind == "start":
        assignment.status = "doing"
        assignment.actual_start = assignment.actual_start or now
    elif kind == "finish":
        assignment.status = "done"
        assignment.actual_start = assignment.actual_start or now
        assignment.actual_end = now
        assignment.good_qty = good or assignment.good_qty
        assignment.scrap_qty = scrap or assignment.scrap_qty
    else:
        assignment.good_qty += good
        assignment.scrap_qty += scrap
    assignment.save(update_fields=["status", "actual_start", "actual_end", "good_qty", "scrap_qty"])
    WorkReport.objects.create(assignment=assignment, kind=kind, good_qty=good, scrap_qty=scrap,
                              operator=operator, source=source, barcode=barcode, note=note)
    AuditLog.record(actor, f"report.{kind}", f"assignment#{assignment.id}",
                    {"good": good, "scrap": scrap, "source": source})
    return {"ok": True, "assignment": assignment.id, "status": assignment.status,
            "good": assignment.good_qty, "scrap": assignment.scrap_qty}


# ---------------------------------------------------------------- 数采
def ingest_telemetry(payload: dict, source: str = "mqtt") -> Telemetry | None:
    code = payload.get("workcenter") or payload.get("machine")
    if not code:
        return None
    from core.models import WorkCenter
    wc = WorkCenter.objects.filter(code=code).first()
    if not wc:
        return None
    ts = payload.get("ts")
    ts = datetime.fromisoformat(ts) if isinstance(ts, str) else (ts or datetime.now())
    state = payload.get("state", "running")
    if state not in dict(Telemetry.STATES):
        state = "running"
    row = Telemetry.objects.create(
        workcenter=wc, state=state, ts=ts, cycle_seconds=payload.get("cycle_seconds"),
        count=int(payload.get("count", 0)), source=source,
        raw={k: v for k, v in payload.items() if k not in ("ts",)},
    )
    if state == "down":
        DowntimeEvent.objects.get_or_create(workcenter=wc, start=ts,
                                           defaults={"reason": "设备上报故障", "source": source})
    elif state == "running":
        opened = wc.downtimes.filter(end__isnull=True).order_by("-start").first()
        if opened and opened.start <= ts:
            opened.end = ts
            opened.save(update_fields=["end"])
    return row


# ---------------------------------------------------------------- 派工单
def dispatch(day: str | None = None, version: ScheduleVersion | None = None) -> dict:
    version = version or ScheduleVersion.objects.order_by("-id").first()
    if not version:
        return {"date": day, "cards": [], "summary": {"tasks": 0, "overdue": 0, "changeovers": 0}}
    now = datetime.now()
    rows_all = list(version.assignments.select_related("order", "order__product", "workcenter", "worker"))
    if day:
        target = datetime.fromisoformat(day).date()
    else:
        # 计划可能从下个班次/下个工作日才开始（例如 19:40 后剩余班次不够一道工序），
        # 派工单默认应落到“计划里最近的可执行日”，而不是死取自然日导致空单。
        target = now.date()
        if not any(a.start.date() <= target <= a.end.date() for a in rows_all):
            planned = sorted({a.start.date() for a in rows_all})
            future = [d for d in planned if d >= target]
            if future:
                target = future[0]
            elif planned:
                target = planned[-1]
    rows = [a for a in rows_all if a.start.date() <= target <= a.end.date()]
    rows.sort(key=lambda a: (a.workcenter.code, a.start))
    cards = []
    for a in rows:
        cards.append({
            "id": a.id, "machine": a.workcenter.code, "machine_name": a.workcenter.name,
            "site": a.workcenter.site.code, "order": a.order.code, "product": a.order.product.code,
            "family": a.order.product.family, "op": a.op_name, "seq": a.seq,
            "operator": a.worker.name if a.worker else "外协",
            "qty": a.qty, "good": a.good_qty, "scrap": a.scrap_qty,
            "start": a.start.isoformat(timespec="minutes"), "end": a.end.isoformat(timespec="minutes"),
            "status": a.status, "frozen": a.frozen, "changeover": bool(a.setup_minutes),
            "setup": a.setup_minutes, "outsource": a.is_outsource,
            "overdue": a.status != "done" and a.end < now,
            "barcode": f"ASG|{a.id}",
        })
    return {"date": target.isoformat(), "version": version.id, "cards": cards,
            "summary": {"tasks": len(cards), "overdue": sum(1 for c in cards if c["overdue"]),
                        "changeovers": sum(1 for c in cards if c["changeover"]),
                        "outsource": sum(1 for c in cards if c["outsource"])}}


# ---------------------------------------------------------------- OEE（实际节拍口径）
def _planned_minutes(version: ScheduleVersion) -> dict[str, float]:
    out = defaultdict(float)
    for a in version.assignments.select_related("workcenter"):
        out[a.workcenter.code] += max(0.0, (a.end - a.start).total_seconds() / 60)
    return out


def _standard_minutes(assignment: Assignment) -> float:
    routing = Routing.objects.filter(product=assignment.order.product, seq=assignment.seq).first()
    per_piece = routing.std_minutes if routing else 1.0
    return per_piece * max(1, assignment.good_qty)


def oee(version: ScheduleVersion | None = None) -> dict:
    version = version or ScheduleVersion.objects.order_by("-id").first()
    if not version:
        return {"overall": {}, "machines": [], "basis": "无排产版本"}
    kpis = version.metrics.get("kpis", {})
    start = datetime.fromisoformat(kpis["plan_start"]) if kpis.get("plan_start") else None
    end = datetime.fromisoformat(kpis["plan_end"]) if kpis.get("plan_end") else None
    if not start or not end:
        return {"overall": {}, "machines": [], "basis": "缺少计划起止时间"}

    planned = _planned_minutes(version)
    codes = sorted(planned)
    rows = []
    for code in codes:
        wc_assignments = [a for a in version.assignments.select_related("workcenter", "order__product")
                          if a.workcenter.code == code]
        tele = list(Telemetry.objects.filter(workcenter__code=code, ts__gte=start, ts__lte=end).order_by("ts"))
        running = 0.0
        if tele:
            for prev, cur in zip(tele, tele[1:]):
                if prev.state == "running":
                    running += max(0.0, (cur.ts - prev.ts).total_seconds() / 60)
        down_rows = DowntimeEvent.objects.filter(workcenter__code=code)
        downtime = sum(d.minutes_till(end) for d in down_rows if d.start <= end and (d.end or end) >= start)
        available_window = max(planned.get(code, 0), 1.0)
        availability = (running / available_window) if tele else max(0.0, 1 - downtime / available_window)
        availability = min(1.0, availability)

        done = [a for a in wc_assignments if a.status == "done" and a.actual_start and a.actual_end]
        actual_running = sum((a.actual_end - a.actual_start).total_seconds() / 60 for a in done)
        standard = sum(_standard_minutes(a) for a in done)
        if actual_running > 0:
            performance = min(1.0, standard / actual_running)
        elif tele:
            cycles = [t.cycle_seconds for t in tele if t.cycle_seconds]
            performance = 0.0
            if cycles:
                avg_cycle = sum(cycles) / len(cycles) / 60
                std_cycle = min(
                    [Routing.objects.filter(product=a.order.product, seq=a.seq).first().std_minutes
                     for a in wc_assignments
                     if Routing.objects.filter(product=a.order.product, seq=a.seq).exists()] or [avg_cycle]
                )
                performance = min(1.0, std_cycle / max(avg_cycle, 0.01))
        else:
            performance = 1.0

        good = sum(a.good_qty for a in wc_assignments)
        scrap = sum(a.scrap_qty for a in wc_assignments)
        quality = good / (good + scrap) if (good + scrap) else 1.0
        rows.append({"machine": code, "availability": round(availability, 3),
                     "performance": round(performance, 3), "quality": round(quality, 3),
                     "oee": round(availability * performance * quality, 3),
                     "planned_hours": round(planned.get(code, 0) / 60, 1),
                     "actual_running_hours": round(actual_running / 60, 1),
                     "downtime_hours": round(downtime / 60, 1),
                     "good": good, "scrap": scrap,
                     "source": "telemetry+report" if tele else "plan+report"})

    def avg(key):
        return round(sum(r[key] for r in rows) / len(rows), 3) if rows else 0

    return {
        "overall": {"availability": avg("availability"), "performance": avg("performance"),
                    "quality": avg("quality"), "oee": round(avg("availability") * avg("performance") * avg("quality"), 3)},
        "machines": rows,
        "basis": "可用率=实际运行分钟/计划占用（无数采时用故障停机反推）；性能率=标准工时×产量/实际运行；良品率=良品/(良品+报废)。接入 MQTT/OPC UA 后自动切换为实际节拍口径。",
    }
