(() => {
  "use strict";

  const styles = `
.ti{--ti-ink:#183e3d;--ti-dim:#536c66;--ti-line:#d8e2da;--ti-green:#22655c;--ti-tint:#eff5ef;--ti-orange:#ab482b;--ti-warm:#f8eee5;color:var(--ti-ink);padding-bottom:1.5rem}
.ti .page-head{display:flex;align-items:end;justify-content:space-between;gap:1.1rem;flex-wrap:wrap}
.ti h1,.ti h2,.ti h3,.ti p,.ti dl,.ti dd{margin:0}
.ti h1{font-size:clamp(1.8rem,3.4vw,2.7rem);line-height:1.15}
.ti h2{font-size:1.13rem;line-height:1.4}.ti h3{font-size:1rem;line-height:1.45}
.ti .ti-lead,.ti .ti-note{line-height:1.65;color:var(--ti-dim);font-size:.9rem}
.ti .ti-lead{margin-top:.45rem}.ti .ti-note{margin-top:.5rem}
.ti .ti-panel{background:#fff;border:1px solid var(--ti-line);border-radius:16px;padding:clamp(1rem,2.4vw,1.55rem);min-width:0}
.ti .ti-toolbar{display:inline-flex;gap:.25rem;flex-wrap:wrap;padding:.25rem;background:#eaf0e9;border:1px solid var(--ti-line);border-radius:12px}
.ti .ti-toolbar button{appearance:none;border:0;border-radius:8px;background:transparent;color:var(--ti-dim);font:inherit;font-size:.86rem;font-weight:600;min-height:36px;padding:.35rem .8rem;cursor:pointer}
.ti .ti-toolbar button[aria-pressed="true"]{background:var(--ti-ink);color:#fff}
.ti :is(button,select,summary):focus-visible{outline:3px solid #b04e2e;outline-offset:3px}
.ti .ti-stack{display:grid;gap:1rem;margin-top:1rem}
.ti .ti-grid{display:grid;grid-template-columns:minmax(0,1.25fr) minmax(0,1fr);gap:1rem}
.ti .ti-facts{display:flex;flex-wrap:wrap;gap:.5rem 1.7rem;border-top:1px solid var(--ti-line);padding-top:.8rem;margin-top:1rem}
.ti .ti-facts div{display:grid;gap:.12rem}.ti .ti-facts dt{font-size:.76rem;color:var(--ti-dim)}
.ti .ti-facts dd,.ti .ti-pct,.ti .ti-count,.ti .ti-table td{font-variant-numeric:tabular-nums}
.ti .ti-facts dd{font-size:1.07rem;font-weight:650}
.ti .ti-quote{margin:.9rem 0 .65rem;border-left:3px solid #d57854;background:#faf4ed;border-radius:0 8px 8px 0;padding:.85rem 1rem;font-size:.98rem;line-height:1.6;overflow-wrap:anywhere;color:#423d34}
.ti .ti-id{font-family:ui-monospace,monospace;font-size:.77rem;color:var(--ti-dim);overflow-wrap:anywhere}
.ti .ti-compact{margin-top:.8rem}
.ti .ti-table-wrap{max-width:100%;overflow-x:auto;margin-top:.65rem}
.ti .ti-table{border-collapse:collapse;width:100%;font-size:.87rem;text-align:left}
.ti .ti-table th,.ti .ti-table td{padding:.55rem .45rem;border-bottom:1px solid var(--ti-line);white-space:nowrap}
.ti .ti-table th{font-weight:600}.ti .ti-table thead{color:var(--ti-dim);font-size:.75rem}
.ti .ti-table :is(td,th):not(:first-child){text-align:right}
.ti .ti-outcome{display:flex;align-items:center;gap:.42rem;font-size:.85rem;font-weight:650;color:var(--ti-green);margin-top:.8rem}
.ti .ti-outcome::before{content:"";width:7px;height:7px;background:currentColor;border-radius:50%;flex:none}
.ti .ti-details{margin-top:.7rem;font-size:.82rem;color:var(--ti-dim)}
.ti .ti-details summary{cursor:pointer;width:fit-content;color:var(--ti-green);font-weight:600}
.ti .ti-details pre,.ti .ti-details p{margin:.5rem 0 0;line-height:1.6;white-space:pre-wrap;overflow-wrap:anywhere;font-family:inherit}
.ti .ti-controls{display:flex;justify-content:space-between;align-items:center;gap:.75rem;flex-wrap:wrap}
.ti .ti-picker{font-size:.82rem;display:flex;align-items:center;gap:.5rem;flex-wrap:wrap}
.ti .ti-picker select{font:inherit;color:var(--ti-ink);border:1px solid #aabbb0;background:#fff;border-radius:8px;padding:.45rem .6rem;min-height:36px;max-width:100%}
.ti .ti-forks{margin-top:1rem;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:.75rem}
.ti .ti-branch{border-radius:12px;padding:1rem;background:var(--ti-tint);border:1px solid var(--ti-line);min-width:0}
.ti .ti-branch .ti-state{color:var(--ti-green);font-weight:600;margin-top:.3rem;font-size:.88rem}
.ti .ti-branch[data-result="failure"] .ti-state{color:var(--ti-orange)}
.ti .ti-branch .ti-facts{border-color:#d1e0d3}
.ti .ti-bars{list-style:none;padding:0;margin:.9rem 0 0}
.ti .ti-bars li{display:grid;grid-template-columns:minmax(7.8rem,1fr) minmax(3rem,2.6fr) 4.1rem 5.7rem;gap:.75rem;align-items:center;min-height:40px;border-top:1px solid #edf1eb;font-size:.87rem}
.ti .ti-label{font-weight:600;line-height:1.35}
.ti .ti-track{display:block;height:8px;border-radius:4px;background:#eaf0e9;overflow:hidden}
.ti .ti-track i{display:block;height:100%;background:#3f7b68;border-radius:inherit}
.ti .ti-partial .ti-track i{background:#bc6947}
.ti .ti-pct{font-weight:650;text-align:right}
.ti .ti-count{font-size:.77rem;text-align:right;color:var(--ti-dim)}
.ti .ti-partial{background:#fcf7f1;border-color:#ead9c9}
.ti .ti-partial .ti-bars li{border-color:#eee2d5}
.ti .ti-sr{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
@media(max-width:720px){.ti .ti-grid{grid-template-columns:1fr}.ti .ti-bars li{grid-template-columns:minmax(6rem,1.12fr) minmax(1.5rem,1.1fr) 3.4rem 4.5rem;gap:.4rem;font-size:.81rem}}
@media(max-width:480px){.ti .ti-forks{grid-template-columns:1fr}.ti .ti-bars li{grid-template-columns:minmax(5.1rem,1.6fr) minmax(1.2rem,1fr) 3.3rem 4rem}.ti .ti-toolbar button{padding:.35rem .65rem}.ti .ti-facts{gap:.5rem 1.1rem}}
`;

  const actions = {
    call_b_expand: "定向扩展候选",
    call_c_repair: "扩大可修改范围",
  };

  const labels = {
    direct: "B0 直接生成",
    feedback: "B1 反馈重写",
    b2: "B2 固定候选池",
    fixed: "固定流程",
    global: "全局修复",
    rules: "规则策略",
    llm: "模型策略",
    hybrid: "原版混合策略",
    candidate: "离线候选策略",
  };

  const metrics = {
    initial: {
      label: "首轮规划",
      note: "首轮请求获得正确结果的比例。每段对话贡献一个首轮。",
      unit: "首轮",
    },
    revisions: {
      label: "修改请求",
      note: "两次修改中，按独立规则答对的比例。应追问的请求按系统是否追问计分。",
      unit: "修改轮",
    },
    dialogues: {
      label: "三轮全对",
      note: "同一次运行中，首轮与两次修改全部答对的对话比例。",
      unit: "段对话",
    },
  };

  const states = new WeakMap();
  const fmt = (n) => new Intl.NumberFormat("zh-CN").format(n);
  const pct = (n) =>
    new Intl.NumberFormat("zh-CN", { style: "percent", maximumFractionDigits: 1 }).format(n);
  function el(tag, cls, value) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (value != null) node.textContent = value;
    return node;
  }

  function group(items, key, title, change) {
    const wrap = el("div", "segmented ti-toolbar");
    wrap.setAttribute("role", "group");
    wrap.setAttribute("aria-label", title);
    const buttons = [];
    for (const [id, label] of items) {
      const button = el("button", "", label);
      button.type = "button";
      button.setAttribute("aria-pressed", String(id === key));
      button.addEventListener("click", () => {
        for (const [other, value] of buttons) other.setAttribute("aria-pressed", String(value === id));
        change(id);
      });
      buttons.push([button, id]);
      wrap.append(button);
    }
    return wrap;
  }

  function heading(title, description) {
    const wrap = el("div", "page-head");
    const copy = el("div");
    copy.append(el("h1", "", title), el("p", "ti-lead", description));
    wrap.append(copy);
    return wrap;
  }

  function panel(title, extra) {
    const node = el("section", "panel ti-panel" + (extra ? " " + extra : ""));
    node.append(el("h2", "", title));
    return node;
  }

  function facts(entries) {
    const list = el("dl", "metric-strip ti-facts");
    for (const [label, value] of entries) {
      const item = el("div");
      item.append(el("dt", "", label), el("dd", "", value));
      list.append(item);
    }
    return list;
  }

  function disclosure(title, text, language) {
    const box = el("details", "ti-details");
    const body = el("p", "", text);
    if (language) body.lang = language;
    box.append(el("summary", "", title), body);
    return box;
  }

  function table(headers, rows, caption) {
    const wrap = el("div", "ti-table-wrap");
    const tab = el("table", "ti-table");
    const top = el("thead");
    const head = el("tr");
    for (const title of headers) {
      const cell = el("th", "", title);
      cell.scope = "col";
      head.append(cell);
    }
    top.append(head);
    const body = el("tbody");
    for (const [name, ...values] of rows) {
      const tr = el("tr");
      const row = el("th", "", name);
      row.scope = "row";
      tr.append(row);
      for (const value of values) tr.append(el("td", "", value));
      body.append(tr);
    }
    tab.append(el("caption", "ti-sr", caption), top, body);
    wrap.append(tab);
    return wrap;
  }

  function selectionCard(evo) {
    const sel = evo.selection,
      a = sel.original,
      b = sel.candidate;
    const node = panel("独立选择集");
    node.append(
      el("p", "ti-note", `${evo.selectionIds.length} 个行程，每个行程两条修改。两个版本接收相同请求。`),
    );
    node.append(
      table(
        ["策略", "正确修改", "工具调用", "模型 token"],
        [
          ["原版", `${a.correct} / ${a.turns}`, fmt(a.tools), fmt(a.tokens)],
          ["候选", `${b.correct} / ${b.turns}`, fmt(b.tools), fmt(b.tokens)],
        ],
        "原版与候选在选择集上的结果",
      ),
    );
    const winner = sel.winner === "original" ? "保留原版" : "采用候选";
    let reason = "按独立正确数与工具调用数选择。";
    if (a.correct === b.correct && a.tools === b.tools)
      reason = "正确修改数、工具数相同，按预设平局规则保留原版。";
    else if (a.correct === b.correct)
      reason = `正确修改数相同，${a.tools < b.tools ? "原版" : "候选"}少用 ${Math.abs(a.tools - b.tools)} 次工具。`;
    node.append(el("p", "ti-outcome", winner), el("p", "ti-note", reason));
    node.append(disclosure("查看选择标准原文", sel.criterion, "en"));
    return node;
  }

  function candidateCard(evo) {
    const node = panel("模型生成的候选提示");
    node.append(
      el("p", "ti-note", `模型读取 ${evo.developmentIds.length} 个开发行程的反馈，提出以下追加提示。`),
    );
    const prompt = el("blockquote", "ti-quote", evo.candidate.suffix);
    prompt.lang = "en";
    node.append(prompt, el("span", "ti-id", `候选版本 ${evo.candidate.id}`));
    node.append(disclosure("查看模型生成的理由", evo.candidate.rationale, "en"));
    return node;
  }

  function branchCard(branch) {
    const box = el("article", "ti-branch");
    box.dataset.result = branch.outcome;
    box.append(el("h3", "", actions[branch.action] || branch.action));
    const result = {
      valid_plan: "行程通过独立检查",
      no_plan: "未交付行程",
      correct_clarification: "按预期追问",
    };
    box.append(el("p", "ti-state", result[branch.goldStatus] || branch.goldStatus));
    box.append(
      facts([
        ["额外工具调用", fmt(branch.tools)],
        ["额外模型 token", fmt(branch.tokens)],
      ]),
    );
    box.append(disclosure("查看分支返回原文", branch.response, "en"));
    return box;
  }

  function forkCard(evo, state) {
    const card = el("section", "panel ti-panel");
    const controls = el("div", "ti-controls");
    controls.append(el("h2", "", "同一起点的两个动作"));
    const picker = el("label", "ti-picker");
    picker.append(el("span", "", "切换决策点"));
    const select = el("select");
    evo.forks.forEach((p, i) => {
      const opt = el("option", "", `${i + 1} / ${evo.forks.length} · ${p.task} · 第 ${p.turn + 1} 轮`);
      opt.value = String(i);
      select.append(opt);
    });
    picker.append(select);
    controls.append(picker);
    card.append(controls);
    if (!evo.forks.length) {
      picker.hidden = true;
      card.append(el("p", "ti-note", "开发集未记录到可分叉的决策点。"));
      return card;
    }
    const body = el("div");
    const renderFork = () => {
      const p = evo.forks[Number(select.value)];
      const note = el(
        "p",
        "ti-note",
        `从同一份中间状态分别执行两种动作，直到本轮结束。原轨迹先执行「${actions[p.observedAction] || p.observedAction}」。`,
      );
      const branches = el("div", "ti-forks");
      p.branches.forEach((b) => branches.append(branchCard(b)));
      body.replaceChildren(
        note,
        branches,
        disclosure("查看决策点原始上下文", p.context, "en"),
        el("p", "ti-id ti-compact", `状态指纹 ${p.fingerprint.slice(0, 12)} · ${p.source}`),
      );
    };
    select.value = String(Math.min(state.fork[evo.k] || 0, evo.forks.length - 1));
    select.addEventListener("change", () => {
      state.fork[evo.k] = Number(select.value);
      renderFork();
    });
    renderFork();
    card.append(body);
    return card;
  }

  function usageCard(evo) {
    const box = el("details", "panel ti-panel ti-details");
    box.append(el("summary", "", "查看各阶段的模型用量"));
    const phases = {
      development: "开发行程",
      forks: "动作分叉",
      reflection: "生成候选",
      selection_original: "选择集 · 原版",
      selection_candidate: "选择集 · 候选",
    };
    box.append(
      table(
        ["阶段", "请求", "缓存命中", "输入 token", "输出 token"],
        Object.entries(phases).map(([id, label]) => {
          const u = evo.usage[id];
          return [label, fmt(u.calls), fmt(u.cached), fmt(u.inputTokens), fmt(u.outputTokens)];
        }),
        "开发、分叉及选择的实际模型请求与 token",
      ),
    );
    box.append(
      el(
        "p",
        "ti-id ti-compact",
        `来源 ${evo.source.summary} · SHA-256 ${evo.source.sha256.slice(0, 12)}`,
      ),
    );
    return box;
  }

  function evolution(wrap, data, state) {
    const title = heading(
      "策略自进化",
      "从开发行程的同一个决策点试跑两个动作，再用另一组行程选择提示版本。",
    );
    const body = el("div", "ti-stack");
    function update() {
      const evo = state.mode === "normal" ? data.evolution : data.evolution.stress;
      const intro = el("div", "ti-grid");
      intro.append(candidateCard(evo), selectionCard(evo));
      body.replaceChildren(intro, forkCard(evo, state), usageCard(evo));
    }
    title.append(
      group(
        [
          ["normal", `常规 · k=${data.evolution.k}`],
          ["stress", `压力 · k=${data.evolution.stress.k}`],
        ],
        state.mode,
        "每个候选池的初始检索数",
        (id) => {
          state.mode = id;
          update();
        },
      ),
    );
    wrap.append(title, body);
    update();
  }

  function bars(rows, key) {
    const list = el("ul", "ti-bars");
    list.setAttribute("aria-label", metrics[key].label + "正确率");
    for (const row of rows) {
      const item = el("li");
      const track = el("span", "ti-track");
      track.setAttribute("aria-hidden", "true");
      const bar = el("i");
      bar.style.width = String(100 * Math.max(0, Math.min(1, row[key]))) + "%";
      track.append(bar);
      const [correct, total] = row.counts[key];
      const count = el("span", "ti-count", `${correct} / ${total}`);
      count.setAttribute("aria-label", `${total} ${metrics[key].unit}中答对 ${correct}`);
      item.append(
        el("span", "ti-label", labels[row.id] || row.label),
        track,
        el("span", "ti-pct", pct(row[key])),
        count,
      );
      list.append(item);
    }
    return list;
  }

  function benchmark(wrap, data, state) {
    const title = heading("整体测评", "比较九种系统配置在三轮旅行对话中的独立评测结果。");
    const body = el("div", "ti-stack");
    const update = () => {
      const key = state.metric,
        rows = [...data.benchmark].sort((a, b) => b[key] - a[key]);
      const full = rows.filter((r) => r.complete),
        partial = rows.filter((r) => !r.complete);
      const { benchmarkHardware, benchmarkSource, auxiliaryCpuDialogues, auxiliaryCpuTurns } = data.provenance;
      const gpu = benchmarkHardware === "GPU" || benchmarkSource === "early-stats/summaries.csv";
      const complete = panel(gpu ? "GPU 评测结果" : "评测结果");
      complete.append(
        el("p", "ti-note", `${full.length} 组按正确率从高到低排列。 ${metrics[key].note}`),
      );
      if (full.length)
        complete.append(
          el(
            "p",
            "ti-note",
            `每组覆盖 ${full[0].observed} 段对话（40 个行程 × 3 次重复）。条形右侧为答对数 / 实际分母。`,
          ),
        );
      complete.append(bars(full, key));
      if (auxiliaryCpuDialogues)
        complete.append(el("p", "ti-note", `另有 ${fmt(auxiliaryCpuDialogues)} 段 CPU 补充实验，共 ${fmt(auxiliaryCpuTurns)} 轮，单独统计。图中只展示 GPU 结果。`));
      const cards = [complete];
      if (partial.length) {
        const incomplete = panel("部分覆盖的条件", "ti-partial");
        const counts = partial
          .map(
            (r) =>
              `${labels[r.id] || r.label} 已完成 ${r.observed} / ${r.expected} 段对话（${pct(r.observed / r.expected)}）`,
          )
          .join("；");
        incomplete.append(
          el("p", "ti-note", counts + "。这里的比例仅覆盖已完成样本。"),
          bars(partial, key),
        );
        cards.push(incomplete);
      }
      const src = disclosure(
        "查看汇总来源",
        `${data.provenance.benchmarkSource}\n全 40 个行程，合并三次重复的观测。\nSHA-256 ${data.provenance.benchmarkSha256}`,
      );
      cards.push(src);
      body.replaceChildren(...cards);
    };
    title.append(
      group(
        Object.entries(metrics).map(([k, v]) => [k, v.label]),
        state.metric,
        "选择正确率指标",
        (id) => {
          state.metric = id;
          update();
        },
      ),
    );
    wrap.append(title, body);
    update();
  }

  function render(view, root, data) {
    if (!root || (view !== "evolution" && view !== "benchmark"))
      throw new TypeError("Expected a root and evolution or benchmark view");
    if (!document.getElementById("travel-insights-style")) {
      const sheet = el("style", "", styles);
      sheet.id = "travel-insights-style";
      document.head.append(sheet);
    }
    const state = states.get(root) || { mode: "normal", fork: {}, metric: "revisions" };
    states.set(root, state);
    const wrap = el("div", "ti");
    if (view === "evolution") evolution(wrap, data, state);
    else benchmark(wrap, data, state);
    root.replaceChildren(wrap);
  }

  window.TravelInsights = Object.freeze({ render });
})();
