(() => {
  "use strict";
  const $ = (q) => document.querySelector(q);
  const data = window.TRAVEL_DEMO;
  const fileMode = location.protocol === "file:";
  const stages = [
    {
      id: "A",
      name: "需求理解",
      brief: "从用户原话提取路线、日期、预算，以及需要保留或更改的条件。",
      x: 12,
      y: 58,
    },
    {
      id: "B",
      name: "候选检索",
      brief: "从旅行数据库取出交通、住宿、餐饮与景点候选，记录可继续检索的范围。",
      x: 37,
      y: 32,
    },
    {
      id: "C",
      name: "行程求解",
      brief: "Z3 在候选中求解行程，处理预算和锁定条件，并尽可能保留已有安排。",
      x: 63,
      y: 60,
    },
    {
      id: "D",
      name: "验证决策",
      brief: "复核结果，决定交付、追问、补充候选或扩大求解范围。一次请求可能多次经过同一模块。",
      x: 88,
      y: 34,
    },
  ];
  const titles = {
    parse: "更新旅行约束",
    revision_guard: "核对本轮修改",
    retrieve: "检索候选",
    expand: "扩充候选",
    solve: "求解行程",
    validate: "核验方案",
    decide: "决定下一步",
    finish: "结束本轮",
  };
  const outcomes = { success: "已生成行程", clarify: "需要补充信息", failure: "当前范围未找到方案" };
  const casesZh = {
    "validation-000": "保留酒店，更换早餐",
    "validation-134": "遇到锁定条件时追问",
    "validation-120": "补查候选后替换晚餐",
  };
  const starters = [
    ["默特尔比奇三日行", "我想从 Washington 去 Myrtle Beach，1人，2022年3月13日至3月15日，共3天，预算1400美元。"],
    ["休斯敦双人游", "我想从 Santa Ana 去 Houston，2人，2022年3月21日至3月23日，共3天，预算3000美元。"],
  ];
  const edits = [
    ["降预算，保留酒店", "预算减少25%，保留酒店。"],
    ["换第二天早餐", "换掉第2天的早餐。"],
  ];
  const live = {
    sessionId: null,
    engine: null,
    turn: null,
    events: [],
    history: [],
    pending: false,
    phase: "idle",
    plans: [],
  };
  let available = { available: false, localAvailable: false },
    checked = false,
    replay = null,
    focused = null,
    dayIndex = 0;
  let view = "workbench";
  let cursor = null,
    playbackTimer = null;
  const el = (tag, text, cl = "") => {
    const n = document.createElement(tag);
    if (text !== null && text !== undefined) n.textContent = text;
    if (cl) n.className = cl;
    return n;
  };
  const button = (text, fn, cl = "btn") => {
    const b = el("button", text, cl);
    b.type = "button";
    b.addEventListener("click", fn);
    return b;
  };
  const money = (n) => (Number.isFinite(n) ? "$" + n.toLocaleString("en-US") : "—");
  function showNotice(msg, localLink = false) {
    const n = $("#notice");
    n.replaceChildren();
    n.hidden = !msg;
    if (!msg) return;
    n.append(document.createTextNode(msg));
    if (localLink) {
      const a = el("a", "打开本机工作台");
      a.href = "http://127.0.0.1:8765/";
      n.append(a);
    }
  }
  function activate(v) {
    view = new Set(["workbench", "evolution", "benchmark"]).has(v) ? v : "workbench";
    $("#workbench").hidden = view !== "workbench";
    $("#insights").hidden = view === "workbench";
    document.querySelectorAll("[data-view]").forEach((b) => {
      const on = b.dataset.view === view;
      b.classList.toggle("active", on);
      if (on) b.setAttribute("aria-current", "page");
      else b.removeAttribute("aria-current");
    });
    if (view === "workbench") requestAnimationFrame(draw);
    else if (window.TravelInsights) window.TravelInsights.render(view, $("#insights"), data);
    else $("#insights").replaceChildren(el("p", "请确认页面的策略与测评数据已加载。"));
  }
  document.querySelectorAll("[data-view]").forEach((b) =>
    b.addEventListener("click", () => {
      location.hash = b.dataset.view;
      activate(b.dataset.view);
    }),
  );
  window.addEventListener("hashchange", () => activate(location.hash.slice(1)));
  function working() {
    return replay
      ? { turn: replay.c.turns[replay.i], events: replay.c.turns[replay.i].events, phase: "replay" }
      : live;
  }
  function shownEvents() {
    const all = working().events;
    return cursor === null ? all : all.slice(0, cursor);
  }
  function stopPlayback(reset = true) {
    clearInterval(playbackTimer);
    playbackTimer = null;
    if (reset) cursor = null;
  }
  $("#play-steps").onclick = () => {
    if (playbackTimer) {
      stopPlayback(false);
      renderProgress();
      return;
    }
    const count = working().events.length;
    if (!count) return;
    if (cursor === null || cursor >= count) cursor = 1;
    focused = null;
    renderProgress();
    playbackTimer = setInterval(() => {
      cursor = Math.min(count, cursor + 1);
      if (cursor === count) stopPlayback(false);
      renderProgress();
    }, 650);
    renderProgress();
  };
  $("#step-range").oninput = (e) => {
    stopPlayback(false);
    cursor = Number(e.target.value);
    focused = null;
    renderProgress();
  };
  function setQuick() {
    const q = $("#quick");
    q.replaceChildren(el("span", live.sessionId ? "继续修改" : "试一条"));
    for (const [label, text] of live.sessionId ? edits : starters)
      q.append(
        button(
          label,
          () => {
            $("#request-input").value = text;
            $("#request-input").focus();
          },
          "",
        ),
      );
  }
  function connection() {
    const n = $("#connection");
    n.dataset.state = "offline";
    const eng = $("#engine"),
      model = eng.value === "model";
    const sample = available.dataMode === "course_sample";
    $("#data-source").textContent = sample ? "课程示例库 / Z3 求解器" : "TravelPlanner 数据库 / Z3 求解器";
    eng.disabled = !!live.sessionId || live.pending;
    $(".guard-control").hidden = !!replay || fileMode || available.supportsRevisionGuard !== true;
    $("#revision-guard").disabled = !!live.sessionId || live.pending;
    if (replay) {
      n.textContent = "回放来自已保存的真实运行，切换轮次不会调用模型。";
      return;
    }
    if (fileMode) {
      n.textContent = "文件预览可回放。输入新需求请打开本机工作台。";
      return;
    }
    if (!checked) {
      n.textContent = "正在检查本机服务…";
      return;
    }
    if (model && available.available) {
      n.dataset.state = "ready";
      n.textContent =
        (available.model || "Qwen3") + " 已连接 · " +
        (sample ? "使用课程示例库。" : "") + "输入路线时用英文城市名，并写明日期和天数。";
      return;
    }
    if (!model && available.localAvailable) {
      n.dataset.state = "ready";
      n.textContent = sample
        ? "本地规则解析 · 在线试玩使用三条路线的自编课程数据，B、C、D 实际检索、求解和验证。"
        : "本地规则解析 · B、C、D 使用真实数据库与 Z3，本模式不调用大模型。";
      return;
    }
    n.textContent = model ? "模型未连接。" : "本地运行环境暂不可用。";
    const more = button("检查连接", () => checkService(false), "btn subtle small");
    n.append(more);
  }
  async function checkService(auto) {
    if (fileMode) {
      checked = true;
      connection();
      return;
    }
    try {
      const r = await fetch("/api/status", { cache: "no-store", signal: AbortSignal.timeout(9000) });
      if (!r.ok) throw Error();
      available = await r.json();
    } catch {
      available = { available: false, localAvailable: false };
    }
    checked = true;
    $("#engine option[value=model]").textContent = available.model
      ? available.model + " 模型"
      : "Qwen3 模型";
    if (auto && !live.sessionId && !live.pending)
      $("#engine").value = available.available ? "model" : "local_rules";
    connection();
  }
  function history() {
    const n = $("#history");
    n.replaceChildren();
    n.hidden = !replay && !live.history.length;
    if (replay) {
      const t = working().turn;
      const controls = el("div", null, "replay-controls");
      const sel = el("select", null, "clean");
      sel.id = "replay-case";
      sel.setAttribute("aria-label", "回放样例");
      data.cases.forEach((c) => {
        const o = el("option", casesZh[c.id] || c.id);
        o.value = c.id;
        sel.append(o);
      });
      sel.value = replay.c.id;
      sel.onchange = () =>
        showReplay(
          data.cases.find((c) => c.id === sel.value),
          0,
        );
      controls.append(sel);
      const rounds = el("div", null, "segmented");
      replay.c.turns.forEach((_, i) => {
        const b = button(
          ["首轮计划", "第一次修改", "第二次修改"][i] || "第" + (i + 1) + "轮",
          () => showReplay(replay.c, i),
          "",
        );
        b.setAttribute("aria-pressed", i === replay.i);
        rounds.append(b);
      });
      controls.append(rounds);
      n.append(controls, el("p", t.request, "replay-text"));
      return;
    }
    for (const item of live.history) n.append(el("div", item.text, "bubble " + item.role));
    if (live.history.length) n.scrollTop = n.scrollHeight;
  }
  function presentation() {
    $("#request-form").hidden = !!replay;
    $("#quick").hidden = !!replay;
    $(".engine-control").hidden = !!replay;
    $("#new-chat").hidden = !replay && !live.sessionId && !live.history.length;
    $("#new-chat").textContent = replay ? "退出回放" : "新对话";
    $("#new-chat").disabled = live.pending && !replay;
    $("#open-replay").disabled = live.pending;
    $("#composer-title").lastChild.textContent = replay ? "行程回放" : "旅行对话";
    $("#send-request").disabled = live.pending;
    $("#request-input").disabled = live.pending;
    $("#send-request span").textContent = live.pending
      ? "规划中…"
      : live.sessionId
        ? "发送修改"
        : "开始规划";
    setQuick();
    history();
    connection();
    renderProgress();
    renderPlan();
  }
  function showReplay(c, i) {
    if (!c || live.pending) return;
    stopPlayback();
    replay = { c, i };
    dayIndex = 0;
    focused = null;
    showNotice("");
    if ($("#replay-dialog").open) $("#replay-dialog").close();
    presentation();
    if (!fileMode || i === 0) $("#workbench").scrollIntoView({ block: "start", behavior: "auto" });
  }
  const caseList = $("#case-list");
  data.cases.forEach((c) => {
    const b = button(c.origin + " → " + c.destination, () => showReplay(c, 0), "case-button");
    b.append(el("small", (casesZh[c.id] || c.id) + " · " + c.id));
    caseList.append(b);
  });
  $("#open-replay").onclick = () => $("#replay-dialog").showModal();
  $("#new-chat").onclick = () => {
    if (replay) {
      replay = null;
    } else if (!live.pending) {
      $("#revision-guard").checked = false;
      Object.assign(live, {
        sessionId: null,
        engine: null,
        turn: null,
        events: [],
        history: [],
        pending: false,
        phase: "idle",
        plans: [],
      });
    }
    stopPlayback();
    dayIndex = 0;
    focused = null;
    showNotice("");
    presentation();
    $("#request-input").focus();
  };
  $("#engine").onchange = () => {
    showNotice("");
    connection();
  };
  function nodeState(module) {
    const run = working(),
      visible = shownEvents(),
      relevant = visible.filter((e) => e.module === module);
    if (!relevant.length) return "pending";
    const last = visible.at(-1);
    return last?.module === module &&
      ((run.phase === "running" && last.kind === "start") ||
        (cursor !== null && cursor < run.events.length))
      ? "active"
      : "done";
  }
  const nodes = $("#nodes");
  stages.forEach((s) => {
    const b = button(
      s.id,
      () => {
        focused = focused === s.id ? null : s.id;
        renderProgress();
      },
      "node",
    );
    b.style.setProperty("--x", s.x + "%");
    b.style.setProperty("--y", s.y + "%");
    b.dataset.module = s.id;
    b.setAttribute("aria-label", s.id + " " + s.name);
    b.append(el("span", s.name, "label"));
    nodes.append(b);
  });
  function draw() {
    if (view !== "workbench") return;
    const canvas = $("#lines"),
      host = $("#diagram"),
      w = host.clientWidth,
      h = host.clientHeight;
    if (!w || !h) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
    const ctx = canvas.getContext("2d");
    ctx.scale(dpr, dpr);
    const pos = stages.map((s) => [(w * s.x) / 100, (h * s.y) / 100]);
    ctx.lineCap = "round";
    // A separate lower lane shows D sending work back to B or C.
    const visible = shownEvents(),
      didLoop =
        visible.some((e) => (e.node || e.kind) === "expand") ||
        visible.filter((e) => (e.node || e.kind) === "solve" && e.kind !== "start").length > 1;
    const bx = pos[1][0],
      dx = pos[3][0],
      cy = h * 0.91;
    ctx.setLineDash([3, 6]);
    ctx.strokeStyle = didLoop ? "#efa185" : "rgba(143,186,169,.38)";
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    ctx.moveTo(dx + 10, pos[3][1]);
    ctx.bezierCurveTo(w * 0.99, pos[3][1] + 16, w * 0.99, cy, dx, cy);
    ctx.lineTo(bx + 8, cy);
    ctx.quadraticCurveTo(bx - 23, cy, bx - 23, cy - 19);
    ctx.lineTo(bx - 23, pos[1][1] + 13);
    ctx.stroke();
    ctx.setLineDash([]);
    for (let i = 1; i < pos.length; i++) {
      const [x0, y0] = pos[i - 1],
        [x1, y1] = pos[i],
        mid = (x0 + x1) / 2;
      ctx.lineWidth = 2.3;
      ctx.strokeStyle = nodeState(stages[i].id) === "pending" ? "#719b8c" : "#a0e2c5";
      ctx.beginPath();
      ctx.moveTo(x0, y0);
      ctx.bezierCurveTo(mid, y0, mid, y1, x1, y1);
      ctx.stroke();
      ctx.fillStyle = ctx.strokeStyle;
      ctx.beginPath();
      ctx.arc(mid, (y0 + y1) / 2, 2.6, 0, Math.PI * 2);
      ctx.fill();
    }
  }
  function eventTitle(e) {
    return titles[e.node || e.kind] || e.title || e.module;
  }
  function renderProgress() {
    const run = working(),
      events = shownEvents(),
      last = events.at(-1),
      status = $("#flow-status");
    $("#pipeline").setAttribute("aria-busy", String(!replay && live.pending));
    const label = {
      idle: "等待输入",
      queued: "等待执行",
      running: "运行中",
      done: "本轮完成",
      error: "本轮中断",
      replay: "真实回放",
    };
    status.textContent =
      cursor !== null && cursor < run.events.length ? "步骤回放" : label[run.phase] || "等待输入";
    status.dataset.state = live.pending ? "active" : events.length ? "done" : "idle";
    $("#timeline").hidden = !(["done", "replay"].includes(run.phase) && run.events.length);
    $("#step-range").max = Math.max(1, run.events.length);
    $("#step-range").value = events.length || 1;
    $("#step-label").textContent = events.length + " / " + run.events.length;
    $("#play-steps").textContent = playbackTimer
      ? "暂停"
      : cursor !== null && cursor < run.events.length
        ? "继续回看"
        : "逐步回看";
    nodes.querySelectorAll("button").forEach((b) => {
      b.dataset.state = nodeState(b.dataset.module);
      b.setAttribute("aria-pressed", b.dataset.module === focused);
    });
    const desc = $("#stage-detail");
    desc.replaceChildren();
    const s = stages.find((x) => x.id === focused),
      e = s ? [...events].reverse().find((q) => q.module === s.id) : last;
    if (s)
      desc.append(
        el("strong", s.id + " · " + s.name + "  "),
        document.createTextNode(e ? e.detail || eventTitle(e) : s.brief),
      );
    else if (e)
      desc.append(
        el("strong", e.module + " · " + eventTitle(e) + "  "),
        document.createTextNode(e.detail || ""),
      );
    else desc.textContent = "选择一个节点可查看它的职责。运行后，这里显示当前步骤。";
    const log = $("#events");
    log.replaceChildren();
    $("#event-count").textContent = events.length ? events.length + " 条" : "";
    if (!events.length) {
      log.append(
        el(
          "div",
          run.phase === "error"
            ? "本轮在产生执行事件前中断。"
            : "开始规划后，这里按时间显示实际步骤及其输出。",
          "empty",
        ),
      );
      draw();
      return;
    }
    const list = el("ol", null, "events-list");
    events.forEach((ev) => {
      const li = el("li");
      li.append(el("span", ev.module, "event-letter"));
      const c = el("div");
      c.append(el("strong", eventTitle(ev) + (ev.kind === "start" ? " · 开始" : "")));
      if (ev.detail) c.append(el("p", ev.detail));
      li.append(c);
      list.append(li);
    });
    log.append(list);
    if (live.pending) list.scrollTop = list.scrollHeight;
    draw();
  }
  function stat(target, ...values) {
    for (const [k, v] of values) {
      const box = el("div");
      box.append(el("small", k), el("b", String(v)));
      target.append(box);
    }
  }
  function renderPlan() {
    const root = $("#plan"),
      turn = working().turn;
    root.replaceChildren();
    $("#plan-status").textContent = turn ? (replay ? "归档结果" : "本轮结果") : "";
    if (!turn) {
      const box = el("div", null, "empty");
      box.append(
        el("p", live.pending ? "正在生成本轮结果…" : "等待第一条旅行需求。"),
        el("div", "系统返回后可以按天查看交通、住宿和餐饮，以及本轮改动的位置。", "muted"),
      );
      root.append(box);
      return;
    }
    root.append(el("span", outcomes[turn.outcome] || turn.outcome, "tag"));
    if (turn.question) root.append(el("p", turn.question, "question"));
    else if (turn.outcome === "failure" && turn.response)
      root.append(el("p", turn.response, "replay-text"));
    const counts = el("div", null, "metric-strip");
    stat(
      counts,
      ["核算总价", money(turn.cost)],
      ["预算", money(turn.budget)],
      ["工具调用", turn.tools ?? "—"],
      ["改动位置", (turn.changed || []).length],
    );
    root.append(counts);
    let planDays = turn.days || [],
      previous = false;
    if (!planDays.length) {
      let earlier = replay
        ? replay.c.turns
            .slice(0, replay.i)
            .reverse()
            .find((t) => t.days?.length)
        : live.plans.at(-1);
      if (earlier) {
        previous = true;
        planDays = earlier.days;
        root.append(el("p", "上一次已展示的行程", "muted small"));
      }
    }
    if (!planDays.length) return;
    dayIndex = Math.min(Math.max(dayIndex, 0), planDays.length - 1);
    const tabs = el("div", null, "tab-days");
    planDays.forEach((d, i) => {
      const b = button(
        "第 " + d.day + " 天",
        () => {
          dayIndex = i;
          renderPlan();
        },
        "",
      );
      b.setAttribute("aria-pressed", dayIndex === i);
      tabs.append(b);
    });
    root.append(tabs);
    const d = planDays[dayIndex],
      items = el("dl", null, "day-items");
    for (const [field, caption] of [
      ["city", "城市"],
      ["transport", "交通"],
      ["breakfast", "早餐"],
      ["lunch", "午餐"],
      ["dinner", "晚餐"],
      ["attractions", "游览"],
      ["hotel", "住宿"],
    ]) {
      const v = Array.isArray(d[field]) ? d[field].join(" / ") : d[field];
      if (!v) continue;
      const changed =
        !previous &&
        turn.changed?.includes("day" + d.day + "." + (field === "hotel" ? "accommodation" : field));
      const pair = el("div", null, "day-item" + (changed ? " changed" : ""));
      pair.append(el("dt", caption), el("dd", v + (changed ? " · 本轮更换" : "")));
      items.append(pair);
    }
    root.append(items);
  }
  async function api(url, opts = {}) {
    const r = await fetch(url, { ...opts, cache: "no-store", signal: AbortSignal.timeout(15000) });
    let value;
    try {
      value = await r.json();
    } catch {
      throw Error("本机服务没有返回有效数据。");
    }
    if (!r.ok) throw Error(value.error || "请求失败，请检查本机服务。");
    return value;
  }
  async function submit(ev) {
    ev.preventDefault();
    const input = $("#request-input"),
      text = input.value.trim();
    if (!text) {
      showNotice("先输入一条旅行需求。");
      input.focus();
      return;
    }
    if (live.pending) return;
    if (fileMode) {
      showNotice("文件预览无法执行新请求。", true);
      return;
    }
    if (!checked) await checkService(false);
    const engine = live.engine || $("#engine").value;
    if (!(engine === "model" ? available.available : available.localAvailable)) {
      showNotice(
        engine === "model"
          ? "模型服务暂未连接。可以切换本地规则解析，或在模型上线后检查连接。"
          : "当前环境无法运行本地规则。请从项目环境启动工作台。",
      );
      return;
    }
    stopPlayback();
    Object.assign(live, { pending: true, phase: "queued", events: [], turn: null });
    live.history.push({ role: "user", text });
    replay = null;
    focused = null;
    dayIndex = 0;
    showNotice("");
    presentation();
    try {
      const response = await api("/api/jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text,
          engine,
          ...(live.sessionId ? { sessionId: live.sessionId } : {}),
          ...(!live.sessionId && available.supportsRevisionGuard && $("#revision-guard").checked
            ? { revisionGuard: true }
            : {}),
        }),
      });
      live.sessionId = response.sessionId;
      live.engine = engine;
      input.value = "";
      let readFailures = 0;
      while (true) {
        let job;
        try {
          job = await api("/api/jobs/" + encodeURIComponent(response.jobId));
          readFailures = 0;
        } catch (err) {
          if (++readFailures >= 3) throw err;
          await new Promise((r) => setTimeout(r, 700));
          continue;
        }
        live.events = job.events || [];
        live.phase = job.status;
        renderProgress();
        if (job.status === "done") {
          if (!job.turn) throw Error("本轮缺少最终结果。");
          live.turn = job.turn;
          live.events = job.turn.events || live.events;
          if (job.turn.days?.length) live.plans.push(job.turn);
          const reply =
            job.turn.question ||
            (job.turn.outcome === "success"
              ? "本轮行程已生成，核算总价 " + money(job.turn.cost) + "。"
              : job.turn.response) ||
            outcomes[job.turn.outcome] ||
            "本轮已结束。";
          live.history.push({ role: "reply", text: reply });
          break;
        }
        if (job.status === "error") throw Error(job.error || "本轮执行失败。");
        await new Promise((r) => setTimeout(r, 250));
      }
    } catch (err) {
      live.phase = "error";
      showNotice(err.message || "无法连接工作台。");
      live.history.push({ role: "reply", text: "本轮未能完成。" });
    } finally {
      live.pending = false;
      presentation();
    }
  }
  $("#request-form").addEventListener("submit", submit);
  $("#request-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.isComposing && (e.metaKey || e.ctrlKey)) {
      e.preventDefault();
      $("#request-form").requestSubmit();
    }
  });
  if (typeof ResizeObserver !== "undefined") new ResizeObserver(draw).observe($("#diagram"));
  else window.addEventListener("resize", draw);
  presentation();
  activate(location.hash.slice(1));
  checkService(true);
})();
