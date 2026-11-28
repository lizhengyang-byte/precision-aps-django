"""Roadmap 验收测试：换型序列、替代工艺、物料齐套、拆批、多厂/外协、手工调整、扫码、数采 OEE、ERP。

运行：python manage.py test tests -v 2
"""

from __future__ import annotations

from datetime import datetime, timedelta

from django.core.management import call_command
from django.test import Client, TestCase

from core.models import Material, Product, WorkCenter
from execution.models import Telemetry
from execution.services import dispatch, ingest_telemetry, oee, parse_barcode, resolve_assignment
from integration import erp
from integration.mqtt import handle_message
from planning import services
from planning.engine import build_problem, setup_minutes
from planning.models import Assignment, Order, ScheduleVersion


def next_workday(hour=8, minute=0, min_days=1):
    """返回下一个非周日的整点时间，避免测试落在夜班/周日边界。"""
    day = (datetime.now() + timedelta(days=min_days)).date()
    while day.weekday() == 6:
        day += timedelta(days=1)
    return datetime.combine(day, datetime.min.time()).replace(hour=hour, minute=minute)


class BaseSeed(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", verbosity=0)

    def solve(self, strategy="balanced", time_limit=2):
        return services.run_schedule(strategy=strategy, time_limit=time_limit, note="test")

    def login(self, role="planner"):
        usernames = {"admin": ("admin", "Admin@12345"), "planner": ("planner", "Planner@12345"),
                     "operator": ("operator", "Operator@12345"), "viewer": ("viewer", "Viewer@12345")}
        client = Client()
        client.login(username=usernames[role][0], password=usernames[role][1])
        return client


class EngineRoadmapTests(BaseSeed):
    def test_setup_matrix_loaded_and_fallback(self):
        self.assertGreater(setup_minutes("CNC", None, "ALU", "SS"), 0)
        self.assertEqual(setup_minutes("CNC", None, "ALU", "ALU"), 0)

    def test_sequence_setup_respected_after_solve(self):
        v = self.solve()
        by_wc = {}
        for a in v["assignments"]:
            by_wc.setdefault(a["workcenter"], []).append(a)
        checked = 0
        for items in by_wc.values():
            items.sort(key=lambda x: x["start"])
            for prev, cur in zip(items, items[1:]):
                prev_end = datetime.fromisoformat(prev["end"])
                cur_start = datetime.fromisoformat(cur["start"])
                gap = (cur_start - prev_end).total_seconds() / 60
                self.assertGreaterEqual(gap + 0.01, cur["setup"], "换型间隔不足")
                checked += 1
        self.assertGreater(checked, 0)

    def test_alternatives_include_multiple_kinds(self):
        Product.objects.get(code="P-1001")
        problem = build_problem(None)
        task = next(t for t in problem.tasks if t.product_code == "P-1001" and t.seq == 1)
        kinds = {problem.workcenters[c.wc_id].kind for c in task.combos}
        self.assertTrue({"CNC", "TURN"}.issubset(kinds), f"替代工艺缺失：{kinds}")

    def test_outsource_combo_available_and_multi_site_scope(self):
        problem = build_problem(None, include_outsource=True)
        self.assertTrue(any(c.outsource for t in problem.tasks for c in t.combos))
        self.assertTrue(WorkCenter.objects.filter(is_outsource=True).exists())

    def test_material_shortage_delays_release(self):
        order = Order.objects.get(code="SO-20261128-02")
        Material.objects.filter(code="M-TI-G5").update(stock_qty=0, lead_time_hours=48)
        services.allocate_materials()
        order.refresh_from_db()
        self.assertGreater(order.material_ready_at, datetime.now() + timedelta(hours=1))
        problem = build_problem(None)
        task = next(t for t in problem.tasks if t.order_code == order.code and t.seq == 1)
        self.assertGreaterEqual(problem.calendar.to_dt(task.release_wm),
                                order.material_ready_at - timedelta(minutes=2))

    def test_split_order_batches(self):
        order = Order.objects.get(code="SO-20261128-01")
        batches = services.split_order(order, 10)
        order.refresh_from_db()
        self.assertEqual(order.status, "split")
        self.assertEqual(len(batches), 4)
        self.assertEqual(sum(b.qty for b in batches), 40)
        self.assertTrue(all(b.parent_id == order.id for b in batches))

    def test_changeover_strategy_runs_heuristic(self):
        v = self.solve(strategy="changeover")
        self.assertEqual(v["solver"], "heuristic")
        self.assertGreater(len(v["assignments"]), 0)

    def test_all_orders_scheduled(self):
        v = self.solve()
        self.assertEqual(v["metrics"]["kpis"]["orders_total"], 12)
        self.assertFalse(v["metrics"]["unscheduled"])


class ManualMoveTests(BaseSeed):
    def setUp(self):
        self.solve()
        self.version = services.current_version()

    def _assignments(self):
        return list(self.version.assignments.select_related(
            "order", "order__product", "workcenter", "worker"))

    def test_valid_move_later(self):
        last = max(self._assignments(), key=lambda a: a.end)
        result = services.move_assignment(last, last.start + timedelta(hours=2))
        self.assertTrue(result["ok"])
        self.assertTrue(result["assignment"]["manual"])

    def test_overlap_rejected(self):
        wc = WorkCenter.objects.get(code="CNC-M01")
        alu = Order.objects.filter(product__code="P-1001").first()
        cu = Order.objects.filter(product__family="CU").first()
        version = ScheduleVersion.objects.create(strategy="balanced", solver="manual", status="published",
                                                horizon_start=datetime.now(), metrics={})
        base = next_workday(9, 0)
        Assignment.objects.create(version=version, order=alu, seq=1, op_name="粗铣", workcenter=wc,
                                  start=base, end=base + timedelta(minutes=60), qty=10)
        b = Assignment.objects.create(version=version, order=cu, seq=1, op_name="铣削", workcenter=wc,
                                      start=base + timedelta(minutes=30), end=base + timedelta(minutes=50), qty=10)
        result = services.move_assignment(b, base + timedelta(minutes=10))
        self.assertFalse(result["ok"])
        self.assertIn("重叠", result["reason"])

    def test_skill_or_precision_rejected(self):
        cnc = next(a for a in self._assignments() if a.workcenter.kind == "CNC")
        grd = WorkCenter.objects.filter(kind="GRD").first()
        result = services.move_assignment(cnc, cnc.start, wc_id=grd.id)
        self.assertFalse(result["ok"])

    def test_precedence_rejected(self):
        rows = self._assignments()
        target = next(a for a in rows if a.seq > 1)
        prev = next(a for a in rows if a.order_id == target.order_id and a.seq == target.seq - 1)
        result = services.move_assignment(target, prev.start - timedelta(minutes=30))
        self.assertFalse(result["ok"])
        self.assertIn("上道工序", result["reason"])

    def test_frozen_rejected(self):
        target = self._assignments()[0]
        target.frozen = True
        target.save(update_fields=["frozen"])
        result = services.move_assignment(target, target.start + timedelta(hours=1))
        self.assertFalse(result["ok"])
        self.assertIn("冻结", result["reason"])

    def test_setup_gap_rejected(self):
        """同设备「ALU -> CU」换型需要 60 分钟，只留 5 分钟应被拒。"""
        alu = Order.objects.filter(product__family="ALU", product__code="P-1001").first()
        cu = Order.objects.filter(product__family="CU").first()
        wc = WorkCenter.objects.get(code="CNC-M01")
        version = ScheduleVersion.objects.create(strategy="balanced", solver="manual", status="published",
                                                horizon_start=datetime.now(), metrics={})
        base = next_workday(9, 0)
        a = Assignment.objects.create(version=version, order=alu, seq=1, op_name="粗铣", workcenter=wc,
                                      start=base, end=base + timedelta(minutes=30), qty=10)
        b = Assignment.objects.create(version=version, order=cu, seq=1, op_name="铣削", workcenter=wc,
                                      start=base + timedelta(minutes=40), end=base + timedelta(minutes=70), qty=10)
        result = services.move_assignment(b, a.end + timedelta(minutes=5))
        self.assertFalse(result["ok"])
        self.assertIn("换型", result["reason"])


class ExecutionTests(BaseSeed):
    def setUp(self):
        self.solve()
        self.version = services.current_version()

    def test_scan_and_report_flow(self):
        a = self.version.assignments.first()
        code = f"ASG|{a.id}"
        self.assertEqual(resolve_assignment(code).id, a.id)
        self.assertEqual(parse_barcode("ORD|SO-20261128-01|2"),
                         {"order_code": "SO-20261128-01", "seq": 2})
        from execution.services import report
        report(a, "start")
        report(a, "finish", good=9, scrap=1)
        a.refresh_from_db()
        self.assertEqual(a.status, "done")
        self.assertEqual((a.good_qty, a.scrap_qty), (9, 1))

    def test_telemetry_and_oee_use_actual_cycle(self):
        wc = WorkCenter.objects.get(code="CNC-M01")
        base = datetime.fromisoformat(self.version.metrics["kpis"]["plan_start"])
        for i in range(4):
            ingest_telemetry({"workcenter": wc.code, "state": "running",
                              "ts": (base + timedelta(minutes=30 * i)).isoformat(),
                              "cycle_seconds": 70, "count": 5})
        ingest_telemetry({"workcenter": wc.code, "state": "down",
                          "ts": (base + timedelta(hours=1)).isoformat()})
        ingest_telemetry({"workcenter": wc.code, "state": "running",
                          "ts": (base + timedelta(hours=1, minutes=30)).isoformat()})
        self.assertEqual(Telemetry.objects.filter(workcenter=wc).count(), 6)
        result = oee(self.version)
        self.assertIn("machines", result)
        self.assertGreaterEqual(result["overall"]["oee"], 0)
        self.assertIn("telemetry", next(r for r in result["machines"] if r["machine"] == wc.code)["source"])

    def test_dispatch_cards(self):
        d = dispatch(version=self.version)
        self.assertGreater(len(d["cards"]), 0)
        self.assertIn("barcode", d["cards"][0])
        self.assertGreaterEqual(d["summary"]["tasks"], 1)

    def test_mqtt_handle_message(self):
        self.assertTrue(handle_message({"workcenter": "CNC-M01", "state": "running",
                                       "cycle_seconds": 80})["ok"])
        self.assertFalse(handle_message("not-json")["ok"])
        self.assertFalse(handle_message({"workcenter": "NOPE"})["ok"])


class GovernanceApiTests(BaseSeed):
    def test_api_requires_login(self):
        self.assertEqual(Client().get("/api/state").status_code, 401)

    def test_viewer_cannot_solve(self):
        client = self.login("viewer")
        self.assertEqual(client.post("/api/solve", data="{}", content_type="application/json").status_code, 403)

    def test_planner_solve_and_state(self):
        client = self.login("planner")
        resp = client.post("/api/solve", data='{"strategy":"balanced","time_limit":2}',
                           content_type="application/json")
        self.assertEqual(resp.status_code, 200, resp.content)
        state = client.get("/api/state").json()
        self.assertEqual(state["role"], "planner")
        self.assertGreater(len(state["assignments"]), 0)

    def test_move_endpoint_validation_message(self):
        client = self.login("planner")
        client.post("/api/solve", data='{"strategy":"balanced","time_limit":2}', content_type="application/json")
        version = services.current_version()
        target = next(a for a in version.assignments.all() if a.seq > 1)
        prev = version.assignments.filter(order=target.order, seq=target.seq - 1).first()
        resp = client.post(f"/api/assignments/{target.id}/move",
                           data=f'{{"start":"{(prev.start - timedelta(minutes=30)).isoformat(timespec="minutes")}"}}',
                           content_type="application/json")
        self.assertEqual(resp.status_code, 409, resp.content)
        self.assertIn("上道工序", resp.json()["detail"])

    def test_plan_lifecycle_and_rollback(self):
        client = self.login("planner")
        client.post("/api/solve", data='{"strategy":"balanced","time_limit":2}', content_type="application/json")
        v = services.current_version()
        for action in ("submit", "approve", "publish"):
            resp = client.post(f"/api/plan/{v.id}/{action}", data='{"note":"测试"}',
                               content_type="application/json")
            self.assertEqual(resp.status_code, 200, f"{action}: {resp.content}")
        again = client.post(f"/api/plan/{v.id}/publish", data='{"note":""}', content_type="application/json")
        self.assertEqual(again.status_code, 409)
        services.run_schedule(strategy="balanced", time_limit=2)
        rb = client.post(f"/api/plan/{v.id}/rollback", data='{"note":"回滚"}', content_type="application/json")
        self.assertEqual(rb.status_code, 200)
        self.assertEqual(services.current_version().status, "published")

    def test_audit_contains_solve(self):
        self.solve()
        from core.models import AuditLog
        self.assertTrue(AuditLog.objects.exists(), "排产未写审计")

    def test_dashboard_page_renders(self):
        client = self.login("operator")
        resp = client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "设备甘特图")

    def test_healthz(self):
        resp = Client().get("/healthz")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "ok")


