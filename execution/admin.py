from django.contrib import admin

from execution.models import DowntimeEvent, Telemetry, WorkReport


@admin.register(WorkReport)
class ReportAdmin(admin.ModelAdmin):
    list_display = (
        "assignment", "kind", "good_qty", "scrap_qty", "source", "operator", "created_at")
    list_filter = ("kind", "source")


@admin.register(Telemetry)
class TelemetryAdmin(admin.ModelAdmin):
    list_display = ("workcenter", "state", "ts", "cycle_seconds", "count", "source")
    list_filter = ("state", "source")


@admin.register(DowntimeEvent)
class DownAdmin(admin.ModelAdmin):
    list_display = ("workcenter", "start", "end", "reason", "source")
