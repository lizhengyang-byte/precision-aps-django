"""ERP 订单同步：python manage.py erp_sync --adapter erpnext --base-url ... --token ..."""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from integration import erp


class Command(BaseCommand):
    help = "从 ERPNext / 用友 / 金蝶拉取销售订单并幂等入 APS"

    def add_arguments(self, parser):
        parser.add_argument("--adapter", required=True, choices=["erpnext", "yonyou", "kingdee"])
        parser.add_argument("--base-url", required=True)
        parser.add_argument("--token", default="")
        parser.add_argument("--site", default="SZ")
        parser.add_argument("--acct-id", default="")
        parser.add_argument("--username", default="")
        parser.add_argument("--password", default="")

    def handle(self, *args, **options):
        kwargs = {"base_url": options["base_url"]}
        if options["adapter"] in ("erpnext", "yonyou"):
            kwargs["token"] = options["token"]
        else:
            kwargs.update(acct_id=options["acct_id"], username=options["username"], password=options["password"])
        adapter = erp.make_adapter(options["adapter"], **kwargs)
        try:
            result = erp.sync_orders(adapter, site_code=options["site"])
        except erp.ErpError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(
            f"{result['source']}：新增 {result['created']}，更新 {result['updated']}，跳过 {result['skipped']}"))
        if result["new_products"]:
            self.stdout.write(self.style.WARNING(
                f"新建了 {len(result['new_products'])} 个缺少工艺的产品：{', '.join(result['new_products'][:5])}，请补工艺路线"))
