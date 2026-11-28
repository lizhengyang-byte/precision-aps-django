"""订单、排产版本与工序分配。"""

from __future__ import annotations

from django.db import models

from core.models import Product, Site, WorkCenter, Worker


class Order(models.Model):
    STATUS = (
        ("open", "待排产"),
        ("scheduled", "已排产"),
        ("closed", "已关闭"),
        ("split", "已拆批"),
    )
    code = models.CharField(max_length=32, unique=True)
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="orders")
    site = models.ForeignKey(Site, on_delete=models.PROTECT, related_name="orders")
    qty = models.PositiveIntegerField(default=1)
    due_date = models.DateTimeField()
    priority = models.PositiveSmallIntegerField(default=2, help_text="1 普通 / 2 较高 / 3 紧急")
    status = models.CharField(max_length=16, choices=STATUS, default="open")
    release_at = models.DateTimeField(null=True, blank=True)
    material_ready_at = models.DateTimeField(null=True, blank=True, help_text="齐套时间，排产最早开工约束")
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.CASCADE, related_name="batches")
    batch_no = models.PositiveSmallIntegerField(default=1)
    source = models.CharField(max_length=24, blank=True, help_text="erpnext/yonyou/kingdee/manual")
    external_id = models.CharField(max_length=64, blank=True)

    class Meta:
        ordering = ["due_date", "-priority", "code"]

    def effective_release(self):
        return self.release_at or self.material_ready_at

    def __str__(self) -> str:
        return f"{self.code}[{self.qty}]"


class ScheduleVersion(models.Model):
    STATUS = (
        ("ok", "草稿"),
        ("submitted", "待审批"),
        ("approved", "已审批"),
        ("published", "执行中"),
        ("rejected", "已驳回"),
        ("archived", "已归档"),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    strategy = models.CharField(max_length=24, default="auto")
    solver = models.CharField(max_length=32, blank=True)
    status = models.CharField(max_length=16, choices=STATUS, default="ok")
    time_limit = models.FloatField(default=20)
    solve_seconds = models.FloatField(default=0)
    horizon_start = models.DateTimeField()
    note = models.CharField(max_length=200, blank=True)
    metrics = models.JSONField(default=dict)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL)
    scope = models.CharField(max_length=16, default="global", help_text="global 或 site:CODE")

    class Meta:
        ordering = ["-id"]

    def __str__(self) -> str:
        return f"v{self.id} {self.strategy} {self.status}"


class Assignment(models.Model):
    STATUS = (
        ("planned", "计划"),
        ("doing", "执行中"),
        ("done", "已完工"),
    )
    version = models.ForeignKey(ScheduleVersion, on_delete=models.CASCADE, related_name="assignments")
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="assignments")
    seq = models.PositiveSmallIntegerField()
    op_name = models.CharField(max_length=48)
    process_type = models.CharField(max_length=16, blank=True)
    workcenter = models.ForeignKey(WorkCenter, on_delete=models.PROTECT, related_name="assignments")
    worker = models.ForeignKey(Worker, null=True, blank=True, on_delete=models.SET_NULL, related_name="assignments")
    start = models.DateTimeField()
    end = models.DateTimeField()
    qty = models.PositiveIntegerField(default=1)
    priority = models.PositiveSmallIntegerField(default=2)
    status = models.CharField(max_length=12, choices=STATUS, default="planned")
    frozen = models.BooleanField(default=False, help_text="冻结窗口内或已开工，手工调整不可移动")
    setup_minutes = models.PositiveIntegerField(default=0, help_text="相对前序换型分钟")
    is_outsource = models.BooleanField(default=False)
    good_qty = models.PositiveIntegerField(default=0)
    scrap_qty = models.PositiveIntegerField(default=0)
    actual_start = models.DateTimeField(null=True, blank=True)
    actual_end = models.DateTimeField(null=True, blank=True)
    manual_moved = models.BooleanField(default=False)

    class Meta:
        ordering = ["start", "workcenter__code"]
        indexes = [models.Index(fields=["version", "workcenter"])]

    @property
    def duration_minutes(self) -> int:
        return int((self.end - self.start).total_seconds() // 60)

    def __str__(self) -> str:
        return f"{self.order.code}-{self.seq} {self.workcenter.code}"
