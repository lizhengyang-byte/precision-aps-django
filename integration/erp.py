"""ERP 集成：统一订单模型 + ERPNext / 用友 U8+ / 金蝶 K3Cloud 三个适配器。

适配器只做“拉取 + 归一化”，落库由 sync_orders 负责，保证重复同步幂等。
真实环境里各厂 ERP 字段差异大，这里把映射放在 mapping 字典，二次开发只需改映射。
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

import requests
from django.conf import settings
from django.db import transaction

from core.models import Product, Site
from planning.models import Order

log = logging.getLogger("aps.integration")


class ErpError(Exception):
    pass


class BaseAdapter:
    """适配器基类：子类实现 fetch_orders()，返回归一化前的原始行。"""

    source = "base"

    def __init__(self, base_url: str = "", timeout: int | None = None, session: Any = None):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout or settings.ERP_TIMEOUT_SECONDS
        self.session = session or requests.Session()

    def fetch_orders(self) -> list[dict]:
        raise NotImplementedError

    def normalize(self, row: dict) -> dict:
        raise NotImplementedError

    def pull_orders(self) -> list[dict]:
        return [self.normalize(r) for r in self.fetch_orders()]

    def _get(self, path: str, params: dict | None = None, headers: dict | None = None) -> Any:
        url = f"{self.base_url}{path}"
        resp = self.session.get(url, params=params, headers=headers, timeout=self.timeout)
        if resp.status_code >= 400:
            raise ErpError(f"{self.source} HTTP {resp.status_code}: {resp.text[:200]}")
        return resp.json()

    def _post(self, path: str, json: dict | None = None, headers: dict | None = None) -> Any:
        resp = self.session.post(f"{self.base_url}{path}", json=json, headers=headers, timeout=self.timeout)
        if resp.status_code >= 400:
            raise ErpError(f"{self.source} HTTP {resp.status_code}: {resp.text[:200]}")
        return resp.json()


class ERPNextAdapter(BaseAdapter):
    """ERPNext：/api/resource/Sales Order，Token 认证。"""

    source = "erpnext"

    def __init__(self, base_url, token: str = "", session=None):
        super().__init__(base_url, session=session)
        self.token = token

    def fetch_orders(self) -> list[dict]:
        data = self._get("/api/resource/Sales Order",
                         params={"fields": '["name","item_code","qty","delivery_date","customer","status"]',
                                 "filters": '[["status","not in",["Closed","Cancelled"]]]'},
                         headers={"Authorization": f"token {self.token}"} if self.token else {})
        return data.get("data", [])

    def normalize(self, row: dict) -> dict:
        return {
            "code": row.get("name"),
            "external_id": row.get("name"),
            "product_code": row.get("item_code"),
            "qty": int(float(row.get("qty", 1))),
            "due_date": row.get("delivery_date"),
            "priority": 3 if row.get("status") in ("To Deliver", "Overdue") else 2,
            "customer": row.get("customer", ""),
        }


class YonyouAdapter(BaseAdapter):
    """用友 U8+/YonSuite：按约定 REST 接口（/api/orders）返回销售订单。"""

    source = "yonyou"

    def __init__(self, base_url, token: str = "", path: str = "/api/orders", session=None):
        super().__init__(base_url, session=session)
        self.token = token
        self.path = path

    def fetch_orders(self) -> list[dict]:
        data = self._get(self.path, headers={"Authorization": f"Bearer {self.token}"} if self.token else {})
        return data.get("data") or data.get("rows") or []

    def normalize(self, row: dict) -> dict:
        return {
            "code": row.get("cOrderCode") or row.get("orderCode") or row.get("code"),
            "external_id": row.get("id"),
            "product_code": row.get("cInvCode") or row.get("inventoryCode") or row.get("product"),
            "qty": int(float(row.get("iQuantity") or row.get("qty") or 1)),
            "due_date": row.get("dDueDate") or row.get("dueDate"),
            "priority": int(row.get("priority", 2)),
            "customer": row.get("cCusName", ""),
        }


class KingdeeAdapter(BaseAdapter):
    """金蝶 K3Cloud：ExecuteBillQuery 表单查询，返回字段按 mapping 重排。"""

    source = "kingdee"

    FIELDS = ["FBillNo", "FMaterialId.FNumber", "FQty", "FDeliveryDate", "FCustomerId.FName"]

    def __init__(self, base_url, acct_id: str = "", username: str = "", password: str = "", session=None):
        super().__init__(base_url, session=session)
        self.acct_id, self.username, self.password = acct_id, username, password

    def _login(self) -> str:
        resp = self._post("/K3Cloud/Kingdee.BOS.WebApi.ServicesStub.AuthService.ValidateUser.common.api",
                          json={"acctID": self.acct_id, "username": self.username, "password": self.password, "lcid": 2052})
        token = (resp.get("LoginResultType") == 1) and "ok"
        if not token:
            raise ErpError("金蝶登录失败，检查 acctID/账号/密码")
        return "ok"

    def fetch_orders(self) -> list[dict]:
        self._login()
        data = self._post("/K3Cloud/Kingdee.BOS.WebApi.ServicesStub.DynamicFormService.ExecuteBillQuery.common.api",
                          json={"data": {"FormId": "SAL_SaleOrder", "FieldKeys": ",".join(self.FIELDS),
                                         "FilterString": "FCloseStatus='A'", "TopRowCount": 200}})
        rows = data.get("Result") or []
        return [dict(zip(self.FIELDS, r)) for r in rows]

    def normalize(self, row: dict) -> dict:
        return {
            "code": row.get("FBillNo"),
            "external_id": row.get("FBillNo"),
            "product_code": row.get("FMaterialId.FNumber"),
            "qty": int(float(row.get("FQty") or 1)),
            "due_date": row.get("FDeliveryDate"),
            "priority": 2,
            "customer": row.get("FCustomerId.FName", ""),
        }


def make_adapter(kind: str, **kwargs) -> BaseAdapter:
    registry = {"erpnext": ERPNextAdapter, "yonyou": YonyouAdapter, "kingdee": KingdeeAdapter}
    if kind not in registry:
        raise ErpError(f"未知适配器 {kind}，可选 {'/'.join(registry)}")
    return registry[kind](**kwargs)


def _parse_due(value, default=None) -> datetime:
    if isinstance(value, datetime):
        return value
    if not value:
        return default or datetime.now().replace(hour=17, minute=0, second=0, microsecond=0)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            text = str(value).split("T")[0] if fmt == "%Y-%m-%d" else str(value)
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return default or datetime.now().replace(hour=17, minute=0, second=0, microsecond=0)


@transaction.atomic
def sync_orders(adapter: BaseAdapter, site_code: str = "SZ", create_missing_product: bool = True,
                family_default: str = "GEN") -> dict:
    site = Site.objects.filter(code=site_code).first()
    if not site:
        raise ErpError(f"厂区 {site_code} 不存在")
    created = updated = skipped = 0
    missing_products: list[str] = []
    for row in adapter.pull_orders():
        code = row.get("code")
        if not code:
            skipped += 1
            continue
        product = Product.objects.filter(code=row.get("product_code")).first()
        if not product and create_missing_product:
            product = Product.objects.create(
                code=row["product_code"], name=row.get("product_code"), family=family_default, materials=[])
            missing_products.append(product.code)
        if not product:
            skipped += 1
            continue
        defaults = {
            "product": product, "site": site, "qty": max(1, int(row.get("qty") or 1)),
            "due_date": _parse_due(row.get("due_date")),
            "priority": int(row.get("priority") or 2),
            "source": adapter.source,
            "external_id": str(row.get("external_id") or code),
            "status": "open",
        }
        obj, was_created = Order.objects.update_or_create(code=str(code), defaults=defaults)
        if was_created:
            created += 1
        elif obj.status in ("scheduled", "closed"):
            obj.due_date = defaults["due_date"]
            obj.qty = defaults["qty"]
            obj.save(update_fields=["due_date", "qty"])
            updated += 1
        else:
            updated += 1
    log.info("ERP sync %s: created=%s updated=%s skipped=%s", adapter.source, created, updated, skipped)
    return {"source": adapter.source, "created": created, "updated": updated, "skipped": skipped,
            "new_products": missing_products}
