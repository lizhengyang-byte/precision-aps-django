/* 甘特排产前端：渲染、拖拽改期/改机、报工与各标签页。 */
(() => {
  const CSRF = document.querySelector('meta[name="csrf-token"]').content;
  const LEFT = 118, RIGHT = 1180, TOP = 40, LANE = 38;
  const SNAP_MIN = 15;
  let data = null;
  let lanes = [];
  let tmin = 0, tmax = 1, pxPerMs = 0;

  const $ = (s) => document.querySelector(s);
  const toast = (msg, error = false) => {
    const el = $("#toast");
    el.textContent = msg;
    el.classList.toggle("error", error);
    el.classList.remove("hidden");
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.add("hidden"), 3800);
  };

  async function api(path, method = "GET", payload) {
    const res = await fetch(path, {
      method,
      headers: { "Content-Type": "application/json", "X-CSRFToken": CSRF },
      body: payload ? JSON.stringify(payload) : undefined,
    });
    const json = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(json.detail || `HTTP ${res.status}`);
    return json;
  }

  const fmt = (iso) => iso.slice(5, 10) + " " + iso.slice(11, 16);
  const parse = (iso) => new Date(iso).getTime();
  const pad = (n) => String(n).padStart(2, "0");
  const isoLocal = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;

  function renderKpis(k = {}) {
    const cells = [
      ["订单", k.orders_total ?? "-", ""],
      ["按期率", `${Math.round((k.on_time_rate ?? 0) * 100)}%`, (k.on_time_rate ?? 1) >= 0.9 ? "ok" : "bad"],
      ["拖期", k.orders_late ?? "-", (k.orders_late ?? 0) > 0 ? "bad" : ""],
      ["换型", `${k.changeovers ?? 0} 次`, ""],
      ["完工跨度", `${k.makespan_hours ?? 0} 工时`, ""],
      ["瓶颈", k.bottleneck ? `${k.bottleneck.code} ${Math.round(k.bottleneck.utilization * 100)}%` : "-", ""],
    ];
    $("#kpis").innerHTML = cells.map(([l, v, cls]) =>
      `<div class="kpi ${cls}"><div class="v">${v}</div><div class="l">${l}</div></div>`).join("");
  }

  function renderAdvice(m = {}) {
    const adv = m.advice || {};
    const k = m.kpis || {};
    const tardy = (m.tardy_orders || []).slice(0, 6)
      .map(t => `${t.order} 拖 ${Math.round(t.late_minutes / 60)}h`).join("；");
    $("#advice").innerHTML = `
      <p><b>策略</b> ${adv.strategy || "-"} · ${adv.reason || ""}</p>
      <p><b>求解</b> ${k.plan_start || "-"} → ${k.plan_end || "-"}，换型 ${k.changeovers ?? 0} 次（${k.setup_minutes ?? 0} 分钟）</p>
      <p><b>外协</b> ${k.outsource_hours ?? 0} 工时 / ¥${k.outsource_cost ?? 0}</p>
      <p><b>拖期</b> ${tardy || "无"}</p>`;
  }

  function layout() {
    const svg = $("#gantt");
    data.assignments = data.assignments || [];
    lanes = (data.workcenters || []).filter(w => w.active !== false).map(w => w.code);
    if (!lanes.length) lanes = ["-"];
    if (!data.assignments.length) {
      svg.setAttribute("height", 180);
      svg.innerHTML = `<text x="20" y="70">还没有排产版本，点右上角「重新排产」。</text>`;
      return false;
    }
    tmin = Math.min(...data.assignments.map(a => parse(a.start)));
    tmax = Math.max(...data.assignments.map(a => parse(a.end)));
    if (tmax - tmin < 12 * 3600 * 1000) tmax = tmin + 12 * 3600 * 1000;
    pxPerMs = (RIGHT - LEFT) / (tmax - tmin);
    svg.setAttribute("height", TOP + lanes.length * LANE + 26);
    svg.innerHTML = "";
    return true;
  }

  function x(ms) { return LEFT + (ms - tmin) * pxPerMs; }
  function laneY(code) { const i = lanes.indexOf(code); return TOP + (i < 0 ? 0 : i) * LANE; }

  function renderGantt() {
    const svg = $("#gantt");
    if (!layout()) return;
    const ns = "http://www.w3.org/2000/svg";
    const add = (tag, attrs, parent = svg) => {
      const el = document.createElementNS(ns, tag);
      Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, v));
      parent.appendChild(el);
      return el;
    };
    const d0 = new Date(tmin); d0.setHours(0, 0, 0, 0);
    for (let t = d0.getTime(); t <= tmax; t += 86400000) {
      const gx = x(t);
      add("line", { x1: gx, y1: TOP - 14, x2: gx, y2: TOP + lanes.length * LANE, class: "grid-line" });
      add("text", { x: gx + 3, y: TOP - 18 }).textContent = new Date(t).toISOString().slice(5, 10);
    }
    lanes.forEach((code, i) => {
      const y = TOP + i * LANE;
      add("line", { x1: LEFT - 8, y1: y + LANE, x2: RIGHT, y2: y + LANE, class: "lane" });
      const w = (data.workcenters || []).find(item => item.code === code) || {};
      add("text", { x: 8, y: y + 22 }).textContent = `${code}${w.outsource ? " ↗" : ""}`;
    });

    data.assignments.forEach((a) => {
      const g = add("g", { class: "bar", "data-id": a.id });
      const y = laneY(a.workcenter) + 8;
      const x0 = x(parse(a.start));
      const w = Math.max(3, x(parse(a.end)) - x0);
      const colorClass = a.outsource ? "outsource"
        : (a.priority === 3 ? "urgent" : a.priority === 2 ? "normal" : "low");
      const rect = add("rect", {
        x: x0, y, width: w, height: LANE - 16, rx: 3,
        class: `bar ${colorClass}${a.frozen ? " frozen" : ""}`,
      }, g);
      rect.dataset.id = a.id;
      if (a.setup) add("rect", { x: x0, y, width: Math.min(w, 4), height: LANE - 16, fill: "#6b5320" }, g);
      if (w > 54) {
        const label = add("text", { x: x0 + 5, y: y + 13, class: "bar-label" }, g);
        label.textContent = a.order.slice(-6);
      }
      g.addEventListener("pointerdown", (ev) => startDrag(ev, a, g, x0, w));
      g.addEventListener("click", () => showDetail(a));
    });
  }

  function showDetail(a) {
    const box = $("#detail");
    box.innerHTML = `
      <h3>工序详情</h3>
      <div class="row"><span>订单</span><b>${a.order} · ${a.product}</b></div>
      <div class="row"><span>工序</span><span>${a.seq}. ${a.op}</span></div>
      <div class="row"><span>设备/人员</span><span>${a.workcenter} · ${a.worker || "外协"}</span></div>
      <div class="row"><span>时间</span><span>${fmt(a.start)} → ${fmt(a.end)}</span></div>
      <div class="row"><span>数量/换型</span><span>${a.qty} 件 · ${a.setup}′</span></div>
      <div class="row"><span>状态</span><span>${a.status}${a.frozen ? " · 冻结" : ""}${a.manual ? " · 手工调整" : ""}</span></div>
      <div class="table-actions">
        <button class="ghost" data-act="start">开工</button>
        <button class="ghost" data-act="finish">完工报数</button>
        <button class="ghost" data-act="scan">扫码内容</button>
      </div>
      <p class="muted">扫码内容：ASG|${a.id} 或 ORD|${a.order}|${a.seq}</p>`;
    box.querySelectorAll("[data-act]").forEach((btn) => btn.addEventListener("click", async () => {
      const act = btn.dataset.act;
      if (act === "scan") {
        toast(`扫码内容已复制：ASG|${a.id}`);
        navigator.clipboard?.writeText(`ASG|${a.id}`);
        return;
      }
      const good = act === "finish" ? Number(prompt("良品数量", String(a.qty)) || 0) : 0;
      const scrap = act === "finish" ? Number(prompt("报废数量", "0") || 0) : 0;
      try {
        await api(`/api/assignments/${a.id}/report`, "POST", { kind: act, good, scrap });
        toast(act === "start" ? "已开工" : `完工：良品 ${good}，报废 ${scrap}`);
        load();
      } catch (e) { toast(e.message, true); }
    }));
  }

  function startDrag(ev, a, g) {
    if (a.frozen || a.status !== "planned") { toast("该工序已冻结/已开工，不能拖动", true); return; }
    ev.preventDefault();
    const svg = $("#gantt");
    const startX = ev.clientX, startY = ev.clientY;
    let dx = 0, targetLane = a.workcenter;
    g.classList.add("dragging");
    const move = (e) => {
      dx = e.clientX - startX;
      g.setAttribute("transform", `translate(${dx},0)`);
      const svgRect = svg.getBoundingClientRect();
      const ly = e.clientY - svgRect.top - TOP;
      const idx = Math.max(0, Math.min(lanes.length - 1, Math.floor(ly / LANE)));
      targetLane = lanes[idx];
    };
    const up = async () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      g.classList.remove("dragging");
      g.removeAttribute("transform");
      const msShift = Math.round((dx / pxPerMs) / 60000 / SNAP_MIN) * SNAP_MIN * 60000;
      if (!msShift && targetLane === a.workcenter) return;
      const newStart = new Date(parse(a.start) + msShift);
      const wc = (data.workcenters || []).find(item => item.code === targetLane);
      try {
        const res = await api(`/api/assignments/${a.id}/move`, "POST", {
          start: isoLocal(newStart),
          workcenter: wc ? wc.id : undefined,
        });
        toast(`已移动：${fmt(res.assignment.start)} · ${res.assignment.workcenter}`);
        load();
      } catch (e) {
        toast(`移动被拒绝：${e.message}`, true);
      }
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  }

  function renderOrders(m) {
    const rows = (m.orders || []).map(o => `<tr><td>${o.order}</td><td>${o.due.slice(5, 16).replace("T", " ")}</td>
      <td>${o.end.slice(5, 16).replace("T", " ")}</td>
      <td>${o.late_minutes > 0 ? `拖 ${Math.round(o.late_minutes / 60)}h` : "按期"}</td></tr>`).join("");
    $("#tab-orders").innerHTML = `<table><thead><tr><th>订单</th><th>交期</th><th>计划完工</th><th>交付</th></tr></thead>
      <tbody>${rows || '<tr><td colspan="4">无数据</td></tr>'}</tbody></table>
      <p class="muted">未排入：${(m.unscheduled || []).length} 道 · 警告：${(m.warnings || []).length} 条</p>`;
  }

  async function renderDispatch() {
    const [d, o] = await Promise.all([api("/api/dispatch"), api("/api/oee")]);
    const cards = (d.cards || []).map(c => `<tr><td>${c.machine}</td><td>${c.order}</td><td>${c.op}</td>
      <td>${c.operator}</td><td>${c.start.slice(11)}–${c.end.slice(11)}</td><td>${c.qty}</td>
      <td>${c.changeover ? `换型 ${c.setup}′` : "连续"}</td><td>${c.frozen ? "冻结" : "可调"}</td></tr>`).join("");
    const oee = (o.machines || []).map(m => `<tr><td>${m.machine}</td>
      <td>${Math.round(m.availability * 100)}%</td><td>${Math.round(m.performance * 100)}%</td>
      <td>${Math.round(m.quality * 100)}%</td><td><b>${Math.round(m.oee * 100)}%</b></td>
      <td>${m.source}</td></tr>`).join("");
    $("#tab-dispatch").innerHTML = `
      <h3>当日派工（${d.date || "-"}）</h3>
      <table><thead><tr><th>设备</th><th>订单</th><th>工序</th><th>人员</th><th>时间</th><th>数量</th><th>换型</th><th>冻结</th></tr></thead><tbody>${cards}</tbody></table>
      <h3>设备 OEE（${o.overall?.oee ? Math.round(o.overall.oee * 100) + "%" : "-"}）</h3>
      <table><thead><tr><th>设备</th><th>可用率</th><th>性能率</th><th>良品率</th><th>OEE</th><th>口径</th></tr></thead><tbody>${oee}</tbody></table>
      <p class="muted">${o.basis || ""}</p>`;
  }

  async function renderCapacity() {
    const c = await api("/api/capacity?days=7");
    const machines = c.summary?.machines || [];
    const body = (c.days || []).map(d => `<tr><td>${d.date.slice(5)}</td>${machines.map(m =>
      `<td>${Math.round((d.utilization[m] || 0) * 100)}%</td>`).join("")}</tr>`).join("");
    $("#tab-capacity").innerHTML = `<table><thead><tr><th>日期</th>${machines.map(m => `<th>${m}</th>`).join("")}</tr></thead><tbody>${body}</tbody></table>`;
  }

  async function renderVersions() {
    const [vs, audits] = await Promise.all([api("/api/versions"), api("/api/audits?limit=12")]);
    const vrows = vs.map(v => `<tr><td>#${v.id}</td><td>${v.created_at.slice(5, 16)}</td><td>${v.strategy}</td>
      <td>${v.solver}</td><td>${v.status}</td><td>${v.scope}</td></tr>`).join("");
    const arows = audits.map(a => `<tr><td>${a.created_at.slice(5, 16)}</td><td>${a.actor}</td>
      <td>${a.action}</td><td>${a.target}</td></tr>`).join("");
    $("#tab-versions").innerHTML = `<h3>版本</h3><table><thead><tr><th>版本</th><th>时间</th><th>策略</th><th>求解器</th><th>状态</th><th>范围</th></tr></thead><tbody>${vrows}</tbody></table>
      <h3>审计</h3><table><thead><tr><th>时间</th><th>操作人</th><th>动作</th><th>对象</th></tr></thead><tbody>${arows}</tbody></table>`;
  }

  async function load() {
    data = await api("/api/state");
    $("#versionBadge").textContent = data.id
      ? `版本 #${data.id} · ${data.strategy} · ${data.status}` : "尚无版本";
    $("#userChip").textContent = `${data.user} · ${data.role}`;
    renderKpis(data.metrics?.kpis);
    renderAdvice(data.metrics);
    renderOrders(data.metrics);
    renderGantt();
    if (data.id) renderDispatch().catch(() => {});
  }

  function bind() {
    $("#btnSolve").onclick = async () => {
      const btn = $("#btnSolve");
      btn.disabled = true; btn.textContent = "求解中…";
      try {
        const res = await api("/api/solve", "POST", { strategy: $("#strategy").value });
        toast(`版本 #${res.id}：${res.solver}，${Math.round((res.metrics.kpis.on_time_rate || 0) * 100)}% 按期`);
        await load();
      } catch (e) { toast(e.message, true); }
      finally { btn.disabled = false; btn.textContent = "重新排产"; }
    };
    const action = (label, act) => async () => {
      if (!data?.id) return toast("还没有版本", true);
      try {
        await api(`/api/plan/${data.id}/${act}`, "POST", { note: `${label}（${data.role}）` });
        toast(`${label}成功`);
        load();
      } catch (e) { toast(`${label}失败：${e.message}`, true); }
    };
    $("#btnSubmit").onclick = action("提交审批", "submit");
    $("#btnPublish").onclick = action("发布", "publish");
    document.querySelectorAll(".tabs button").forEach(btn => btn.onclick = () => {
      document.querySelectorAll(".tabs button").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      document.querySelectorAll(".tab-body").forEach(b => b.classList.add("hidden"));
      document.getElementById(`tab-${btn.dataset.tab}`).classList.remove("hidden");
      const fn = { dispatch: renderDispatch, capacity: renderCapacity, versions: renderVersions }[btn.dataset.tab];
      if (fn) fn().catch(e => toast(e.message, true));
    });
  }

  // 暴露只读数据与刷新入口，便于二次开发与自动化测试
  window.APS = { get data() { return data; }, reload: load };

  document.addEventListener("DOMContentLoaded", () => {
    bind();
    load().catch(e => toast(e.message, true));
  });
})();
