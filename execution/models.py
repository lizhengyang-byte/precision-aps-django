"""执行层：报工流水、扫码、设备数采与停机事件。"""

from __future__ import annotations

from django.db import models

from core.models import WorkCenter, Worker
from planning.models import Assignment


class WorkReport(models.Model):
    """一次报工：开工/完工/报数。扫码与手工都写同一张表，OEE 与进度都读它。"""

    KINDS = (("start", "开工"), ("finish", "完工"), ("progress", "报数"))
    SOURCES = (("barcode", "扫码"), ("manual", "手工"), ("erp", "ERP"), ("telemetry", "数采"))
    assignment = models.ForeignKey(Assignment, on_delete=models.CASCADE, related_name="reports")
    kind = models.CharField(max_length=10, choices=KINDS)
    good_qty = models.PositiveIntegerField(default=0)
    scrap_qty = models.PositiveIntegerField(default=0)
    operator = models.ForeignKey(Worker, null=True, blank=True, on_delete=models.SET_NULL)
    source = models.CharField(max_length=12, choices=SOURCES, default="manual")
    barcode = models.CharField(max_length=64, blank=True)
    note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-id"]


class Telemetry(models.Model):
    """设备状态/节拍上报。MQTT 或 OPC UA 网关写入，OEE 性能率由它计算。"""

    STATES = (("running", "运行"), ("idle", "待机"), ("down", "故障"), ("setup", "换型"))
    workcenter = models.ForeignKey(WorkCenter, on_delete=models.CASCADE, related_name="telemetry")
    state = models.CharField(max_length=10, choices=STATES)
    ts = models.DateTimeField(db_index=True)
    cycle_seconds = models.FloatField(null=True, blank=True, help_text="最近一件实际节拍")
    count = models.PositiveIntegerField(default=0, help_text="本次上报的合格件数")
    source = models.CharField(max_length=12, default="mqtt")
    raw = models.JSONField(default=dict)

    class Meta:
        ordering = ["-ts"]
        indexes = [models.Index(fields=["workcenter", "ts"])]


class DowntimeEvent(models.Model):
    workcenter = models.ForeignKey(WorkCenter, on_delete=models.CASCADE, related_name="downtimes")
    start = models.DateTimeField()
    end = models.DateTimeField(null=True, blank=True)
    reason = models.CharField(max_length=64, blank=True)
    source = models.CharField(max_length=12, default="manual")

    class Meta:
        ordering = ["-start"]

    def minutes_till(self, till) -> float:
        end = self.end or till
        return max(0.0, (end - self.start).total_seconds() / 60)