class FakeResponse:
    def __init__(self, data, status=200):
        self._data, self.status_code, self.text = data, status, str(data)

    def json(self):
        return self._data


class FakeSession:
    def __init__(self, data):
        self.data = data

    def get(self, url, params=None, headers=None, timeout=None):
        return FakeResponse(self.data)

    def post(self, url, json=None, headers=None, timeout=None):
        return FakeResponse(self.data)


class ErpIntegrationTests(BaseSeed):
    def test_erpnext_normalize_and_sync_idempotent(self):
        rows = {"data": [{"name": "SO-ERP-001", "item_code": "P-1001", "qty": 20,
                          "delivery_date": "2026-12-05", "status": "To Deliver", "customer": "ACME"}]}
        adapter = erp.ERPNextAdapter("https://erp.example.com", token="t", session=FakeSession(rows))
        normalized = adapter.pull_orders()[0]
        self.assertEqual(normalized["code"], "SO-ERP-001")
        self.assertEqual(normalized["priority"], 3)
        self.assertEqual(erp.sync_orders(adapter, site_code="SZ")["created"], 1)
        second = erp.sync_orders(adapter, site_code="SZ")
        self.assertEqual(second["created"], 0)
        self.assertEqual(second["updated"], 1)
        self.assertTrue(Order.objects.filter(code="SO-ERP-001").exists())

    def test_yonyou_and_kingdee_normalize(self):
        y = erp.YonyouAdapter("https://u8.example.com", token="t",
                              session=FakeSession({"data": [{"cOrderCode": "U8-01", "cInvCode": "P-2001",
                                                            "iQuantity": 5, "dDueDate": "2026-12-08"}]}))
        row = y.pull_orders()[0]
        self.assertEqual((row["code"], row["product_code"], row["qty"]), ("U8-01", "P-2001", 5))
        k = erp.KingdeeAdapter("https://k3.example.com")
        normalized = k.normalize({"FBillNo": "K3-01", "FMaterialId.FNumber": "P-4001", "FQty": 8,
                                  "FDeliveryDate": "2026-12-09", "FCustomerId.FName": "客户A"})
        self.assertEqual(normalized["qty"], 8)
        self.assertEqual(k.source, "kingdee")
