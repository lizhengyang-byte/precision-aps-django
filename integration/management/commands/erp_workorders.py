"""ERP 生产工单同步：python manage.py erp_workorders --adapter erpnext --base-url ... --token ..."""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from integration import erp
from integration.workorders import sync_work_orders


class Command(BaseCommand):
    help = "从 ERPNext / 用友 / 金蝶拉取生产工单（Work Order / 生产订单）并幂等入 APS"

    def add_arguments(self, parser):
        parser.add_argument("--adapter", required=True, choices=["erpnext", "yonyou", "kingdee"])
        parser.add_argument("--base-url", required=True)
        parser.add_argument("--token", default="")
        parser.add_argument("--site", default="SZ")
        parser.add_argument("--acct-id", default="")
        parser.add_argument("--username", default="")
        parser.add_argument("--password", default="")
        parser.add_argument("--no-create-product", action="store_true", help="缺产品时跳过而不是建占位")

    def handle(self, *args, **options):
        kwargs = {"base_url": options["base_url"]}
        if options["adapter"] in ("erpnext", "yonyou"):
            kwargs["token"] = options["token"]
        else:
            kwargs.update(acct_id=options["acct_id"], username=options["username"], password=options["password"])
        adapter = erp.make_adapter(options["adapter"], **kwargs)
        try:
            result = sync_work_orders(
                adapter, site_code=options["site"], create_missing_product=not options["no_create_product"]
            )
        except erp.ErpError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(
            f"{result['source']} 工单：新增 {result['created']}，更新 {result['updated']}，跳过 {result['skipped']}"))
        if result["sales_orders"]:
            self.stdout.write(f"关联销售订单 {len(result['sales_orders'])} 个：{', '.join(result['sales_orders'][:5])}")
        if result["new_products"]:
            self.stdout.write(self.style.WARNING(
                f"新建 {len(result['new_products'])} 个缺工艺产品：{', '.join(result['new_products'][:5])}，请补工艺路线"))
