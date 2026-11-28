"""多厂产能视图：按厂区/外协厂聚合当前版本的占用与能力，回答“哪个厂还有余量”。

与 /api/capacity（按设备按天）互补：这里按 Site 汇总，便于总部计划做跨厂调配。
"""

from __future__ import annotations

from api.views import ApiView
from core.models import Site
from planning import services


class SiteCapacityView(ApiView):
    def get(self, request):
        version = services.current_version()
        if not version:
            return self.json({"sites": [], "basis": "无排产版本"})

        calendar_hours = float(version.metrics.get("kpis", {}).get("makespan_calendar_hours") or 0)
        rows = list(version.assignments.select_related("workcenter__site", "order"))
        if rows and not calendar_hours:
            # 手工调整生成的版本可能没有 KPI，退回用实际占用跨度估算日历窗口
            calendar_hours = max((max(a.end for a in rows) - min(a.start for a in rows)).total_seconds() / 3600, 0)
        by_site: dict[str, dict] = {}
        for a in rows:
            site = a.workcenter.site
            item = by_site.setdefault(site.code, {
                "code": site.code, "name": site.name, "subcontract": site.is_subcontract,
                "transfer_hours": site.transfer_hours, "workcenters": set(),
                "planned_minutes": 0.0, "outsource_minutes": 0.0, "orders": set(),
            })
            item["workcenters"].add(a.workcenter.code)
            minutes = max((a.end - a.start).total_seconds() / 60, 0)
            item["planned_minutes"] += minutes
            if a.is_outsource or site.is_subcontract:
                item["outsource_minutes"] += minutes
            item["orders"].add(a.order.code)

        out = []
        for site in Site.objects.filter(active=True).order_by("code"):
            item = by_site.get(site.code, {
                "code": site.code, "name": site.name, "subcontract": site.is_subcontract,
                "transfer_hours": site.transfer_hours, "workcenters": set(),
                "planned_minutes": 0.0, "outsource_minutes": 0.0, "orders": set(),
            })
            wc_count = 0 if site.is_subcontract else site.workcenters.filter(active=True, is_outsource=False).count()
            capacity_minutes = calendar_hours * 60 * wc_count if not site.is_subcontract else 0
            utilization = round(min(item["planned_minutes"] / capacity_minutes, 1.0), 3) if capacity_minutes else None
            out.append({
                "code": item["code"],
                "name": item["name"],
                "subcontract": site.is_subcontract,
                "transfer_hours": site.transfer_hours,
                "workcenters": sorted(item["workcenters"]),
                "assignments": len([a for a in rows if a.workcenter.site.code == site.code]),
                "orders": len(item["orders"]),
                "planned_hours": round(item["planned_minutes"] / 60, 2),
                "capacity_hours": round(capacity_minutes / 60, 2),
                "utilization": utilization,
            })
        return self.json({
            "version": version.id,
            "calendar_hours": calendar_hours,
            "sites": out,
            "basis": "产能=厂区在用设备数×计划窗口日历分钟；利用率=已排工序分钟/产能，外协厂不计算本地产能。",
        })
