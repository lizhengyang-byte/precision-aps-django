# 五项 roadmap 的实现说明

只讲“怎么做的、为什么这么做、边界在哪”，方便接手的人判断能不能改。

## 1. 换型序列与成组技术

问题：同一台加工中心，从铝合金腔体切到不锈钢轴，需要换夹具、对刀、试切；换型时间取决于是“从哪个族来”，不是固定值。

做法：
- 主数据维护 `SetupRule(machine_kind | workcenter, from_family, to_family, minutes)`，未维护时给 45 分钟保守值；
- CP-SAT 先用固定 `setup_minutes` 建 interval，保证硬约束（设备/人员不重叠、工艺先后、交期）；
- 求解后做序列修复：按设备把工序按开工排序，前序结束 + 换型分钟才是后序最早开工，不足则整体右移；
- 右移会破坏工艺先后，再做订单内前序约束的右移；两轮迭代直到无冲突（最多 8 轮）；
- 工序不跨夜：修复前先把跨班次的工序平移到下一班起点（班次 08:00–20:00，周日休息）。

成组技术：`changeover` 策略直接走启发式，选择设备时优先“上一件同族”的设备，零换型优先于更早完工；适合多品种小批量、换型损失大的车间。

边界：换型粒度是产品族，不是夹具编号；若要做夹具级，需要扩展 `SetupRule` 维度并在 combo 里带上夹具集合。

## 2. 拆批、替代设备/工艺、物料齐套

- 拆批：`split_order(order, batch_size)` 生成 `-B1/-B2…` 子订单，继承交期与优先级，父单置 `split`；拆后物料按批次顺序消耗，避免“第一批把库存吃光、第二批才发现缺料”。
- 替代工艺：`Routing.alternatives` 是列表，例如铝合金粗铣可上 CNC（factor 1.0）或车削中心（factor 1.5）。建问题时为每个替代项展开成 `Combo(wc, worker, minutes)`，CP-SAT 用布尔变量选一个组合，工时随所选设备效率变化。
- 物料齐套：`allocate_materials()` 按交期顺序遍历订单、扣减库存；缺口订单的 `material_ready_at = now + 物料最长提前期`。建问题时首道工序的 `release_wm` 取齐套时间，缺料订单不会“排上去但开不了工”。

## 3. 扫码报工、设备数采与 OEE

- 扫码：`parse_barcode` 支持 `ASG|123`（工序 ID）与 `ORD|SO-20261128-01|2`（订单+工序号）；`/api/scan` 校验设备是否扫错、操作工技能，然后写 `WorkReport` 并更新工序状态与良品/报废。
- 数采：`integration/mqtt.py` 把 MQTT JSON 归一化后写 `Telemetry`；`down` 自动建停机事件，`running` 自动闭合。OPC UA 通过 `poll_opcua(endpoint, {"CNC-M03": "ns=2;s=Machine.State"})` 读取节点，需要额外安装 `asyncua`。
- OEE：可用率 = 实际运行分钟 / 计划占用分钟（有数采用遥测区间，无数采用停机事件反推）；性能率 = 标准工时×良品 / 实际运行分钟；良品率 = 良品/(良品+报废)。接口 `basis` 字段说明当前用的是哪套口径。

## 4. 多车间、外协与多工厂协同

- `Site` 区分生产厂区与外协厂（`is_subcontract`），带 `transfer_hours` 转运提前期；
- 外协设备 `WorkCenter(is_outsource=True)` 以更高 `cost_per_hour` 进入同一个 combo 列表，目标函数含外协成本，因此“本地排不下才外协”；
- 外协工序没有本厂工人（`worker=None`），甘特图上单独一条紫色泳道；
- `scope_site` 可只排某个厂区；不传则全局排，跨厂区工序自动带转运时间。

边界：外协按无限产能处理，只计成本与提前期；真实场景要再加外协厂日历与最小起订量。

## 5. ERPNext / 用友 / 金蝶

| 适配器 | 拉取方式 | 关键字段 |
|---|---|---|
| ERPNext | `/api/resource/Sales Order` + Token | name / item_code / qty / delivery_date |
| 用友 | 约定 REST `/api/orders` | cOrderCode / cInvCode / iQuantity / dDueDate |
| 金蝶 | K3Cloud `ExecuteBillQuery`（SAL_SaleOrder） | FBillNo / FMaterialId.FNumber / FQty / FDeliveryDate |

`sync_orders()` 以订单号 upsert：新单建、已排产的单只更新交期与数量、缺工艺的产品自动建占位产品并提示补工艺。重复执行不会产生重复订单，便于 cron 每 10 分钟跑一次。
