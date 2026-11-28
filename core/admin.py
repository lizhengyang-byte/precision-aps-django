"""Django Admin：主数据维护入口，便于二次开发与现场运维。"""

from django.contrib import admin

from core.models import Material, Product, Routing, SetupRule, Site, UserProfile, WorkCenter, Worker


class RoutingInline(admin.TabularInline):
    model = Routing
    extra = 0


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "family")
    search_fields = ("code", "name")
    inlines = [RoutingInline]


@admin.register(WorkCenter)
class WorkCenterAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "kind", "precision", "site", "is_outsource", "active")
    list_filter = ("kind", "site", "is_outsource", "active")


@admin.register(Worker)
class WorkerAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "level", "site", "active")
    list_filter = ("site", "active")


@admin.register(SetupRule)
class SetupRuleAdmin(admin.ModelAdmin):
    list_display = ("machine_kind", "workcenter", "from_family", "to_family", "minutes")
    list_filter = ("machine_kind",)


@admin.register(Site)
class SiteAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "region", "is_subcontract", "transfer_hours")


@admin.register(Material)
class MaterialAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "stock_qty", "lead_time_hours")


@admin.register(UserProfile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "role", "site")
