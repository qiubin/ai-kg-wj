const $ = (id) => document.getElementById(id);
const esc = (x) =>
  String(x ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
const opt = (v, label) =>
  '<option value="' + esc(v) + '">' + esc(label) + "</option>";
const messages = {
  HIT: "命中",
  NO_MATCH: "未命中",
  NOT_APPLICABLE: "不适用",
  INSUFFICIENT_DATA: "资料不足",
  PENDING: "待确认",
  UNKNOWN: "未知",
  CONFLICT: "证据冲突",
  draft: "草稿",
  enabled: "沙箱已启用",
  withdrawn: "已撤回",
};
const translate = {
  male: "男",
  female: "女",
  none: "未使用",
  initiating: "拟启用",
  maintenance: "维持期",
  initiation_phase_12w: "起始 12 周",
  true: "是",
  false: "否",
};
const show = (v) => (v == null ? "未记录" : (translate[v] ?? String(v)));
const err = (e) => ($("messages").textContent = e.message || String(e));
async function api(path, data) {
  const url =
    "/api/knowledge/" +
    (path.startsWith("hcm-lab") ? "" : "clinical-lab/") +
    path;
  const res = await fetch(
    url,
    data
      ? {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(data),
        }
      : {},
  );
  const json = await res.json();
  if (!res.ok)
    throw Error(
      typeof json.detail === "string"
        ? json.detail
        : "请核对字段类型、必填项和取值范围",
    );
  return json;
}
function click(id, fn) {
  $(id).onclick = async () => {
    $("messages").textContent = "";
    $(id).disabled = true;
    try {
      await fn();
    } catch (e) {
      err(e);
    } finally {
      if ($(id)) $(id).disabled = false;
    }
  };
}
let rules,
  fields,
  catalog,
  focus,
  seq = 0,
  timer,
  entry = 0,
  reviewSeq = 0;
const common = { age_years: 42, confirmed_hcm: true };
const wall = { max_lv_wall_thickness_mm: 15 };
const samples = [
  [
    "初筛 · 家族史",
    "父亲确诊肥厚型心肌病。本人否认晕厥。",
    {
      age_years: 32,
      confirmed_hcm: false,
      hcm_family_history: true,
      unexplained_syncope: false,
    },
    "将已确诊改为是，观察 G01 退出初筛。",
  ],
  [
    "形态诊断 · 病因待核",
    "超声：最大室壁厚度 15 mm。其他病因尚待核实。",
    { age_years: 36, ...wall, confirmed_hcm: false },
    "点击 G02 的待补项，模拟完成病因核实后选择是。",
  ],
  [
    "梗阻分型",
    "超声：静息压差 25 mmHg，运动后压差 45 mmHg。",
    { ...common, resting_lvotg_mmhg: 25, exercise_lvotg_mmhg: 45 },
    "修改运动后压差，观察分型变化。",
  ],
  [
    "心脏淀粉样变",
    "超声：最大室壁厚度 15 mm。可见心尖保留征。",
    { age_years: 64, ...wall, echo_apical_sparing: true },
  ],
  [
    "Fabry 鉴别",
    "短 PR 间期，无预激。",
    { ...wall, sex: "female", short_pr_without_preexcitation: true },
  ],
  [
    "遗传代谢病",
    "青年，室性预激。",
    {
      ...wall,
      age_years: 19,
      young_population_confirmed: true,
      ventricular_preexcitation_wpw: true,
    },
  ],
  [
    "长期高血压",
    "长期高血压，超声提示对称性肥厚。",
    {
      age_years: 56,
      ...wall,
      long_standing_hypertension: true,
      symmetric_lvh_ivs_free_wall_lt_1_3: true,
    },
  ],
  [
    "二级预防",
    "既往心脏骤停复苏。",
    { ...common, prior_arrest_vf_unstable_sustained_vt: true },
  ],
  [
    "一级预防",
    "影像：最大室壁厚度 30 mm。",
    {
      ...common,
      max_lv_wall_thickness_mm: 30,
      prior_arrest_vf_unstable_sustained_vt: false,
    },
  ],
  [
    "风险评分",
    "动态心电图：非持续性室速。超声：静息压差 65 mmHg。",
    {
      ...common,
      prior_arrest_vf_unstable_sustained_vt: false,
      prior_septal_reduction_therapy: false,
      max_lv_wall_thickness_mm: 25,
      left_atrial_diameter_mm: 46,
      resting_lvotg_mmhg: 65,
      scd_family_history: true,
      holter_nsvt: true,
      unexplained_syncope_6m: true,
    },
  ],
  [
    "梗阻与医嘱",
    "静息压差 62 mmHg。LVEF 66%。有扩血管药医嘱。",
    {
      ...common,
      resting_lvotg_mmhg: 62,
      lvef_percent: 66,
      active_vasodilator_or_digoxin_order: true,
    },
  ],
  [
    "维拉帕米核查",
    "静息压差 105 mmHg。伴低血压。医嘱含维拉帕米。",
    {
      ...common,
      resting_lvotg_mmhg: 105,
      hypotension_or_resting_severe_dyspnea: true,
      active_verapamil_order: true,
    },
  ],
  [
    "房颤抗凝核查",
    "确诊肥厚型心肌病，合并房颤。",
    {
      ...common,
      clinical_atrial_fibrillation: true,
      active_anticoagulation_order: false,
      anticoagulation_contraindicated: false,
    },
  ],
  [
    "房颤用药核查",
    "合并房颤。医嘱含普罗帕酮。",
    {
      ...common,
      clinical_atrial_fibrillation: true,
      active_propafenone_order: true,
    },
  ],
  [
    "玛伐凯泰监测",
    "维持治疗中。LVEF 48%。",
    {
      ...common,
      mavacamten_status: "maintenance",
      lvef_percent: 48,
      weeks_since_last_echo: 12,
      cyp2c19_strong_or_cyp3a4_mod_strong_inhibitor: false,
    },
  ],
];
const refs = (k) => [
  ...rules
    .filter((r) => r.required_inputs.includes(k))
    .map((r) => r.id.slice(4)),
  ...(catalog?.packs || [])
    .filter((r) => [...treeItems(r.payload.draft.tree),...(r.payload.draft.items||[]),...(r.payload.draft.groups||[]).flatMap(g=>g.items)].some((x) => x.field === k))
    .map((r) => r.name),
];
function control(k) {
  const f = fields[k],
    label = f.label + (f.unit ? " (" + f.unit + ")" : "");
  const attrs = ' id="f-' + k + '" aria-label="' + esc(label) + '"';
  return (
    "<label><span>" +
    esc(label) +
    "</span>" +
    (f.type === "number"
      ? '<input type="number" step="any" placeholder="未记录"' + attrs + ">"
      : "<select" +
        attrs +
        ">" +
        opt("", "未记录") +
        (f.options || [true, false]).map((v) => opt(v, show(v))).join("") +
        "</select>") +
    "<small>" +
    refs(k).join(" · ") +
    "</small></label>"
  );
}
const blocked = new Set();
function load(i) {
  blocked.clear();
  const sample = samples[i] || ["", "", {}];
  focus = rules[i]?.id;
  $("case").value = String(i);
  $("document").value = sample[1];
  $("hint").textContent = focus
    ? focus.slice(4) +
      "　" +
      (sample[3] || "修改下方关联字段，查看右侧判定和原文依据。")
    : "自行填写病历，未知字段请留空。";
  const keys = rules[i]?.required_inputs || [
    "age_years",
    "sex",
    "confirmed_hcm",
  ];
  const rest = Object.keys(fields).filter((k) => !keys.includes(k));
  const groups = rest.reduce((acc, k) => {
    (acc[fields[k].source] ??= []).push(k);
    return acc;
  }, Object.create(null));
  $("chart").innerHTML =
    "<fieldset><legend>" +
    (focus ? focus.slice(4) + " 关联字段" : "基本资料") +
    '</legend><div class="grid">' +
    keys.map(control).join("") +
    "</div></fieldset>" +
    Object.entries(groups)
      .map(
        ([s, arr]) =>
          "<details><summary>" +
          esc(s) +
          " · " +
          arr.length +
          ' 项</summary><div class="grid">' +
          arr.map(control).join("") +
          "</div></details>",
      )
      .join("");
  for (const [k, v] of Object.entries(sample[2])) $("f-" + k).value = v;
  clearEvidence();
  run();
}
function clearEvidence() {
  reviewSeq++;
  $("evidence").replaceChildren();
}
function inputs(includeConflicts = false) {
  const p = {};
  for (const [k, f] of Object.entries(fields)) {
    if (!includeConflicts && blocked.has(k)) continue;
    const el = $("f-" + k);
    if (el.validity.badInput) throw Error("请检查 " + f.label);
    if (el.value !== "")
      p[k] =
        f.type === "boolean"
          ? el.value === "true"
          : f.type === "number"
            ? Number(el.value)
            : el.value;
  }
  return p;
}
function jump(k) {
  const el = $("f-" + k),
    box = el.closest("details");
  if (box) box.open = true;
  el.scrollIntoView({ block: "center" });
  el.focus();
}
function card(r, p) {
  const s = rules.find((x) => x.id === r.rule_id);
  const marks = (keys, missing) =>
    keys
      .map(
        (k) =>
          '<button class="jump" data-key="' +
          k +
          '">' +
          esc(fields[k].label) +
          " · " +
          (missing ? "去填写" : esc(show(p[k])) + esc(fields[k].unit)) +
          "</button>",
      )
      .join("");
  return (
    '<article id="' +
    s.id +
    '" class="' +
    (focus === s.id ? "focus" : "") +
    '"><div class="row"><b>' +
    s.id.slice(4) +
    "　" +
    esc(s.title) +
    '</b><span class="pill ' +
    r.status +
    '">' +
    messages[r.status] +
    "</span></div>" +
    "<p>" +
    esc(r.summary) +
    "</p><small>" +
    esc([...r.triggered_factors, ...(r.follow_up || [])].join(" · ")) +
    "</small>" +
    (r.missing_fields.length
      ? "<div>待补充 " + marks(r.missing_fields, true) + "</div>"
      : "") +
    "<details " +
    (focus === s.id ? "open" : "") +
    "><summary>判定逻辑与病历字段</summary><p>" +
    esc(s.logic_summary) +
    "</p>" +
    marks(
      s.required_inputs.filter((k) => p[k] != null),
      false,
    ) +
    "</details>" +
    "<details><summary>指南原文 " +
    s.bound_quotes.length +
    " 条 · " +
    (s.published ? "已发布" : "未发布") +
    "</summary>" +
    s.bound_quotes
      .map(
        (q) =>
          "<blockquote>" +
          esc(q.quote) +
          "<br><small>" +
          esc(q.doc_id) +
          "　页 " +
          esc(q.page_no ?? "待核") +
          "</small></blockquote>",
      )
      .join("") +
    (s.blockers.length
      ? '<p class="notice">' +
        esc(
          s.blockers
            .map((v) => (typeof v === "string" ? v : JSON.stringify(v)))
            .join(" · "),
        ) +
        "</p>"
      : "") +
    "<small>版本 " +
    esc(s.version) +
    "</small></details></article>"
  );
}
const selected = () =>
  Array.from($("optional").querySelectorAll(":checked"), (x) => x.value);
function run() {
  $("compiled").replaceChildren();
  const ticket = ++seq;
  clearTimeout(timer);
  for (const id of ["results", "extra", "progress", "messages"])
    $(id).replaceChildren();
  if (blocked.size)
    $("messages").textContent =
      "证据冲突，以下字段暂按未知处理。请提取并复核后重算 · " +
      [...blocked].map((k) => fields[k].label).join("、");
  $("status").textContent = "试算中…";
  timer = setTimeout(async () => {
    try {
      const p = inputs(),
        reply = await api("simulate", { inputs: p, packs: selected() });
      if (ticket !== seq) return;
      $("status").textContent =
        reply.engine +
        " · " +
        reply.results.length +
        " 条 / " +
        reply.counts.HIT +
        " 命中";
      $("progress").innerHTML = reply.results
        .map(
          (r) =>
            '<button class="' +
            r.status +
            '" data-id="' +
            r.rule_id +
            '" title="' +
            esc(r.title + " · " + messages[r.status]) +
            '">' +
            r.rule_id.slice(4) +
            "</button>",
        )
        .join("");
      $("extra").innerHTML =
        reply.conflicts
          .map(
            (c) =>
              '<div class="notice">动作冲突，待核实 ' +
              esc(c.join(" ↔ ")) +
              "</div>",
          )
          .join("") +
        reply.extra
          .map(
            (r) =>
              "<p>" +
              esc(r.name) +
              " · " +
              messages[r.status] +
              " " +
              (r.status === "HIT" ? esc(r.action) : "") +
              "</p>",
          )
          .join("");
      const rank = (r) =>
        r.rule_id === focus
          ? -1
          : ["HIT", "INSUFFICIENT_DATA", "NO_MATCH", "NOT_APPLICABLE"].indexOf(
              r.status,
            );
      $("results").innerHTML = reply.results
        .sort((a, b) => rank(a) - rank(b))
        .map((r) => card(r, p))
        .join("");
      $("results").scrollTop = 0;
    } catch (e) {
      if (ticket === seq) {
        $("status").textContent = "无判定";
        err(e);
      }
    }
  }, 150);
}
$("results").onclick = (e) => {
  if (e.target.dataset.key) jump(e.target.dataset.key);
};
$("progress").onclick = (e) => {
  if (e.target.dataset.id)
    $(e.target.dataset.id).scrollIntoView({ block: "nearest" });
};
$("document").oninput = clearEvidence;
$("chart").oninput = () => {
  clearEvidence();
  run();
};
$("case").onchange = () => load(+$("case").value);
click("reset", () => load(+$("case").value));
click("blank", () => load(15));
click("go", () => $("panel").scrollIntoView());
click("conflict", async () => {
  load(13);
  $("hint").textContent = "G14　同一事实有相反描述。核对原文并确认后再试算。";
  $("document").value = "入院记录：确诊房颤。\n复查：否认房颤。";
  await extract();
});
click("extract", extract);
click("semantic", async () => {
  await extract();
  const ticket = reviewSeq;
  const notes = await api("semantic", {
    text: $("document").value,
    inputs: inputs(),
  });
  if (ticket !== reviewSeq) return;
  for (const item of notes) {
    const card = $("v-" + item.field)?.closest("article");
    if (card)
      card.insertAdjacentHTML(
        "beforeend",
        '<p class="note">本地模型 · 原文位置 ' +
          item.start +
          " · " +
          esc(item.note) +
          "</p>",
      );
  }
});
async function extract() {
  const text = $("document").value,
    ticket = ++reviewSeq;
  const doc = { text, inputs: inputs(true) },
    items = await api("extract", doc);
  if (ticket !== reviewSeq) return;
  for (const [k, item] of Object.entries(items)) {
    if (item.state === "CONFLICT") blocked.add(k);
  }
  run();
  $("evidence").innerHTML =
    "<small>复核会记录署名、文书指纹、位置与修改理由。点击原文定位。</small>" +
    Object.entries(items)
      .map(
        ([k, item]) =>
          "<article><b>" +
          esc(fields[k].label) +
          " · " +
          messages[item.state] +
          " " +
          (item.state === "PENDING" ? show(item.suggestion) : "") +
          "</b>" +
          item.evidence
            .map(
              (e) =>
                '<blockquote><button class="jump" data-start="' +
                e.start +
                '" data-end="' +
                e.end +
                '">' +
                esc(e.quote) +
                "</button> " +
                esc(e.subject + " · " + e.section + " · " + show(e.value)) +
                "</blockquote>",
            )
            .join("") +
          '<div class="grid">' +
          (fields[k].type === "number"
            ? '<input id="v-' +
              k +
              '" type="number" step="any" value="' +
              (item.suggestion ?? "") +
              '">'
            : '<select id="v-' +
              k +
              '">' +
              opt("", "保持未知") +
              [true, false].map((v) => opt(v, show(v))).join("") +
              "</select>") +
          '<input id="a-' +
          k +
          '" placeholder="复核人"><input id="r-' +
          k +
          '" placeholder="核对依据或更正理由"><button id="c-' +
          k +
          '">确认并重算</button></div></article>',
      )
      .join("");
  if (!Object.keys(items).length)
    $("evidence").textContent = "无可核对候选，请手工录入。";
  for (const [k, item] of Object.entries(items)) {
    $("v-" + k).value = item.suggestion ?? "";
    click("c-" + k, async () => {
      const raw = $("v-" + k).value,
        value =
          raw === ""
            ? null
            : fields[k].type === "boolean"
              ? raw === "true"
              : Number(raw);
      const result = await api("confirm", {
        ...doc,
        field: k,
        value,
        actor: $("a-" + k).value,
        reason: $("r-" + k).value,
      });
      if (ticket !== reviewSeq) return;
      blocked.delete(k);
      $("f-" + k).value = result.value ?? "";
      clearEvidence();
      run();
      $("evidence").textContent =
        fields[k].label +
        " 已复核 · " +
        show(result.value) +
        "，可重新提取其余候选。";
      await refresh();
    });
  }
}
$("evidence").onclick = (e) => {
  const d = e.target.dataset;
  if (d.start != null) {
    const doc = $("document");
    doc.focus();
    const index = (n) => [...doc.value].slice(0, +n).join("").length;
    doc.setSelectionRange(index(d.start), index(d.end));
  }
};
function dictionary() {
  const filter = $("search").value.toLowerCase();
  const rows = Object.entries(fields).filter(([k, f]) =>
    [k, f.label, ...refs(k)].join(" ").toLowerCase().includes(filter),
  );
  $("total").textContent = rows.length + " 项";
  $("dictionary").innerHTML = rows
    .map(
      ([k, f]) =>
        '<article><div class="row"><b>' +
        esc(f.label) +
        " " +
        esc(f.unit) +
        "</b>" +
        (f.type === "boolean"
          ? '<button data-field="' + k + '">配置提取</button>'
          : "") +
        "</div><small>" +
        esc(k) +
        " · " +
        esc(f.source) +
        "<br>" +
        refs(k).join(" / ") +
        " · " +
        (catalog.templates[k]
          ? "词典 v" + catalog.templates[k].version
          : ["lvef_percent", "max_lv_wall_thickness_mm"].includes(k) ||
              k.endsWith("lvotg_mmhg")
            ? "数值与单位"
            : "结构化录入") +
        "</small></article>",
    )
    .join("");
}
function fillTemplate() {
  const template = catalog.templates[$("field").value];
  $("terms").value = template?.terms.join("\n") || "";
  $("section").value = template?.section || "";
}
$("search").oninput = dictionary;
$("dictionary").onclick = (e) => {
  if (e.target.dataset.field) {
    $("field").value = e.target.dataset.field;
    fillTemplate();
    $("terms").focus();
  }
};
$("field").onchange = fillTemplate;
click("saveTemplate", async () => {
  const field = $("field").value;
  await api("templates", {
    field,
    actor: $("author").value,
    terms: $("terms").value.split("\n").filter(Boolean),
    section: $("section").value,
    version: catalog.templates[field]?.version || 1,
  });
  clearEvidence();
  await refresh();
  $("messages").textContent = "模板已保存，请重新提取";
});
function add(item = { field: "age_years", operator: ">=", value: 18 }) {
  const row = document.createElement("div");
  row.className = "condition";
  row.innerHTML =
    "<select>" +
    Object.entries(fields)
      .map(([k, f]) => opt(k, f.label + " " + f.unit))
      .join("") +
    "</select><select></select><span></span><button>×</button>";
  const [field, op, holder, remove] = row.children;
  field.value = item.field;
  function change() {
    const f = fields[field.value];
    op.innerHTML = (
      f.type === "number" ? [">", ">=", "<", "<=", "==", "!="] : ["==", "!="]
    )
      .map((x) => opt(x, x))
      .join("");
    holder.innerHTML =
      f.type === "number"
        ? '<input style="width:100%" type="number" step="any">'
        : "<select>" +
          (f.options || [true, false]).map((v) => opt(v, show(v))).join("") +
          "</select>";
  }
  field.onchange = change;
  change();
  op.value = item.operator;
  holder.firstChild.value = item.value;
  remove.onclick = () => {
    row.remove();
    flow();
  };
  $("conditions").append(row);
  flow();
}
function draft() {
  const items = Array.from($("conditions").children, (row) => {
    const [field, op, holder] = row.children,
      k = field.value,
      t = fields[k].type,
      raw = holder.firstChild.value;
    return {
      field: k,
      operator: op.value,
      value:
        t === "number" && raw !== ""
          ? Number(raw)
          : t === "boolean"
            ? raw === "true"
            : raw,
    };
  });
  return {
    ...Object.fromEntries(
      ["pack", "code", "source", "action", "gate", "target", "direction"].map(
        (k) => [k, $(k).value.trim()],
      ),
    ),
    items,
  };
}
function flow() {
  $("compiled").replaceChildren();
  const d = draft();
  $("flow").innerHTML =
    "病历 → " +
    d.items
      .map(
        (i) =>
          "<em>" +
          esc(fields[i.field].label + " " + i.operator + " " + show(i.value)) +
          "</em>",
      )
      .join(" " + d.gate.toUpperCase() + " ") +
    " → " +
    esc(d.action);
}
$("packs").oninput = flow;
function edit(d) {
  if(d.tree||d.groups?.length){$("messages").textContent="分组规则请在规则引擎的条件编辑器中载入";return}
  for (const k of [
    "pack",
    "code",
    "source",
    "action",
    "gate",
    "target",
    "direction",
  ])
    $(k).value = d[k];
  $("conditions").replaceChildren();
  d.items.forEach(add);
}
click("add", () => add());
function preview(r) {
  $("compiled").innerHTML =
    "<p>" +
    messages[r.status] +
    " · 编译版本 " +
    esc(r.version.slice(0, 12)) +
    "</p><details><summary>查看 DRL 与画布 JSON</summary><pre>" +
    esc(r.drl) +
    "\n" +
    esc(JSON.stringify(r.canvas, null, 2)) +
    "</pre></details>";
}
async function compile(save) {
  const d = draft(),
    prev = catalog.packs.find((x) => x.name === d.pack + "/" + d.code);
  const reply = await api("canvas", {
    draft: d,
    actor: $("editor").value,
    inputs: inputs(),
    save,
    previous: prev?.seq || 0,
  });
  preview(reply);
  if (save) {
    await refresh();
    run();
  }
}
click("preview", () => compile(false));
click("saveRule", () => compile(true));
for (const mode of ["local", "model"])
  click(mode === "local" ? "parse" : "ai", async () => {
    const { pack, code } = draft();
    const r = await api("suggest", {
      mode,
      rule_id: $("seed").value,
      pack,
      code,
    });
    edit(r.draft);
    await compile(false);
  });
async function refresh() {
  catalog = await api("catalog");
  $("build").textContent =
    "DRL " +
    catalog.artifact.slice(0, 10) +
    " · " +
    rules.filter((r) => r.published).length +
    "/15 正式发布";
  dictionary();
  fillTemplate();
  $("reviewList").innerHTML =
    catalog.reviews
      .slice()
      .reverse()
      .map(
        (r) =>
          "<article>" +
          esc(fields[r.name].label + " → " + show(r.payload.value)) +
          "<p>" +
          esc(r.payload.reason) +
          "</p><small>" +
          esc(r.actor + " · " + r.created + " · " + r.payload.state) +
          "</small></article>",
      )
      .join("") || "尚无复核记录";
  $("list").innerHTML =
    catalog.packs
      .map(
        (r) =>
          "<article><b>" +
          esc(r.name) +
          " · " +
          messages[r.payload.status] +
          "</b><p>" +
          esc(r.payload.draft.action) +
          "</p><small>" +
          esc(r.actor) +
          " · v" +
          r.seq +
          '</small><nav><button id="edit' +
          r.seq +
          '">载入</button>' +
          (r.payload.status === "withdrawn"
            ? ""
            : '<button id="decide' +
              r.seq +
              '">' +
              (r.payload.status === "draft" ? "审核启用" : "撤回") +
              "</button>") +
          "</nav></article>",
      )
      .join("") || "暂无自定义包，可先试算再保存。";
  for (const r of catalog.packs) {
    click("edit" + r.seq, () => edit(r.payload.draft));
    if (r.payload.status !== "withdrawn")
      click("decide" + r.seq, async () => {
        await api("packs", {
          name: r.name,
          actor: $("editor").value,
          previous: r.seq,
          status: r.payload.status === "draft" ? "enabled" : "withdrawn",
        });
        await refresh();
        run();
      });
  }
  $("versions").innerHTML =
    catalog.history
      .slice()
      .reverse()
      .map(
        (r) =>
          '<p><button id="history' +
          r.seq +
          '">载入 v' +
          r.seq +
          "</button> " +
          esc(r.name + " · " + messages[r.payload.status] + " · " + r.actor) +
          "</p>",
      )
      .join("") || "暂无版本";
  for (const r of catalog.history)
    click("history" + r.seq, () => edit(r.payload.draft));
  const retain = selected();
  const packs = [
    ...new Set(
      catalog.packs
        .filter((r) => r.payload.status === "enabled")
        .map((r) => r.payload.draft.pack),
    ),
  ];
  $("optional").innerHTML = packs.length
    ? "<h3>联合试算</h3>" +
      packs
        .map(
          (k) =>
            "<label><span>" +
            esc(k) +
            '<input type="checkbox" value="' +
            esc(k) +
            '" ' +
            (retain.includes(k) ? "checked" : "") +
            "></span></label>",
        )
        .join("")
    : "";
}
$("optional").onchange = run;
async function init() {
  const data = await api("hcm-lab/golden-rules");
  fields = (await api("catalog")).fields;
  rules = data.rules;
  $("case").innerHTML =
    samples
      .map(([name], i) => opt(i, rules[i].id.slice(4) + "　" + name))
      .join("") + opt(15, "自填病历");
  $("field").innerHTML = Object.entries(fields)
    .filter(([, f]) => f.type === "boolean")
    .map(([k, f]) => opt(k, f.label))
    .join("");
  $("field").value = "hcm_family_history";
  $("seed").innerHTML = rules
    .map((r) =>
      opt(r.id, r.id.slice(4) + " · " + r.bound_quotes.length + " 条证据"),
    )
    .join("");
  $("seed").value =
    rules.find((r) => r.bound_quotes.length && !r.blockers.length)?.id ||
    rules[0].id;
  add();
  load(0);
  await refresh();
  for (const btn of document.querySelectorAll("[data-page]"))
    btn.onclick = () => {
      $("messages").textContent = "";
      for (const p of document.querySelectorAll(".page"))
        p.hidden = p.id !== btn.dataset.page;
      for (const b of document.querySelectorAll("[data-page]"))
        b.classList.toggle("active", btn === b);
      if (btn.dataset.page === "casework") run();
    };
}
click("define", async () => {
  const data = {
    key: $("newCode").value,
    label: $("newName").value,
    type: $("newType").value,
    unit: $("newUnit").value,
    source: $("newSource").value,
    actor: $("newActor").value,
  };
  await api("definitions", data);
  fields[data.key] = data;
  if (data.type === "boolean")
    $("field").insertAdjacentHTML("beforeend", opt(data.key, data.label));
  $("chart").insertAdjacentHTML("beforeend", control(data.key));
  for (const el of document.querySelectorAll(".condition select:first-child"))
    el.insertAdjacentHTML("beforeend", opt(data.key, data.label));
  await refresh();
  $("messages").textContent = "已添加 " + data.label;
});
init().catch(err);

function treeItems(n){return !n?[]:n.children?n.children.flatMap(treeItems):[n]}
