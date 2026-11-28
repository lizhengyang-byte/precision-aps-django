"""主数据：厂区、设备、人员、产品工艺、换型矩阵、物料与审计。"""

from __future__ import annotations

from django.conf import settings
from django.db import models


class Site(models.Model):
    """厂区/车间。外包厂区用 is_subcontract=True，参与全局排产但不占本厂产能。"""

    code = models.CharField(max_length=16, unique=True)
    name = models.CharField(max_length=64)
    region = models.CharField(max_length=32, blank=True)
    is_subcontract = models.BooleanField(default=False)
    transfer_hours = models.FloatField(default=0, help_text="跨厂区转运/沟通提前期（小时）")
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]

    def __str__(self) -> str:
        return f"{self.code} {self.name}"


class WorkCenter(models.Model):
    """设备/工作中心。kind 相同的设备可互为替代。"""

    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="workcenters")
    code = models.CharField(max_length=24, unique=True)
    name = models.CharField(max_length=64)
    kind = models.CharField(max_length=16, help_text="CNC/GRD/EDM/TURN/WIRE...")
    precision = models.PositiveSmallIntegerField(default=2, help_text="精度等级，1 最高")
    efficiency = models.FloatField(default=1.0, help_text="节拍修正系数，越大越慢")
    cost_per_hour = models.FloatField(default=80.0)
    is_outsource = models.BooleanField(default=False)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["site__code", "code"]

    def __str__(self) -> str:
        return self.code


class Worker(models.Model):
    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="workers")
    code = models.CharField(max_length=24, unique=True)
    name = models.CharField(max_length=32)
    level = models.PositiveSmallIntegerField(default=2)
    skills = models.JSONField(default=dict, help_text='{"CNC": 3, "GRD": 2}')
    hourly_cost = models.FloatField(default=45.0)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]

    def __str__(self) -> str:
        return f"{self.code} {self.name}"


class SetupRule(models.Model):
    """换型矩阵：同一设备上从 A 产品族切到 B 产品族的准备分钟。"""

    workcenter = models.ForeignKey(WorkCenter, null=True, blank=True, on_delete=models.CASCADE)
    machine_kind = models.CharField(max_length=16, blank=True)
    from_family = models.CharField(max_length=16)
    to_family = models.CharField(max_length=16)
    minutes = models.PositiveIntegerField(default=0)

    class Meta:
        unique_together = [("workcenter", "machine_kind", "from_family", "to_family")]

    def __str__(self) -> str:
        return f"{self.from_family}->{self.to_family} {self.minutes}min"


class Material(models.Model):
    code = models.CharField(max_length=24, unique=True)
    name = models.CharField(max_length=64)
    stock_qty = models.FloatField(default=0)
    lead_time_hours = models.FloatField(default=24)
    unit_cost = models.FloatField(default=0)

    class Meta:
        ordering = ["code"]

    def __str__(self) -> str:
        return self.code


class Product(models.Model):
    code = models.CharField(max_length=24, unique=True)
    name = models.CharField(max_length=64)
    family = models.CharField(max_length=16, help_text="成组技术产品族，用于换型与分组排产")
    materials = models.JSONField(default=list, help_text='[{"code": "M-01", "qty_per": 1.2}]')

    class Meta:
        ordering = ["code"]

    def __str__(self) -> str:
        return f"{self.code} {self.name}"


class Routing(models.Model):
    """工艺路线。alternatives 描述可替代的设备组合，实现替代设备/替代工艺。"""

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="routings")
    seq = models.PositiveSmallIntegerField()
    name = models.CharField(max_length=48)
    process_type = models.CharField(max_length=16, help_text="与人员技能键一致")
    alternatives = models.JSONField(
        default=list,
        help_text='[{"kind":"CNC","precision":2,"factor":1.0},{"kind":"TURN","precision":2,"factor":1.4}]',
    )
    min_precision = models.PositiveSmallIntegerField(default=2)
    std_minutes = models.FloatField(help_text="单件标准工时（分钟）")
    setup_minutes = models.PositiveIntegerField(default=0, help_text="固定装夹时间")
    required_level = models.PositiveSmallIntegerField(default=2)
    outsourceable = models.BooleanField(default=True)

    class Meta:
        ordering = ["product__code", "seq"]
        unique_together = [("product", "seq")]

    def machines_for(self):
        return self.alternatives or [{"kind": "", "precision": self.min_precision, "factor": 1.0}]

    def __str__(self) -> str:
        return f"{self.product.code}-{self.seq} {self.name}"


class AuditLog(models.Model):
    actor = models.CharField(max_length=64)
    role = models.CharField(max_length=32, blank=True)
    action = models.CharField(max_length=64)
    target = models.CharField(max_length=64, blank=True)
    detail = models.JSONField(default=dict)
    ip = models.CharField(max_length=45, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-id"]

    @classmethod
    def record(cls, actor, action, target="", detail=None, ip=""):
        role = getattr(getattr(actor, "profile", None), "role", "") if actor else ""
        name = getattr(actor, "username", "system") if actor else "system"
        return cls.objects.create(actor=name, role=role, action=action, target=str(target), detail=detail or {}, ip=ip)


class UserProfile(models.Model):
    """Django 内置用户 + 车间角色，避免另起一套账号体系。"""

    ROLES = (
        ("admin", "管理员"),
        ("planner", "计划主管"),
        ("operator", "操作工"),
        ("viewer", "只读"),
    )
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile")
    role = models.CharField(max_length=16, choices=ROLES, default="viewer")
    site = models.ForeignKey(Site, null=True, blank=True, on_delete=models.SET_NULL)

    def __str__(self) -> str:
        return f"{self.user.username}:{self.role}"
