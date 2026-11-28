"""ERP 工单接口与多厂产能视图的验收测试。

运行：python manage.py test tests.test_workorders_site -v 2
"""

from __future__ import annotations

from datetime import datetime

from integration import erp
from integration.workorders import sync_work_orders
from planning.models import Order

from .test_roadmap import BaseSeed


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.text = str(payload)

    def json(self):
        return self._payload


class FakeSession:
    """按 URL 片段返回预置报文，记录调用次数以验证幂等。"""

    def __init__(self, routes: dict):
        self.routes = routes
        self.calls: list[str] = []

    def _pick(self, url: str):
        for needle, payload in self.routes.items():
            if needle in url:
                return payload
        raise AssertionError(f"未预置的请求：{url}")

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append(url)
        return FakeResponse(self._pick(url))

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append(url)
        return FakeResponse(self._pick(url))


class WorkOrderSyncTests(BaseSeed):
    def test_erpnext_work_orders_created_and_idempotent(self):
        session = FakeSession({
            "/api/resource/Work Order": {"data": [
                {"name": "WO-1001", "production_item": "P-1001", "qty": 12,
                 "planned_end_date": "2026-12-05", "sales_order": "SO-1001", "status": "In Process"},
                {"name": "WO-2002", "production_item": "P-NEW", "qty": 6,
                 "planned_end_date": "2026-12-08", "sales_order": "", "status": "Draft"},
            ]},
        })
        adapter = erp.ERPNextAdapter("http://erp.local", token="t", session=session)
        first = sync_work_orders(adapter, site_code="SZ")
        self.assertEqual((first["created"], first["updated"]), (2, 0))
        self.assertIn("P-NEW", first["new_products"])
        self.assertEqual(first["sales_orders"], ["SO-1001"])

        wo = Order.objects.get(code="WO-1001")
        self.assertEqual(wo.qty, 12)
        self.assertEqual(wo.source, "erpnext")
        self.assertEqual(wo.priority, 3)
        self.assertEqual(wo.due_date.date(), datetime(2026, 12, 5).date())

        second = sync_work_orders(adapter, site_code="SZ")
        self.assertEqual((second["created"], second["updated"]), (0, 2))
        self.assertEqual(Order.objects.filter(code="WO-1001").count(), 1)

    def test_yonyou_work_orders_normalized(self):
        session = FakeSession({
            "/api/work-orders": {"data": [
                {"cMoCode": "MO-77", "cInvCode": "P-1001", "iQuantity": 9, "dDueDate": "2026-12-10",
                 "cSourceOrderCode": "SO-77", "priority": 1},
            ]},
        })
        adapter = erp.YonyouAdapter("http://u8.local", token="t", session=session)
        result = sync_work_orders(adapter, site_code="SZ")
        self.assertEqual(result["created"], 1)
        mo = Order.objects.get(code="MO-77")
        self.assertEqual((mo.qty, mo.priority, mo.source), (9, 1, "yonyou"))

    def test_missing_site_raises(self):
        session = FakeSession({"/api/work-orders": {"data": []}})
        adapter = erp.YonyouAdapter("http://u8.local", token="t", session=session)
        with self.assertRaises(erp.ErpError):
            sync_work_orders(adapter, site_code="NOT-EXIST")


class SiteCapacityTests(BaseSeed):
    def test_site_capacity_groups_by_site(self):
        self.solve(strategy="balanced", time_limit=2)
        client = self.login("planner")
        resp = client.get("/api/capacity/site")
        self.assertEqual(resp.status_code, 200, resp.content[:200])
        body = resp.json()
        self.assertTrue(body["sites"], "按厂区产能为空")
        codes = {s["code"] for s in body["sites"]}
        self.assertGreaterEqual(len(codes), 2, f"厂区维度过少：{codes}")
        self.assertGreater(sum(s["planned_hours"] for s in body["sites"]), 0)
        self.assertTrue(any(s["subcontract"] for s in body["sites"]), "外协厂未出现在产能视图")
        outsourced = [s for s in body["sites"] if s["subcontract"]]
        self.assertTrue(all(s["utilization"] is None for s in outsourced))
        self.assertIn("basis", body)
        for site in body["sites"]:
            if not site["subcontract"]:
                self.assertGreater(site["capacity_hours"], 0, f"{site['code']} 产能为 0")

    def test_site_capacity_requires_login(self):
        client = self.login("viewer")
        resp = client.get("/api/capacity/site")
        self.assertEqual(resp.status_code, 200)
