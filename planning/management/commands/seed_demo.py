"""演示数据：两厂区 + 外协、四类精密加工产品族、换型矩阵、缺料订单与四个角色账号。

用法：python manage.py seed_demo [--reset] [--solve]
"""

from __future__ import annotations

from datetime import datetime, timedelta

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand

from core.models import Material, Product, Routing, SetupRule, Site, UserProfile, WorkCenter, Worker
from execution.models import Telemetry
from planning.models import Assignment, Order, ScheduleVersion
from planning.services import allocate_materials, run_schedule


class Command(BaseCommand):
    help = "灌入演示车间数据并可选地执行一次排产"

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="清空业务数据后重建")
        parser.add_argument("--solve", action="store_true", help="灌数据后立即排产")
        parser.add_argument("--time-limit", type=float, default=6.0)

    def handle(self, *args, **options):
        if options["reset"]:
            for model in (Assignment, ScheduleVersion, Telemetry):
                model.objects.all().delete()
            Order.objects.all().delete()
            Routing.objects.all().delete()
            Product.objects.all().delete()
            WorkCenter.objects.all().delete()
            Worker.objects.all().delete()
            Site.objects.all().delete()
            SetupRule.objects.all().delete()
            Material.objects.all().delete()
        self.seed()
        if options["solve"]:
            result = run_schedule(strategy="auto", time_limit=options["time_limit"], note="演示初始化")
            k = result["metrics"]["kpis"]
            self.stdout.write(self.style.SUCCESS(
                f"版本 #{result['id']} {result['solver']}：按期 {k['orders_on_time']}/{k['orders_total']}，"
                f"换型 {k['changeovers']} 次，外协 {k['outsource_hours']} 工时"))

    def seed(self):
        now = datetime.now().replace(second=0, microsecond=0)
        sz, _ = Site.objects.get_or_create(code="SZ", defaults={"name": "深圳精密一厂", "region": "华南"})
        cd, _ = Site.objects.get_or_create(code="CD", defaults={"name": "成都分厂", "region": "西南", "transfer_hours": 16})
        wx, _ = Site.objects.get_or_create(code="WX", defaults={"name": "无锡外协", "region": "华东",
                                                               "is_subcontract": True, "transfer_hours": 24})

        wc_specs = [
            ("SZ", "CNC-M01", "三轴加工中心", "CNC", 2, 1.0, 95), ("SZ", "CNC-M02", "三轴加工中心", "CNC", 2, 1.1, 95),
            ("SZ", "CNC-M03", "五轴加工中心", "CNC", 1, 1.2, 160), ("SZ", "TURN-T01", "车削中心", "TURN", 2, 0.9, 70),
            ("SZ", "GRD-M01", "平面磨床", "GRD", 2, 1.0, 80), ("SZ", "EDM-E01", "慢走丝", "WIRE", 1, 1.0, 120),
            ("CD", "CNC-C01", "三轴加工中心", "CNC", 2, 1.15, 90), ("CD", "GRD-C01", "平面磨床", "GRD", 2, 1.0, 75),
        ]
        for site_code, code, name, kind, precision, eff, cost in wc_specs:
            site = {"SZ": sz, "CD": cd}[site_code]
            WorkCenter.objects.get_or_create(code=code, defaults=dict(
                site=site, name=name, kind=kind, precision=precision, efficiency=eff, cost_per_hour=cost))
        WorkCenter.objects.get_or_create(code="WX-OUT-CNC", defaults=dict(
            site=wx, name="外协加工（CNC）", kind="CNC", precision=2, efficiency=1.3, cost_per_hour=140, is_outsource=True))

        worker_specs = [
            ("W-001", "张伟", sz, 3, {"CNC": 3, "TURN": 2, "GRD": 2}),
            ("W-002", "李娜", sz, 3, {"CNC": 2, "GRD": 3}),
            ("W-003", "王强", sz, 2, {"CNC": 2, "WIRE": 2}),
            ("W-004", "赵敏", sz, 2, {"TURN": 3, "GRD": 2}),
            ("W-005", "陈磊", cd, 2, {"CNC": 2, "GRD": 2}),
        ]
        for code, name, site, level, skills in worker_specs:
            Worker.objects.get_or_create(code=code, defaults=dict(site=site, name=name, level=level, skills=skills))

        families = ["ALU", "SS", "TI", "CU"]
        minutes = {("ALU", "SS"): 90, ("SS", "ALU"): 120, ("ALU", "TI"): 180, ("TI", "ALU"): 200,
                   ("SS", "TI"): 150, ("TI", "SS"): 150, ("CU", "ALU"): 60, ("CU", "SS"): 75}
        for frm in families:
            for to in families:
                if frm == to:
                    continue
                SetupRule.objects.get_or_create(machine_kind="CNC", from_family=frm, to_family=to,
                                                defaults={"minutes": minutes.get((frm, to), 100)})

        mats = [("M-AL6061", "铝棒 6061", 1800, 24), ("M-SS304", "不锈钢 304", 900, 36),
                ("M-TI-G5", "钛合金 TC4", 60, 120), ("M-CU-T2", "紫铜 T2", 400, 48)]
        for code, name, stock, lead in mats:
            Material.objects.get_or_create(code=code, defaults=dict(name=name, stock_qty=stock, lead_time_hours=lead))

        product_specs = [
            ("P-1001", "铝合金腔体", "ALU", [{"code": "M-AL6061", "qty_per": 1.2}], [
                (1, "粗铣", "CNC", [{"kind": "CNC", "precision": 2, "factor": 1.0},
                                    {"kind": "TURN", "precision": 2, "factor": 1.5}], 0.9, 12),
                (2, "精铣", "CNC", [{"kind": "CNC", "precision": 1, "factor": 1.2}], 0.6, 8),
                (3, "平面磨", "GRD", [{"kind": "GRD", "precision": 2, "factor": 1.0}], 0.35, 6),
            ]),
            ("P-2001", "不锈钢轴", "SS", [{"code": "M-SS304", "qty_per": 0.6}], [
                (1, "车削", "TURN", [{"kind": "TURN", "precision": 2, "factor": 1.0}], 0.8, 10),
                (2, "精磨", "GRD", [{"kind": "GRD", "precision": 2, "factor": 1.0}], 0.5, 8),
            ]),
            ("P-3001", "钛合金薄壁件", "TI", [{"code": "M-TI-G5", "qty_per": 0.9}], [
                (1, "五轴铣", "CNC", [{"kind": "CNC", "precision": 1, "factor": 1.6}], 2.4, 25),
                (2, "慢走丝", "WIRE", [{"kind": "WIRE", "precision": 1, "factor": 1.0}], 1.0, 14),
            ]),
            ("P-4001", "紫铜电极", "CU", [{"code": "M-CU-T2", "qty_per": 0.4}], [
                (1, "铣削", "CNC", [{"kind": "CNC", "precision": 2, "factor": 0.9}], 0.5, 8),
                (2, "精磨", "GRD", [{"kind": "GRD", "precision": 2, "factor": 0.8}], 0.3, 5),
            ]),
            ("P-5001", "铝合金支架", "ALU", [{"code": "M-AL6061", "qty_per": 0.5}], [
                (1, "铣削", "CNC", [{"kind": "CNC", "precision": 2, "factor": 0.8}], 0.45, 8),
            ]),
        ]
        for code, name, family, mats_json, routes in product_specs:
            product, _ = Product.objects.get_or_create(code=code, defaults=dict(
                name=name, family=family, materials=mats_json))
            for seq, op, process, alts, std, setup in routes:
                Routing.objects.get_or_create(product=product, seq=seq, defaults=dict(
                    name=op, process_type=process, alternatives=alts,
                    min_precision=1 if any(a["precision"] == 1 for a in alts) else 2,
                    std_minutes=std, setup_minutes=setup, required_level=2, outsourceable=True))

        orders = [
            ("SO-20261128-01", "P-1001", sz, 40, 2, 3), ("SO-20261128-02", "P-3001", sz, 12, 4, 3),
            ("SO-20261128-03", "P-2001", sz, 60, 5, 2), ("SO-20261128-04", "P-4001", sz, 80, 6, 2),
            ("SO-20261128-05", "P-5001", sz, 120, 7, 1), ("SO-20261128-06", "P-1001", sz, 30, 8, 2),
            ("SO-20261128-07", "P-3001", cd, 8, 9, 2), ("SO-20261128-08", "P-2001", cd, 25, 10, 1),
            ("SO-20261128-09", "P-4001", sz, 50, 11, 1), ("SO-20261128-10", "P-1001", sz, 18, 12, 2),
            ("SO-20261128-11", "P-5001", sz, 200, 13, 1), ("SO-20261128-12", "P-2001", sz, 35, 14, 3),
        ]
        for code, product_code, site, qty, days, priority in orders:
            Order.objects.get_or_create(code=code, defaults=dict(
                product=Product.objects.get(code=product_code), site=site, qty=qty,
                due_date=now + timedelta(days=days), priority=priority, status="open", source="manual"))

        for username, password, role in [("admin", "Admin@12345", "admin"), ("planner", "Planner@12345", "planner"),
                                         ("operator", "Operator@12345", "operator"),
                                         ("viewer", "Viewer@12345", "viewer")]:
            user, created = User.objects.get_or_create(
                username=username,
                defaults={"is_staff": username == "admin", "is_superuser": username == "admin"})
            if created:
                user.set_password(password)
                user.save()
            UserProfile.objects.get_or_create(user=user, defaults={"role": role, "site": sz})

        allocate_materials()
        self.stdout.write(self.style.SUCCESS("演示数据就绪：2 个生产厂区 + 1 个外协厂、5 个产品、12 张订单"))
