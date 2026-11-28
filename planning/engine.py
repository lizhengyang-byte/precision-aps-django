"""排产引擎：日历、问题建模、CP-SAT 求解、成组启发式与换型序列修复。

设计要点：
- 时间统一用“有效生产分钟”坐标（每班 12 小时、周日休息），输出时换算自然时间；
- 替代设备/替代工艺以 combo（设备+人员+工时）集合进入模型；
- 换型时间由 SetupRule 矩阵按“同设备前后产品族”给出，CP-SAT 后做序列修复，启发式直接按族分组；
- 物料齐套、拆批、外包与多厂协同都落在同一套任务约束里。
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.conf import settings

from core.models import Material, SetupRule, WorkCenter, Worker
from planning.models import Assignment, Order, ScheduleVersion

PRIORITY_WEIGHT = {1: 5, 2: 15, 3: 40}


# ---------------------------------------------------------------- 日历
class ShopCalendar:
    """把自然时间映射成有效生产分钟，并保证工序不落在休息时间。"""

    def __init__(self, start: datetime, days: int = 30):
        self.start = start.replace(second=0, microsecond=0)
        self.windows: list[tuple[datetime, datetime, int, int]] = []
        cursor = self.start.date()
        wm = 0
        for _ in range(days):
            d0 = datetime.combine(cursor, datetime.min.time()) + timedelta(hours=settings.SHIFT_START_HOUR)
            d1 = d0 + timedelta(minutes=settings.SHIFT_MINUTES)
            if cursor.weekday() != 6:
                begin = max(d0, self.start)
                if begin < d1:
                    minutes = int((d1 - begin).total_seconds() // 60)
                    self.windows.append((begin, d1, wm, wm + minutes))
                    wm += minutes
            cursor += timedelta(days=1)
        self.total = wm or 1

    def to_wm(self, dt: datetime) -> int:
        for begin, end, start_wm, end_wm in self.windows:
            if begin <= dt <= end:
                return start_wm + int((dt - begin).total_seconds() // 60)
        for begin, _end, start_wm, _e in self.windows:
            if dt < begin:
                return start_wm
        return self.total

    def to_dt(self, wm: int) -> datetime:
        """左闭右开：班次结束点属于下一个班次的起点，避免把工序落在 20:00。"""
        wm = max(0, min(int(wm), self.total))
        for begin, _end, start_wm, end_wm in self.windows:
            if start_wm <= wm < end_wm:
                return begin + timedelta(minutes=wm - start_wm)
        return self.windows[-1][1]

    def place(self, wm: int, minutes: int) -> tuple[int, int]:
        """把 [wm, wm+minutes) 放到最近的完整班次内，返回 (起, 止)。"""
        for begin, _end, start_wm, end_wm in self.windows:
            candidate = max(wm, start_wm)
            if candidate < end_wm and candidate + minutes <= end_wm:
                return candidate, candidate + minutes
        last = self.windows[-1]
        return last[3] - minutes, last[3]


# ---------------------------------------------------------------- 问题结构
@dataclass
class Combo:
    wc_id: int
    worker_id: int | None
    minutes: int
    outsource: bool
    site_code: str
    cost: float


@dataclass
class Task:
    key: str
    order_id: int
    order_code: str
    product_code: str
    family: str
    seq: int
    name: str
    process_type: str
    qty: int
    priority: int
    weight: int
    due_wm: int
    release_wm: int
    combos: list[Combo] = field(default_factory=list)
    last: bool = False
    fixed_start: int | None = None
    fixed_combo: int | None = None

    @property
    def duration(self) -> int:
        return min((c.minutes for c in self.combos), default=10)


@dataclass
class Problem:
    tasks: list[Task]
    calendar: ShopCalendar
    horizon: int
    workcenters: dict[int, WorkCenter]
    workers: dict[int, Worker]
    warnings: list[str] = field(default_factory=list)
    setups: dict[tuple[str, str], int] = field(default_factory=dict)


# ---------------------------------------------------------------- 建问题
def setup_minutes(kind: str, wc_id: int | None, frm: str, to: str) -> int:
    if frm == to:
        return 0
    rule = (
        SetupRule.objects.filter(workcenter_id=wc_id, from_family=frm, to_family=to).first()
        if wc_id
        else None
    ) or SetupRule.objects.filter(machine_kind=kind, from_family=frm, to_family=to).first()
    if rule:
        return rule.minutes
    return 0 if frm == to else 45


def _material_ready(order: Order, now: datetime) -> datetime:
    if order.material_ready_at:
        return order.material_ready_at
    ready = order.release_at or now
    shortages = []
    for item in order.product.materials or []:
        mat = Material.objects.filter(code=item.get("code")).first()
        if not mat:
            continue
        need = float(item.get("qty_per", 1)) * order.qty
        if mat.stock_qty < need:
            shortages.append(mat.lead_time_hours)
    if shortages:
        ready = max(ready, now + timedelta(hours=max(shortages)))
    return ready


def build_problem(db, now: datetime | None = None, scope_site: str | None = None,
                  freeze_version: ScheduleVersion | None = None, include_outsource: bool = True) -> Problem:
    now = (now or datetime.now()).replace(second=0, microsecond=0)
    calendar = ShopCalendar(now)
    warnings: list[str] = []
    workcenters = {w.id: w for w in WorkCenter.objects.filter(active=True).select_related("site")}
    workers = {w.id: w for w in Worker.objects.filter(active=True).select_related("site")}

    orders = Order.objects.filter(status__in=["open", "scheduled"]).select_related("product", "site")
    if scope_site:
        orders = orders.filter(site__code=scope_site)
    orders = orders.order_by("due_date", "-priority")

    fixed_map: dict[str, Assignment] = {}
    if freeze_version:
        fixed_map = {f"{a.order.code}-{a.seq}": a for a in freeze_version.assignments.all()}

    tasks: list[Task] = []
    for order in orders:
        release_wm = calendar.to_wm(_material_ready(order, now))
        due_wm = calendar.to_wm(order.due_date)
        routings = list(order.product.routings.all().order_by("seq"))
        if not routings:
            warnings.append(f"{order.code} 无工艺路线，跳过")
            continue
        for routing in routings:
            key = f"{order.code}-{routing.seq}"
            combos: list[Combo] = []
            for alt in routing.machines_for():
                kind = alt.get("kind") or routing.process_type
                precision = int(alt.get("precision", routing.min_precision))
                factor = float(alt.get("factor", 1.0))
                for wc in workcenters.values():
                    if wc.kind != kind or wc.precision > precision:
                        continue
                    if wc.is_outsource and not include_outsource:
                        continue
                    if wc.site.is_subcontract and not routing.outsourceable:
                        continue
                    minutes = int(math.ceil((routing.std_minutes * factor * wc.efficiency) * order.qty
                                            + routing.setup_minutes))
                    minutes = max(10, minutes)
                    if wc.is_outsource or not wc.site.workers.exists():
                        combos.append(Combo(wc.id, None, minutes, wc.is_outsource, wc.site.code,
                                            wc.cost_per_hour * minutes / 60))
                        continue
                    for wk in workers.values():
                        if wk.site_id != wc.site_id:
                            continue
                        if wk.skills.get(routing.process_type, 0) < routing.required_level:
                            continue
                        combos.append(Combo(wc.id, wk.id, minutes, wc.is_outsource, wc.site.code,
                                            wc.cost_per_hour * minutes / 60))
            if not combos:
                warnings.append(f"{key} {routing.name}：无满足工艺/技能的设备人员组合")
            aging = max(0, min(30, (calendar.to_wm(now) - due_wm) // 120)) if due_wm < calendar.to_wm(now) else 0
            task = Task(
                key=key, order_id=order.id, order_code=order.code, product_code=order.product.code,
                family=order.product.family, seq=routing.seq, name=routing.name,
                process_type=routing.process_type, qty=order.qty, priority=order.priority,
                weight=PRIORITY_WEIGHT.get(order.priority, 10) + aging,
                due_wm=due_wm, release_wm=release_wm, combos=combos,
                last=routing.seq == routings[-1].seq,
            )
            fixed = fixed_map.get(key)
            if fixed and (fixed.status in ("doing", "done") or fixed.frozen):
                task.fixed_start = calendar.to_wm(fixed.start)
                matching = [i for i, c in enumerate(combos) if c.wc_id == fixed.workcenter_id and
                            (c.worker_id == (fixed.worker_id if fixed.worker_id else None))]
                task.fixed_combo = matching[0] if matching else None
            tasks.append(task)

    return Problem(tasks=tasks, calendar=calendar, horizon=calendar.total,
                   workcenters=workcenters, workers=workers, warnings=warnings)


# ---------------------------------------------------------------- 求解：CP-SAT
def solve_cpsat(problem: Problem, weights: dict | None = None, time_limit: float = 20.0) -> dict | None:
    try:
        from ortools.sat.python import cp_model
    except Exception:
        return None
    if not problem.tasks:
        return {"assignments": {}, "status": "EMPTY", "solver": "cp-sat", "solve_seconds": 0, "objective": {}}

    model = cp_model.CpModel()
    horizon = max(problem.horizon, max(t.due_wm for t in problem.tasks) + 120)
    starts, ends, presences = {}, {}, {}
    machine_intervals: dict[int, list] = defaultdict(list)
    worker_intervals: dict[int, list] = defaultdict(list)
    outsource_cost_terms = []

    for t in problem.tasks:
        s = model.NewIntVar(0, horizon, f"s_{t.key}")
        starts[t.key] = s
        if t.fixed_start is not None:
            model.Add(s == t.fixed_start)
        else:
            model.Add(s >= t.release_wm)
        end = model.NewIntVar(0, horizon, f"e_{t.key}")
        dur_sum = []
        xvars = []
        for i, c in enumerate(t.combos):
            x = model.NewBoolVar(f"x_{t.key}_{i}")
            xvars.append(x)
            presences[(t.key, i)] = x
            if t.fixed_combo is not None:
                model.Add(x == (1 if i == t.fixed_combo else 0))
            interval = model.NewOptionalIntervalVar(
                s, c.minutes, model.NewIntVar(0, horizon, f"ie_{t.key}_{i}"), x, f"i_{t.key}_{i}")
            machine_intervals[c.wc_id].append(interval)
            if c.worker_id:
                worker_intervals[c.worker_id].append(interval)
            dur_sum.append(c.minutes * x)
            if c.outsource:
                outsource_cost_terms.append(int(c.cost) * x)
        model.Add(sum(xvars) == 1)
        model.Add(end == s + sum(dur_sum))
        ends[t.key] = end
        if t.fixed_start is not None:
            model.Add(end == t.fixed_start + sum(dur_sum))

    for wc_id, items in machine_intervals.items():
        model.AddNoOverlap(items)
    for wk_id, items in worker_intervals.items():
        model.AddNoOverlap(items)

    by_order = defaultdict(list)
    for t in problem.tasks:
        by_order[t.order_id].append(t)
    for oid, items in by_order.items():
        items.sort(key=lambda x: x.seq)
        for prev, nxt in zip(items, items[1:]):
            model.Add(starts[nxt.key] >= ends[prev.key])

    tardy_terms, cmax_list = [], []
    for oid, items in by_order.items():
        last = items[-1]
        due = last.due_wm
        tardy = model.NewIntVar(0, horizon, f"tardy_{oid}")
        model.Add(tardy >= ends[last.key] - due)
        model.Add(tardy >= 0)
        tardy_terms.append(last.weight * tardy)
    for t in problem.tasks:
        cmax_list.append(ends[t.key])
    cmax = model.NewIntVar(0, horizon, "cmax")
    model.AddMaxEquality(cmax, cmax_list)

    w_tard = int((weights or {}).get("tardiness", 100))
    w_cmax = int((weights or {}).get("makespan", 2))
    w_start = int((weights or {}).get("start", 1))
    objective = w_tard * sum(tardy_terms) + w_cmax * cmax + w_start * sum(starts[t.key] for t in problem.tasks)
    if outsource_cost_terms:
        objective = objective + sum(outsource_cost_terms)
    model.Minimize(objective)

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = max(1.0, time_limit)
    solver.parameters.num_search_workers = 8
    status = solver.Solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return {"assignments": {}, "status": solver.StatusName(status), "solver": "cp-sat",
                "solve_seconds": solver.WallTime(), "objective": {}}

    assignments = {}
    for t in problem.tasks:
        for i, c in enumerate(t.combos):
            if solver.Value(presences[(t.key, i)]) == 1:
                assignments[t.key] = {"wc": c.wc_id, "worker": c.worker_id,
                                      "start": solver.Value(starts[t.key]),
                                      "end": solver.Value(ends[t.key]),
                                      "outsource": c.outsource}
                break
    return {
        "assignments": assignments,
        "status": solver.StatusName(status),
        "solver": "cp-sat",
        "solve_seconds": round(solver.WallTime(), 2),
        "objective": {"value": int(solver.ObjectiveValue()), "cmax": solver.Value(cmax)},
    }


# ---------------------------------------------------------------- 求解：成组启发式
def solve_heuristic(problem: Problem, group_families: bool = True) -> dict:
    machine_free = defaultdict(int)
    last_family: dict[int, str] = {}
    worker_free = defaultdict(int)
    order_end: dict[int, int] = defaultdict(int)
    assignments = {}
    for t in sorted(problem.tasks, key=lambda x: (x.due_wm, -x.priority, x.seq)):
        release = max(t.release_wm, order_end[t.order_id])
        best = None
        for c in t.combos:
            wc = problem.workcenters[c.wc_id]
            setup = setup_minutes(wc.kind, wc.id, last_family.get(wc.id, t.family), t.family) if group_families else 0
            start = max(release, machine_free[c.wc_id] + setup, worker_free[c.worker_id] if c.worker_id else 0)
            start, end = problem.calendar.place(start, c.minutes)
            key = (0 if setup == 0 else 1, end, c.cost)
            if best is None or key < best[0]:
                best = (key, c, start, end, setup)
        if best is None:
            continue
        _, c, start, end, setup = best
        wc = problem.workcenters[c.wc_id]
        machine_free[c.wc_id] = end
        last_family[c.wc_id] = t.family
        if c.worker_id:
            worker_free[c.worker_id] = end
        order_end[t.order_id] = end
        assignments[t.key] = {"wc": c.wc_id, "worker": c.worker_id, "start": start,
                              "end": end, "outsource": c.outsource, "setup": setup}
    return {"assignments": assignments, "status": "HEURISTIC", "solver": "heuristic",
            "solve_seconds": 0, "objective": {}}


# ---------------------------------------------------------------- 换型序列修复
def apply_sequence_setup(problem: Problem, assignments: dict, rounds: int = 8) -> dict:
    """把求解结果拉成可执行计划：工序不跨夜、同设备补换型、同订单守先后。"""
    if not assignments:
        return assignments
    tasks = {t.key: t for t in problem.tasks}
    family = {k: tasks[k].family for k in assignments}
    changed = 0
    for _ in range(rounds):
        changed = 0
        # 0) 不跨夜：把跨班次的工序整体平移到下一个班次起点
        for key, a in assignments.items():
            duration = a["end"] - a["start"]
            placed_start, placed_end = problem.calendar.place(a["start"], duration)
            if placed_start != a["start"]:
                a["start"], a["end"] = placed_start, placed_end
                changed += 1
        # 1) 设备序列：同设备按开工排序，补换型间隔
        by_wc = defaultdict(list)
        for key, a in assignments.items():
            by_wc[a["wc"]].append(key)
        for wc_id, keys in by_wc.items():
            keys.sort(key=lambda k: assignments[k]["start"])
            wc = problem.workcenters[wc_id]
            prev = None
            for key in keys:
                a = assignments[key]
                if prev is not None:
                    setup = setup_minutes(wc.kind, wc.id, family[prev], family[key])
                    a["setup"] = setup
                    earliest = assignments[prev]["end"] + setup
                    if a["start"] < earliest:
                        delta = earliest - a["start"]
                        a["start"] += delta
                        a["end"] += delta
                        changed += 1
                else:
                    a["setup"] = 0
                prev = key
        # 2) 工艺先后：前序结束不得晚于后序开工
        by_order = defaultdict(list)
        for key in assignments:
            by_order[tasks[key].order_id].append(key)
        for oid, keys in by_order.items():
            keys.sort(key=lambda k: tasks[k].seq)
            prev = None
            for key in keys:
                if prev is not None and assignments[key]["start"] < assignments[prev]["end"]:
                    delta = assignments[prev]["end"] - assignments[key]["start"]
                    assignments[key]["start"] += delta
                    assignments[key]["end"] += delta
                    changed += 1
                prev = key
        if not changed:
            break
    return assignments


# ---------------------------------------------------------------- 指标
def compute_metrics(problem: Problem, assignments: dict) -> dict:
    tasks = {t.key: t for t in problem.tasks}
    now_wm = problem.calendar.to_wm(datetime.now())
    orders: dict[int, dict] = {}
    outsource_minutes = 0.0
    outsource_cost = 0.0
    changeovers = 0
    setup_minutes_total = 0
    for key, a in assignments.items():
        t = tasks.get(key)
        if t is None:
            continue
        wc = problem.workcenters[a["wc"]]
        row = orders.setdefault(t.order_id, {"order": t.order_code, "due": t.due_wm, "end": 0, "family": t.family})
        row["end"] = max(row["end"], a["end"])
        setup_minutes_total += int(a.get("setup", 0))
        if a.get("setup"):
            changeovers += 1
        if a.get("outsource"):
            outsource_minutes += a["end"] - a["start"]
            outsource_cost += wc.cost_per_hour * (a["end"] - a["start"]) / 60
    on_time = late = 0
    tardy = []
    for row in orders.values():
        late_min = max(0, row["end"] - row["due"])
        if late_min > 0:
            late += 1
            tardy.append({"order": row["order"], "late_minutes": late_min})
        else:
            on_time += 1
    busy = defaultdict(int)
    for key, a in assignments.items():
        busy[a["wc"]] += a["end"] - a["start"]
    makespan = max((a["end"] for a in assignments.values()), default=0) - min(
        (a["start"] for a in assignments.values()), default=0)
    util = {problem.workcenters[i].code: round(v / max(1, makespan), 3) for i, v in busy.items()}
    bottleneck = max(util.items(), key=lambda x: x[1]) if util else ("-", 0)
    return {
        "kpis": {
            "orders_total": len(orders),
            "orders_on_time": on_time,
            "orders_late": late,
            "on_time_rate": round(on_time / len(orders), 3) if orders else 1.0,
            "makespan_hours": round(makespan / 60, 1),
            "makespan_calendar_hours": round((problem.calendar.to_dt(max(
                (a["end"] for a in assignments.values()), default=0))
                - problem.calendar.to_dt(min((a["start"] for a in assignments.values()), default=0))
            ).total_seconds() / 3600, 1) if assignments else 0,
            "changeovers": changeovers,
            "setup_minutes": setup_minutes_total,
            "outsource_hours": round(outsource_minutes / 60, 1),
            "outsource_cost": round(outsource_cost, 1),
            "bottleneck": {"code": bottleneck[0], "utilization": bottleneck[1]},
            "plan_start": problem.calendar.to_dt(min(
                (a["start"] for a in assignments.values()), default=0)).isoformat(timespec="minutes") if assignments else "",
            "plan_end": problem.calendar.to_dt(max(
                (a["end"] for a in assignments.values()), default=0)).isoformat(timespec="minutes") if assignments else "",
        },
        "orders": [
            {"order": row["order"], "due": problem.calendar.to_dt(row["due"]).isoformat(timespec="minutes"),
             "end": problem.calendar.to_dt(row["end"]).isoformat(timespec="minutes"),
             "late_minutes": max(0, row["end"] - row["due"])}
            for row in orders.values()
        ],
        "tardy_orders": tardy,
        "unscheduled": [t.key for t in problem.tasks if t.key not in assignments],
        "warnings": problem.warnings[:20],
        "now_wm": now_wm,
    }
