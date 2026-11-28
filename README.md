# 精密加工 APS · Django 版（可拖动甘特排产 + 五项 roadmap 落地）

多品种、小批量精密加工车间的有限产能排产 + 甘特手工调整 + 现场执行闭环。基于 Django 5.2 重写，保留 OR-Tools CP-SAT 求解内核，补齐上一版 FastAPI 原型未完成的产品化能力：换型序列、替代工艺、物料齐套、订单拆批、多厂/外协协同、扫码报工、设备数采 OEE、ERP 对接，并且计划员可直接在甘特图上拖动工序，服务端逐条校验后落库。

> 姊妹仓库：[precision-ai-aps](https://github.com/lizhengyang-byte/precision-ai-aps)（FastAPI 原型，v1.1 生产化基线）。本仓库面向二次开发与车间落地。

## 1. roadmap 五项怎么落地

| 能力 | 实现方式 | 关键代码 |
|---|---|---|
| 换型时间序列（sequence-dependent setup）与成组技术 | `SetupRule` 维护产品族 A→B 换型分钟；CP-SAT 后按设备真实序列补换型间隔并迭代修复；`changeover` 策略按产品族分组、优先零换型设备 | `planning/engine.py` |
| 订单拆批、替代设备/替代工艺、物料齐套 | 订单按批量拆子单并重新齐套；`Routing.alternatives` 支持同类设备或替代工艺不同节拍；缺料按提前期推迟首道工序 | `planning/services.py`、`core/models.py` |
| 扫码报工与设备数采（OPC UA / MQTT），OEE 用实际节拍 | 扫码 `ASG|id` / `ORD|code|seq` 解析并报工；MQTT 订阅入库、OPC UA 轮询可选；OEE 用实际运行分钟 + 标准工时 + 良品率 | `execution/services.py`、`integration/mqtt.py` |
| 多车间/外协联合排产与多工厂协同 | `Site` 区分生产厂区/外协厂；外协设备作为高成本候选进入同一模型，跟厂区带转运提前期；可全局或按厂区限定排产 | `planning/engine.py: build_problem` |
| 与 ERPNext / 用友 / 金蝶订单接口 | 三个适配器统一归一化订单，`erp_sync` 幂等 upsert；字段映射集中在一处，二次开发只改 mapping | `integration/erp.py` |

外加一条原来没有的交互：**甘特图手工调整**。拖动条可改开工时间、跨设备拖动可改机；服务端校验设备类型/精度、人员技能、同设备与同人冲突、工艺先后、换型间隔、冻结窗口，拒绝时返回中文原因，前端 toast 提示并回滚位置。

## 2. 系统结构

```
Django 5.2
├── core        厂区、设备、人员技能、产品工艺、换型矩阵、物料、审计、角色
├── planning    订单、排产版本、工序分配；engine（日历/CP-SAT/启发式/换型修复/指标）、services（拆批/齐套/求解/手工调整/状态机）
├── execution   报工流水、设备遥测、停机事件；派工单与 OEE
├── integration ERP 适配器（ERPNext/用友/金蝶）、MQTT/OPC UA 数采
├── api         JSON 接口（排产、版本治理、移动校验、扫码报工、数采、OEE、产能、审计）
└── web         甘特图页面（SVG + 拖拽）、派工单页面、登录页
```

排产链路：`Order + Routing + WorkCenter + Worker + SetupRule + Material` → `Problem`（任务×可选设备人员组合）→ CP-SAT（替代工艺、多厂、外协、交期加权）→ 换型序列修复（不跨夜、补换型、守先后）→ `ScheduleVersion + Assignment` → 甘特图 / 派工单 / OEE。

## 3. 快速开始

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py seed_demo --reset --solve     # 2 个厂区 + 1 个外协、5 个产品、12 张订单
python manage.py runserver 0.0.0.0:8000
```

打开 <http://127.0.0.1:8000>，用演示账号登录：

| 账号 | 口令 | 角色 |
|---|---|---|
| planner | Planner@12345 | 计划主管：排产、拖动、审批、发布 |
| operator | Operator@12345 | 操作工：报工、扫码 |
| admin | Admin@12345 | 管理员：主数据与账号 |
| viewer | Viewer@12345 | 只读 |

生产部署用 Compose（PostgreSQL + Gunicorn）：

```bash
cp .env.example .env    # 必填 DJANGO_SECRET_KEY / POSTGRES_PASSWORD
docker compose up -d --build
docker compose exec web python manage.py seed_demo --solve
curl -s localhost:8000/healthz
```

## 4. 甘特图怎么用

- 横向拖动 = 改开工时间（15 分钟吸附）；纵向拖到另一条设备泳道 = 改机；
- 松手即调 `POST /api/assignments/{id}/move`，后端逐条校验并写审计；被拒时提示“与某工序重叠 / 早于上道工序 / 换型不足 / 该工序已冻结”等具体原因；
- 单击条打开右侧工序详情，可开工、完工报数、复制扫码内容；
- `提交审批 → 发布到车间` 走计划状态机；历史版本可回滚（克隆新版本，不篡改历史）。

## 5. 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/state` | 当前版本、KPI、设备与人员（甘特图首屏） |
| POST | `/api/solve` | 排产：`strategy=auto/balanced/due_date/changeover`、`scope_site`、`freeze` |
| GET | `/api/versions` `/api/diff` | 版本列表、版本差异 |
| POST | `/api/plan/{id}/submit·approve·reject·publish·rollback` | 计划状态机 |
| POST | `/api/assignments/{id}/move` | 手工调整（改时间/改设备），返回校验原因 |
| POST | `/api/assignments/{id}/report` | 报工：开工/完工/报数 |
| POST | `/api/scan` | 扫码报工（`ASG|id` 或 `ORD|code|seq`） |
| POST | `/api/telemetry` | 设备网关上报（`X-Device-Token` 或登录态） |
| GET | `/api/dispatch` `/api/oee` `/api/capacity` | 派工单、OEE、7 天产能负荷 |
| POST | `/api/orders` `PATCH /api/orders/{code}` `POST /api/orders/{code}/split` | 建单/改单/拆批 |
| GET | `/api/audits` | 审计流水 |
| GET | `/healthz` | 存活与数据库连通性 |

## 6. 数采与 ERP

```bash
# MQTT：网关把设备状态发到 aps/machine/<code>
python manage.py mqtt_ingest --host 192.168.1.10 --topic 'aps/machine/#'

# ERP：只拉订单，幂等
python manage.py erp_sync --adapter erpnext --base-url https://erp.example.com --token 'api_key:api_secret'
python manage.py erp_sync --adapter yonyou  --base-url https://u8.example.com --token xxx
python manage.py erp_sync --adapter kingdee --base-url https://k3.example.com --acct-id xxx --username u --password p
```

MQTT 报文：`{"workcenter":"CNC-M03","state":"running","cycle_seconds":78,"count":1}`；`down` 自动开停机事件，恢复 `running` 自动闭合并计入可用率。

## 7. 验证

```bash
ruff check .                      # All checks passed
python manage.py test tests -v 2  # 28 项：换型序列/替代工艺/物料/拆批/多厂外协/拖动校验/扫码/数采 OEE/ERP/权限
python manage.py seed_demo --reset --solve
```

演示数据结果：12 张订单全部按期；25 道工序；换型 5 次（530 分钟）；无跨夜工序；甘特图 25 个可拖动条。

## 8. 二次开发

- 换字段：ERP 适配器的 `normalize()` 与字段映射；新增 ERP 只需实现 `fetch_orders()`。
- 换算法：`planning/engine.py` 的 `build_problem / solve_cpsat / solve_heuristic`，接口保持 `{key: {wc, worker, start, end}}` 分钟坐标即可。
- 换交互：`web/static/gantt.js` 只依赖 `/api/state` 与 `/api/assignments/{id}/move`，可换成 Vue/React 而不动后端。
- 加约束：物料齐套、替代工艺、外协成本都在 `build_problem` 内，按现有 combo 结构追加。
- 权限：Django 内置用户 + `UserProfile.role`，`api/views.py: ROLE_ORDER` 控制接口级别。

更多设计细节见 [`docs/roadmap-implementation.md`](docs/roadmap-implementation.md)，运维与二次开发见 [`docs/二次开发与运维.md`](docs/二次开发与运维.md)。

## 9. 边界

1. CP-SAT 在“有效工时”坐标建模，跨夜工序由后处理平移到下一班，不保证全局最优，但保证可执行；
2. 换型以产品族矩阵近似，未做夹具级建模；
3. 物料只按库存/提前期做齐套，不含在途与替代料；
4. 外协按无限产能处理，只计成本与转运提前期；
5. ERP 适配器按常见 REST 约定实现，真实项目需按客户字段调整 mapping。

MIT License。
