<div align="center">

# 精密加工 APS

**多品种、小批量车间的 AI 排产 + 可拖动甘特图 + 现场执行闭环**

[![Django](https://img.shields.io/badge/Django-5.2-0C4B33?logo=django&logoColor=white)](https://www.djangoproject.com/)
[![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![OR-Tools](https://img.shields.io/badge/OR--Tools-CP--SAT-EF3E42)](https://developers.google.com/optimization)
[![Tests](https://img.shields.io/badge/tests-33%20passed-2ea043)](tests/test_roadmap.py)
[![License](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

自动给出可执行的初版计划，计划员在甘特图上拖到能落地为止。

[产品介绍](PRODUCT.md) · [roadmap 实现说明](docs/roadmap-implementation.md) · [roadmap 收口清单](docs/roadmap-status.md) · [二次开发与运维](docs/二次开发与运维.md)

</div>

---

## 两张图看懂排产结果

下面是 `seed_demo --solve` 的真实排产（版本 #4）：12 张订单全部按期，25 道工序，5 次换型共 530 分钟，瓶颈 CNC-M03 负荷 38%，完工跨度 10.8 有效工时。数据取自数据库，按两个班次分开画（11-29 为周日休息）。

**11-28 班次（17:33–19:52）**

```mermaid
gantt
    title 11-28 班次（17:33–19:52）
    dateFormat YYYY-MM-DD HH:mm
    axisFormat %H:%M
    todayMarker off
    section CNC-M03
    SO-02 TI 粗铣 :2026-11-28 17:33, 81m
    section CNC-M01
    SO-09 CU 粗铣 :2026-11-28 17:33, 31m
    SO-01 ALU 精铣 :2026-11-28 19:04, 48m
    section CNC-M02
    SO-10 ALU 粗铣 :2026-11-28 17:33, 30m
    SO-06 ALU 粗铣 :2026-11-28 18:24, 42m
    section CNC-C01 成都
    SO-04 CU 粗铣 :2026-11-28 17:33, 50m
    section TURN-T01
    SO-08 SS 车削 :2026-11-28 17:33, 29m
    SO-12 SS 车削 :2026-11-28 18:02, 36m
    SO-03 SS 车削 :2026-11-28 18:38, 54m
    section GRD-M01
    SO-08 SS 磨削 :2026-11-28 18:03, 21m
    section GRD-C01 成都
    SO-09 CU 磨削 :2026-11-28 18:23, 17m
    SO-04 CU 磨削 :2026-11-28 18:40, 25m
    section EDM-E01
    SO-02 TI 线切割 :2026-11-28 18:54, 26m
```

**11-30 班次（08:00–16:19）**

```mermaid
gantt
    title 11-30 班次（08:00–16:19）
    dateFormat YYYY-MM-DD HH:mm
    axisFormat %H:%M
    todayMarker off
    section CNC-M03
    SO-10 ALU 精铣 :2026-11-30 10:14, 24m
    SO-06 ALU 精铣 :2026-11-30 10:38, 34m
    SO-01 ALU 精铣 :2026-11-30 11:12, 43m
    SO-07 TI 精铣 :2026-11-30 14:55, 62m
    section CNC-M01
    SO-11 ALU 精铣 :2026-11-30 08:00, 81m
    section CNC-M02
    SO-05 ALU 精铣 :2026-11-30 08:00, 56m
    section GRD-M01
    SO-10 ALU 磨削 :2026-11-30 10:38, 13m
    SO-06 ALU 磨削 :2026-11-30 11:12, 17m
    SO-01 ALU 磨削 :2026-11-30 11:55, 20m
    section GRD-C01 成都
    SO-12 SS 磨削 :2026-11-30 08:00, 26m
    SO-03 SS 磨削 :2026-11-30 08:26, 38m
    section EDM-E01
    SO-07 TI 线切割 :2026-11-30 15:57, 22m
```

> 换型间隔（CNC-M03 的 200 分钟、180 分钟）在求解后按产品族矩阵补入，不计入工序工时，但占用设备日历；横轴为班次内时间。

## 这个系统解决什么问题

精密加工车间的计划难点不在“算得快”，而在“算出来的计划能不能执行”：

- **换型损失大**：同一台加工中心从铝合金腔体切到不锈钢轴，夹具、对刀、试切合计几十分钟到几小时，顺序不同代价完全不同；
- **约束碎**：设备精度、人员技能、替代工艺、物料齐套、外协转运，任何一条没算到，计划员第二天就要重排；
- **计划员的经验无法表达**：自动排产给的是“数学最优”，现场要的是“这台机今天下午必须留给急件”；
- **执行数据回不来**：没有报工与设备状态，OEE 只能拍脑袋，下一轮排产仍在用过时假设。

本系统把这几件事拆开又接起来：**约束进模型，判断留给甘特图，执行数据自动回流**。

## 七项能力

| 能力 | 做法 | 代码位置 |
|---|---|---|
| **换型序列与成组** | `SetupRule` 维护产品族 A→B 的换型分钟；CP-SAT 后按设备真实序列补间隔并迭代修复（不跨夜、守先后）；`changeover` 策略优先零换型设备 | `planning/engine.py` |
| **拆批 / 替代工艺 / 物料齐套** | 订单按批量拆子单；`Routing.alternatives` 展开为“设备×人员×工时”组合；缺料按提前期推迟首道工序 | `planning/services.py` |
| **扫码报工与设备数采** | `ASG\|id`、`ORD\|单号\|工序` 扫码；MQTT 订阅、OPC UA 轮询；`down/running` 自动开闭停机 | `execution/services.py`、`integration/mqtt.py` |
| **OEE 用实际节拍** | 可用率取遥测运行分钟（无数据时用停机反推），性能率用标准工时×良品/实际运行，接口返回 `basis` 说明口径 | `execution/services.py` |
| **多车间 / 外协协同** | `Site` 区分厂区与外协厂并带转运小时；外协设备以高成本进入同一模型，“排不下才外协”；支持按厂区限定排产 | `planning/engine.py` |
| **ERP 工单与多厂产能** | 工单（Work Order/生产订单）独立同步并幂等入 APS；`/api/capacity/site` 按厂区汇总设备、订单、已排小时与利用率，外协厂不计本地产能 | `integration/workorders.py`、`api/capacity_site.py` |
| **甘特图手工调整** | 横向改开工时间（15 分钟吸附）、纵向改机；松手即写库，服务端逐条校验并回中文原因，拒绝则回弹 | `web/static/gantt.js`、`planning/services.py` |

外加三个 ERP 适配器：**ERPNext、用友、金蝶**，销售订单与生产工单各自归一化 + 幂等 upsert，缺工艺的产品自动建占位并回告。

## roadmap 五项：全部完成（2026-11-28 复核）

| # | roadmap 条目 | 状态 | 对应实现 | 验证用例 |
|---|---|---|---|---|
| 1 | 换型时间序列（sequence-dependent setup）与成组技术 | ✅ 完成 | `SetupRule` 矩阵 + 求解后序列修复 + `changeover` 策略 | `test_setup_matrix_loaded_and_fallback`、`test_sequence_setup_respected_after_solve` |
| 2 | 订单拆批、替代设备/替代工艺与物料齐套 | ✅ 完成 | `split_order`、`Routing.alternatives` 组合展开、缺料推迟首工序 | `test_alternatives_include_multiple_kinds`、`test_material_shortage_delays_release` |
| 3 | 扫码报工与设备数采（OPC UA / MQTT），OEE 用实际节拍 | ✅ 完成 | `parse_barcode`、MQTT `down/running`、`oee()` 返回 `basis` | `test_scan_assignment_and_order_barcode`、`test_mqtt_down_marks_downtime`、`test_oee_uses_actual_cycle` |
| 4 | 多车间/外协联合排产与多工厂产能协同 | ✅ 完成 | `Site(is_subcontract, transfer_hours)`、`scope_site`、`GET /api/capacity/site` | `test_outsource_combo_available_and_multi_site_scope`、`SiteCapacityTests` |
| 5 | 与 ERPNext / 用友 / 金蝶订单与工单接口 | ✅ 完成 | 销售订单 `erp_sync` + 生产工单 `erp_workorders` | `WorkOrderSyncTests`（ERPNext、用友、幂等、占位产品） |

逐条证据、边界与复现命令见 [docs/roadmap-status.md](docs/roadmap-status.md)；全量 `manage.py test tests` 共 33 项通过。

## 系统架构

```mermaid
flowchart TB
    L1["① 车间现场<br/>扫码枪 / 工位机 · 设备网关 · ERP/财务 · 浏览器"]
    L2["② 接入层 api<br/>扫码 · 遥测（X-Device-Token）· 角色 viewer&lt;operator&lt;planner&lt;admin"]
    L3["③ 应用层 · Django 5.2<br/>web 甘特图 · planning · execution · integration · core"]
    L4["④ 领域规则<br/>build_problem → CP-SAT → 换型序列修复 · 版本状态机 · 拖动校验"]
    L5["⑤ 数据与外部系统<br/>SQLite/PostgreSQL · MQTT Broker · OPC UA · ERP 接口"]
    L6["⑥ 车间可用输出<br/>可拖动甘特图 · 派工单 · OEE 与 7 天产能 · 审计流水"]
    L1 --> L2 --> L3 --> L4
    L3 -.->|读写 / 订阅 / 轮询| L5
    L3 --> L6
```

Django 单体应用，按领域拆 app；没有前端构建链，模板 + 原生 JS 即可部署到车间内网。

## 从订单到车间的闭环

```mermaid
flowchart LR
    S1["订单接入<br/>ERP 同步 / 手工建单"] --> S2["齐套与拆批<br/>库存 · 提前期 · 批次"]
    S2 --> S3["组合展开<br/>设备×人员×替代工艺"]
    S3 --> S4["CP-SAT 求解<br/>交期加权 · 换型 · 外协"]
    S4 --> S5["序列修复<br/>补换型 · 不跨夜 · 守先后"]
    S5 --> S6["甘特拖动<br/>计划员定稿 · 服务端校验"]
    S6 --> S7["发布派工<br/>状态机 · 扫码执行"]
    S7 --> S8["报工数采<br/>实际节拍 · 停机 · 良品"]
    S8 -.->|实际开工完工 / 缺料变化 / 停机 回到下一轮重排| S1
```

自动排产只给初版：计划员拖到能落地，现场报工与设备数据回流，下一轮重排从实际状态出发，冻结窗口内的工序不被打乱。

## 快速开始

### 本地（SQLite，3 分钟）

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py seed_demo --reset --solve     # 2 个厂区 + 1 个外协厂、5 个产品、12 张订单
python manage.py runserver 0.0.0.0:8000
```

打开 <http://127.0.0.1:8000>（甘特图首页），派工单页在 `/dispatch/`。

| 账号 | 口令 | 角色 |
|---|---|---|
| `planner` | `Planner@12345` | 计划主管：排产、拖动、审批、发布 |
| `operator` | `Operator@12345` | 操作工：报工、扫码 |
| `admin` | `Admin@12345` | 管理员：主数据与账号 |
| `viewer` | `Viewer@12345` | 只读 |

### 生产（PostgreSQL + Gunicorn）

```bash
cp .env.example .env          # 必填 DJANGO_SECRET_KEY / POSTGRES_PASSWORD
docker compose up -d --build
docker compose exec web python manage.py seed_demo --solve
curl -s localhost:8000/healthz
```

## 甘特图怎么用

1. **横向拖动**改开工时间，15 分钟吸附；**纵向拖到另一条泳道**即改机；
2. 松手立即 `POST /api/assignments/{id}/move`，后端逐项校验：设备类型与精度、人员技能、同设备/同人重叠、工艺先后、换型间隔、冻结窗口；
3. 不满足则整条拒绝，返回具体原因（如“与 精磨 重叠”“早于上道工序 粗铣 完工”“换型不足 45 分钟”），前端 toast 提示并回弹；
4. 单击工序条打开详情，可开工、完工报数、复制扫码串；
5. `提交审批 → 批准 → 发布到车间` 走版本状态机；历史版本可回滚（克隆新版本，不篡改历史）。

## 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/state` | 当前版本、KPI、设备与人员（甘特首屏） |
| POST | `/api/solve` | 排产：`strategy=auto/balanced/due_date/changeover`、`scope_site`、`freeze` |
| GET | `/api/versions`、`/api/diff` | 版本列表、版本差异 |
| POST | `/api/plan/{id}/submit·approve·reject·publish·rollback` | 计划状态机 |
| POST | `/api/assignments/{id}/move` | 手工调整（改时间/改机），返回校验原因 |
| POST | `/api/assignments/{id}/report` | 报工：开工/完工/报数 |
| POST | `/api/scan` | 扫码报工（`ASG\|id` 或 `ORD\|code\|seq`） |
| POST | `/api/telemetry` | 设备网关上报（`X-Device-Token` 或登录态） |
| GET | `/api/dispatch`、`/api/oee`、`/api/capacity`、`/api/capacity/site` | 派工单、OEE、7 天设备负荷、按厂区产能汇总 |
| POST | `/api/orders`、`PATCH /api/orders/{code}`、`POST /api/orders/{code}/split` | 建单 / 改单 / 拆批 |
| GET | `/api/audits` | 审计流水 |
| GET | `/healthz` | 存活与数据库连通性 |

权限按角色分级：`viewer < operator < planner < admin`，统一在 `api/views.py` 的 `ApiView` 上判定。

## 数采与 ERP

```bash
# MQTT：网关把设备状态发到 aps/machine/<设备编码>
python manage.py mqtt_ingest --host 192.168.1.10 --topic 'aps/machine/#'

# ERP：只拉订单，幂等
python manage.py erp_sync --adapter erpnext --base-url https://erp.example.com --token 'api_key:api_secret'
python manage.py erp_sync --adapter yonyou  --base-url https://u8.example.com --token xxx
python manage.py erp_sync --adapter kingdee --base-url https://k3.example.com --acct-id xxx --username u --password p

# ERP 生产工单：与销售订单分开拉取，幂等入 APS
python manage.py erp_workorders --adapter erpnext --base-url https://erp.example.com --token 'api_key:api_secret' --site SZ
```

MQTT 报文示例：

```json
{"workcenter": "CNC-M03", "state": "running", "cycle_seconds": 78, "count": 1}
```

`down` 自动开停机事件，恢复 `running` 自动闭合并计入可用率；OPC UA 用 `poll_opcua(endpoint, {"CNC-M03": "ns=2;s=Machine.State"})`，需额外安装 `asyncua`。

## 验证

```bash
ruff check .                       # All checks passed
python manage.py test tests -v 2   # 33 项，约 46 s
python manage.py seed_demo --reset --solve
```

已按“发布出去的代码”做过验收（不是只看开发目录）：

- 空白克隆 → `migrate` → `seed_demo --solve`：12/12 按期，25 道工序，CP-SAT 求解；
- `tests` 33 项全过，覆盖换型序列、替代工艺、齐套、拆批、多厂外协、拖动校验、扫码、数采 OEE、ERP 工单、按厂区产能、权限；
- 页面实测：甘特 25 个可拖动条；合法拖动返回“已移动：11-30 08:00 · WX-OUT-CNC”，非法拖动返回中文拒绝原因。

## 目录

```
aps/          settings、urls、wsgi
core/         厂区、设备、人员技能、产品工艺、换型矩阵、物料、审计、角色
planning/     models、engine（日历/CP-SAT/启发式/换型修复/指标）、services、seed_demo
execution/    报工、遥测、停机、派工、OEE
integration/  erp.py（销售订单）、workorders.py（生产工单）、mqtt.py（订阅 + OPC UA）、三个 management command
api/          全部 JSON 接口
web/          模板与静态资源（gantt.js 拖拽）
tests/        33 项 Django TestCase
docs/         roadmap 实现说明、roadmap 收口清单、二次开发与运维
```

## 二次开发

- **改字段/接 ERP**：继承 `integration.erp.BaseAdapter`，实现 `fetch_orders()` 与 `normalize()`，在 `make_adapter` 注册；工单侧在 `integration/workorders.py` 的 `WORK_ORDER_FIELDS` 改字段映射；
- **换算法**：实现 `solve_xxx(problem) -> {"assignments": {key: {wc, worker, start, end}}}`（分钟坐标），替换 `services.run_schedule` 中的调用，换型修复与指标可复用；
- **换前端**：`/api/state` 给全量渲染数据，`/api/assignments/{id}/move` 是唯一写入口，可换 Vue/React 而不动后端；
- **加约束**：物料、替代工艺、外协成本都在 `build_problem` 的 combo 结构里追加。

## 边界（不承诺的部分）

1. CP-SAT 在“有效工时”坐标建模，跨夜工序由后处理平移到下一班，保证可执行但不保证全局最优；
2. 换型按产品族矩阵近似，未做夹具级建模；
3. 物料只按库存 + 提前期齐套，不含在途与替代料；
4. 外协按无限产能，只计成本与转运提前期；
5. ERP 适配器按常见 REST / K3Cloud 约定实现，落地需按客户字段调整 mapping，且本期只读不回写；
6. 甘特拖动是“计划员定稿”的工具，不替代工艺纪律与现场异常处置。

## License

MIT © lizhengyang-byte

---

<div align="center"><sub>如果这个项目对你有帮助，点个 Star 是最实在的支持。</sub></div>
