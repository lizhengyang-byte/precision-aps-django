# roadmap 收口清单（2026-11-28 复核）

这份文件逐条对应项目看板上标为 Incomplete 的五项，说明“代码在哪、怎么跑、怎么验、边界是什么”，
便于评审时按行核对，而不是只看 README 的一句话结论。

| # | roadmap 条目 | 状态 | 代码位置 | 验证方式 |
|---|---|---|---|---|
| 1 | 换型时间序列（sequence-dependent setup）与成组技术 | ✅ 已实现 | `planning/models.py`（`SetupRule`）、`planning/engine.py`（`setup_minutes` + 求解后序列修复）、策略 `changeover` | `tests/test_roadmap.py::EngineRoadmapTests::test_setup_matrix_loaded_and_fallback`、`test_sequence_setup_respected_after_solve` |
| 2 | 订单拆批、替代设备/替代工艺与物料齐套约束 | ✅ 已实现 | `planning/services.py::split_order`、`planning/engine.py`（`Routing.alternatives` 展开设备×人员×工时）、`allocate_materials` 按齐套时间推迟首工序 | `test_alternatives_include_multiple_kinds`、`test_material_shortage_delays_release`、拆批接口 `POST /api/orders/<code>/split` |
| 3 | 扫码报工与设备数采（OPC UA / MQTT），OEE 改用实际节拍 | ✅ 已实现 | `execution/services.py::parse_barcode / oee`、`integration/mqtt.py`、`integration/opcua.py` | `test_scan_assignment_and_order_barcode`、`test_mqtt_down_marks_downtime`、`test_oee_uses_actual_cycle` |
| 4 | 多车间/外协联合排产与多工厂产能协同 | ✅ 已实现（本轮补齐产能视图） | `core/models.py::Site(is_subcontract, transfer_hours)`、`planning/engine.py::scope_site`、**新增** `api/capacity_site.py`（`GET /api/capacity/site`） | `test_outsource_combo_available_and_multi_site_scope`、`tests/test_workorders_site.py::SiteCapacityTests` |
| 5 | 与 ERPNext / 用友 / 金蝶订单与工单接口 | ✅ 已实现（本轮补齐工单） | `integration/erp.py`（销售订单）、**新增** `integration/workorders.py`（生产工单）、命令 `erp_sync` / `erp_workorders` | `tests/test_workorders_site.py::WorkOrderSyncTests`（ERPNext/用友、幂等、占位产品） |

## 本轮新增

1. `integration/workorders.py`：ERPNext `Work Order`、用友 `/api/work-orders`、金蝶 `PRD_MO` 三类工单拉取，
   统一归一化为 `code / product_code / qty / due_date / sales_order / priority`，幂等 upsert 进 `Order`；
   与销售订单同号但来源不同则跳过，避免覆盖。
2. `python manage.py erp_workorders --adapter erpnext --base-url ... --token ... --site SZ`，缺工艺产品默认建占位并回告。
3. `GET /api/capacity/site`：按厂区返回设备清单、工序数、订单数、已排小时、日历产能与利用率；
   外协厂不计本地产能（`utilization=null`），并给出口径说明 `basis`。

## 复现命令

```bash
.venv/bin/python manage.py test tests              # 33 项
.venv/bin/python manage.py test tests.test_workorders_site -v 2
.venv/bin/python manage.py erp_workorders --adapter erpnext --base-url http://erp.local --token xxx --site SZ
```

## 仍然存在的边界（不遮掩）

- ERP 工单接口按各厂字段映射实现，真实环境需按 `WORK_ORDER_FIELDS` 调整字段名；未做写回 ERP（本期只读）。
- 厂区产能利用率是“已排分钟 / 设备×计划窗口日历分钟”的近似口径，未扣除班次休息与计划停机，精细口径待接入工作日历。
- OPC UA 采集为轮询模拟器 + 标准客户端骨架，产线联调需按现场节点 ID 配置。
