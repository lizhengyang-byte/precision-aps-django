"""ERP 生产工单（Work Order / 生产订单）同步。

销售订单回答“客户要什么”，生产工单回答“车间做哪一批”。两者在 ERP 里是不同单据，
APS 需要工单级数量与计划完工日，不能只靠销售订单推算。本模块与 erp.py 分离，
避免改动已验证的销售订单链路；适配器仍复用 BaseAdapter 的会话与鉴权。
"""

from __future__ import annotations

import logging
from typing import Any

from django.db import transaction

from core.models import Product, Site
from planning.models import Order

from .erp import BaseAdapter, ErpError, _parse_due

log = logging.getLogger("aps.integration")

WORK_ORDER_FIELDS = {
    "erpnext": ["name", "production_item", "qty", "planned_end_date", "sales_order", "status"],
    "yonyou": ["cMoCode", "cInvCode", "iQuantity", "dDueDate", "cSourceOrderCode"],
    "kingdee": ["FBillNo", "FMaterialId.FNumber", "FQty", "FPlanFinishDate"],
}


def _get(adapter: BaseAdapter, path: str, params: dict | None = None, headers: dict | None = None) -> Any:
    return adapter._get(path, params=params, headers=headers)  # noqa: SLF001 - 适配器内部复用


def fetch_work_orders(adapter: BaseAdapter) -> list[dict]:
    """按适配器类型拉取工单原始行；返回统一字段：code/product_code/qty/due_date/sales_order/priority。"""
    kind = adapter.source
    if kind == "erpnext":
        token = getattr(adapter, "token", "")
        data = _get(
            adapter,
            "/api/resource/Work Order",
            params={
                "fields": '["name","production_item","qty","planned_end_date","sales_order","status"]',
                "filters": '[["status","not in",["Closed","Cancelled","Stopped"]]]',
                "limit_page_length": 200,
            },
            headers={"Authorization": f"token {token}"} if token else {},
        )
        rows = data.get("data", [])
        return [
            {
                "code": r.get("name"),
                "product_code": r.get("production_item"),
                "qty": r.get("qty", 1),
                "due_date": r.get("planned_end_date"),
                "sales_order": r.get("sales_order", ""),
                "priority": 3 if r.get("status") in ("In Process", "Material Reserved") else 2,
            }
            for r in rows
        ]

    if kind == "yonyou":
        token = getattr(adapter, "token", "")
        data = _get(adapter, "/api/work-orders", headers={"Authorization": f"Bearer {token}"} if token else {})
        rows = data.get("data") or data.get("rows") or []
        return [
            {
                "code": r.get("cMoCode") or r.get("moCode") or r.get("code"),
                "product_code": r.get("cInvCode") or r.get("inventoryCode"),
                "qty": r.get("iQuantity") or r.get("qty") or 1,
                "due_date": r.get("dDueDate") or r.get("dueDate"),
                "sales_order": r.get("cSourceOrderCode", ""),
                "priority": int(r.get("priority", 2)),
            }
            for r in rows
        ]

    if kind == "kingdee":
        login = getattr(adapter, "_login", None)
        if callable(login):
            login()
        data = adapter._post(  # noqa: SLF001
            "/K3Cloud/Kingdee.BOS.WebApi.ServicesStub.DynamicFormService.ExecuteBillQuery.common.api",
            json={
                "data": {
                    "FormId": "PRD_MO",
                    "FieldKeys": ",".join(WORK_ORDER_FIELDS["kingdee"]),
                    "FilterString": "FStatus='10'",
                    "TopRowCount": 200,
                }
            },
        )
        rows = [dict(zip(WORK_ORDER_FIELDS["kingdee"], r)) for r in (data.get("Result") or [])]
        return [
            {
                "code": r.get("FBillNo"),
                "product_code": r.get("FMaterialId.FNumber"),
                "qty": r.get("FQty") or 1,
                "due_date": r.get("FPlanFinishDate"),
                "sales_order": "",
                "priority": 2,
            }
            for r in rows
        ]

    raise ErpError(f"{kind} 未实现工单接口")


@transaction.atomic
def sync_work_orders(adapter: BaseAdapter, site_code: str = "SZ", create_missing_product: bool = True,
                     family_default: str = "GEN") -> dict:
    """工单幂等入 APS：同号更新数量/交期/优先级，新号创建；缺工艺产品建占位并回告。"""
    site = Site.objects.filter(code=site_code).first()
    if not site:
        raise ErpError(f"厂区 {site_code} 不存在")

    created = updated = skipped = 0
    missing_products: list[str] = []
    linked_sales: list[str] = []
    for row in fetch_work_orders(adapter):
        code = (row.get("code") or "").strip()
        if not code or not row.get("product_code"):
            skipped += 1
            continue
        product = Product.objects.filter(code=row["product_code"]).first()
        if not product and create_missing_product:
            product = Product.objects.create(
                code=row["product_code"], name=row["product_code"], family=family_default, materials=[]
            )
            missing_products.append(product.code)
        if not product:
            skipped += 1
            continue

        defaults = {
            "product": product,
            "site": site,
            "qty": max(1, int(float(row.get("qty") or 1))),
            "due_date": _parse_due(row.get("due_date")),
            "priority": int(row.get("priority") or 2),
            "source": adapter.source,
            "external_id": code,
        }
        existed = Order.objects.filter(code=code).first()
        if existed and existed.source and existed.source != adapter.source:
            skipped += 1
            continue
        Order.objects.update_or_create(code=code, defaults=defaults)
        created += 0 if existed else 1
        updated += 1 if existed else 0
        if row.get("sales_order"):
            linked_sales.append(str(row["sales_order"]))

    log.info("work orders synced: %s created=%s updated=%s skipped=%s", adapter.source, created, updated, skipped)
    return {
        "source": adapter.source,
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "new_products": missing_products,
        "sales_orders": sorted(set(linked_sales)),
    }
