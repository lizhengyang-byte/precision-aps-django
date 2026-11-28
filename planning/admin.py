from django.contrib import admin

from planning.models import Assignment, Order, ScheduleVersion


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("code", "product", "site", "qty", "due_date", "priority", "status", "source")
    list_filter = ("status", "site", "priority", "source")
    search_fields = ("code", "product__code")


class AssignmentInline(admin.TabularInline):
    model = Assignment
    extra = 0
    fields = ("order", "seq", "workcenter", "worker", "start", "end", "status", "frozen", "setup_minutes")


@admin.register(ScheduleVersion)
class VersionAdmin(admin.ModelAdmin):
    list_display = ("id", "strategy", "solver", "status", "scope", "solve_seconds", "created_at")
    list_filter = ("status", "strategy", "scope")
    inlines = [AssignmentInline]
