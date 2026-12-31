import { Modal, Select } from "antd";
import ConditionFlow from "./ConditionFlow";
import React, { useState, useEffect } from "react";
import "./conditions.css";

async function api(path, body) {
  const res = await fetch(
    "/api/knowledge/clinical-lab/" + path,
    body
      ? {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        }
      : {},
  );
  const data = await res.json();
  if (!res.ok)
    throw Error(
      typeof data.detail === "string"
        ? data.detail
        : JSON.stringify(data.detail),
    );
  return data;
}
const pending = new Map();
const gates = { and: "全部满足 AND", or: "任一满足 OR" };
const leaf = () => ({ field: "", operator: "==", value: "" });
const blank = () => ({ gate: "and", children: [leaf()] });
function leaves(n) {
  return n.children ? n.children.flatMap(leaves) : [n];
}
function migrate(d) {
  if (d.tree) return d;
  const { groups = [], items = [], gate, ...meta } = d;
  const group = (g) => ({ gate: g.gate, children: g.items });
  const inner = {
    gate,
    children: groups.length ? groups.filter((g) => !g.scope).map(group) : items,
  };
  const scope = groups.filter((g) => g.scope).map(group);
  return {
    ...meta,
    tree: scope.length ? { gate: "and", children: [...scope, inner] } : inner,
  };
}
export default function ConditionEditor({
  rule,
  baseline,
  inputs,
  change,
  view,
  states,
  phases,
}) {
  const [info, set] = useState(),
    [d, put] = useState(),
    [actor, sign] = useState(""),
    [result, show] = useState(),
    [error, warn] = useState(""),
    [busy, lock] = useState(false);
  const [editing, open] = useState(null);
  const id = rule.id;
  const seed = (data) => ({
    pack: "HCM",
    code: id.slice(4),
    origin: id,
    target: "review",
    direction: "allow",
    source: id + " 配置模板（待复核）",
    action: rule.title,
    ...data.templates[id],
  });
  const latest = (data, name) =>
    data.history.filter((e) => e.name === name).at(-1);
  useEffect(() => {
    api("condition-editor")
      .then((data) => {
        set(data);
        const base = seed(data),
          saved = latest(data, base.pack + "/" + base.code)?.payload.draft;
        put(pending.get(id) || (saved ? migrate(saved) : base));
      })
      .catch((e) => warn(e.message));
  }, [id]);
  if (!d) return error || "加载条件字典…";
  const { fields, history } = info,
    name = d.pack + "/" + d.code,
    last = latest(info, name),
    tree = d.tree;
  const same = JSON.stringify(last?.payload.draft) === JSON.stringify(d);
  const reset = (x) => {
    put(x);
    show(null);
    warn("");
    pending.set(id, x);
  };
  const update = (x) => reset({ ...d, ...x });
  const keys = [
    ...new Set(
      leaves(tree)
        .map((t) => t.field)
        .filter(Boolean),
    ),
  ];
  if (keys.includes("scd_risk_percent"))
    for (const k of [
      "confirmed_hcm",
      "age_years",
      "prior_arrest_vf_unstable_sustained_vt",
      "prior_septal_reduction_therapy",
      "max_lv_wall_thickness_mm",
      "left_atrial_diameter_mm",
      "resting_lvotg_mmhg",
      "provoked_lvotg_mmhg",
      "scd_family_history",
      "holter_nsvt",
      "unexplained_syncope_6m",
    ])
      if (!keys.includes(k)) keys.push(k);
  const at = (path) =>
    path
      .split(".")
      .slice(1)
      .reduce((node, k) => node.children[k], tree);
  function patch(path, changes) {
    const copy = structuredClone(tree);
    const node = path
      .split(".")
      .slice(1)
      .reduce((n, k) => n.children[k], copy);
    Object.assign(node, changes);
    update({ tree: copy });
  }
  function valid(n) {
    return n.children
      ? n.children.length && n.children.every(valid)
      : n.field && n.value !== "";
  }
  async function run(mode) {
    lock(true);
    warn("");
    show(null);
    try {
      if (mode === "save" && !actor.trim()) throw Error("请填写操作人");
      if (["enabled", "withdrawn"].includes(mode)) {
        await api("packs", { name, actor, previous: last.seq, status: mode });
      } else {
        if (!valid(tree))
          throw Error("每个条件组至少需要一个条件，请选择字段并填写值");
        const out = await api("canvas", {
          draft: d,
          inputs,
          actor,
          save: mode === "save",
          previous: last?.seq || 0,
        });
        show({ ...out, inputs });
      }
      if (mode !== "test") {
        const data = await api("condition-editor");
        set(data);
        put(latest(data, name).payload.draft);
        pending.delete(id);
      }
    } catch (e) {
      warn(e.message);
    } finally {
      lock(false);
    }
  }
  function select(value, labels, onChange, title) {
    return (
      <select
        aria-label={title}
        value={value}
        onChange={(e) => onChange(e.target.value)}
      >
        {Object.entries(labels).map(([k, v]) => (
          <option key={k} value={k}>
            {v}
          </option>
        ))}
      </select>
    );
  }
  function valueBox(k, v, write, title) {
    const f = fields[k];
    if (f?.type === "number")
      return (
        <input
          aria-label={title}
          type="number"
          step="any"
          placeholder="未填"
          value={v ?? ""}
          onChange={(e) =>
            write(e.target.value === "" ? "" : Number(e.target.value))
          }
        />
      );
    const options = f.options || [true, false];
    return select(
      v ?? "",
      {
        "": "未填",
        ...Object.fromEntries(options.map((x) => [x, phases[x] ?? String(x)])),
        ...(!f.options ? { true: "是", false: "否" } : {}),
      },
      (x) => write(options.find((o) => String(o) === x) ?? ""),
      title,
    );
  }
  const active = result?.inputs === inputs ? result : null;
  function number(path) {
    return path
      .split(".")
      .slice(1)
      .map((i) => Number(i) + 1)
      .join(".");
  }
  function group(path) {
    const g = at(path),
      items = g.children;
    const append = (x) => patch(path, { children: [...items, x] });
    const remove = (j) =>
      patch(path, { children: items.filter((_, n) => n !== j) });
    return (
      <div className="ce-group" key={path}>
        <div className="ce-line">
          <b>{path === "0" ? "根条件组" : "条件组 " + number(path)}</b>
          {select(g.gate, gates, (gate) => patch(path, { gate }), "组内关系")}
          <small>{states[active?.branches?.[path]]}</small>
        </div>
        <div className="ce-line">
          <button disabled={items.length >= 32} onClick={() => append(leaf())}>
            ＋ 新增条件
          </button>
          <button
            disabled={items.length >= 32 || path.split(".").length >= 8}
            onClick={() => append(blank())}
          >
            ＋ 子条件组
          </button>
        </div>
        {items.map(({ field, operator, value }, j) => {
          const child = path + "." + j;
          if (items[j].children)
            return (
              <div key={child} className="ce-nested">
                {group(child)}
                <button onClick={() => remove(j)}>
                  删除子组 {number(child)}
                </button>
              </div>
            );
          const f = fields[field],
            edit = (x) => patch(child, x);
          const ops =
            f?.type === "number"
              ? ["==", "!=", ">", ">=", "<", "<="]
              : ["==", "!="];
          return (
            <div key={j} className="ce-item">
              <Select
                style={{ width: "100%" }}
                showSearch
                disabled={busy}
                aria-label="条件字段"
                placeholder="搜索并选择条件"
                value={field || undefined}
                optionFilterProp="label"
                popupMatchSelectWidth={false}
                options={Object.entries(fields).map(([value, m]) => ({
                  value,
                  label: m.label + (m.unit ? " (" + m.unit + ")" : ""),
                }))}
                onChange={(field) => edit({ field, operator: "==", value: "" })}
              />
              <div className="ce-line">
                {field && (
                  <>
                    {select(
                      operator,
                      Object.fromEntries(ops.map((o) => [o, o])),
                      (operator) => edit({ operator }),
                      "比较符",
                    )}
                    {valueBox(
                      field,
                      value,
                      (value) => edit({ value }),
                      "规则条件值 " + f.label,
                    )}
                    {f.unit}
                  </>
                )}
                <button onClick={() => remove(j)}>删除</button>
              </div>
            </div>
          );
        })}
      </div>
    );
  }
  return (
    <fieldset className="ce" disabled={busy}>
      <div className="ce-line">
        <strong>{name}</strong>
        {same
          ? "版本 #" +
            last.seq +
            " · " +
            { draft: "草稿", enabled: "沙箱启用", withdrawn: "已撤回" }[
              last.payload.status
            ]
          : "未保存"}
        <button
          onClick={() =>
            reset({
              ...seed(info),
              code: "",
              source: "",
              action: "",
              origin: "",
              tree: blank(),
            })
          }
        >
          新建规则
        </button>
        <button onClick={() => reset(seed(info))}>载入模板</button>
        <select
          aria-label="历史版本"
          value=""
          onChange={(e) =>
            reset(
              migrate(
                history.find((h) => String(h.seq) === e.target.value).payload
                  .draft,
              ),
            )
          }
        >
          <option disabled value="">
            打开历史版本
          </option>
          {history

            .slice()
            .reverse()
            .map((h) => (
              <option key={h.seq} value={h.seq}>
                {h.name} #{h.seq} {h.actor}
              </option>
            ))}
        </select>
      </div>
      <p>
        点击画布节点编辑条件。AND 要求全部满足，OR
        要求任一满足。沙箱模板待复核。
      </p>
      <div className="ce-line">
        <button className="ce-primary" onClick={() => run("test")}>
          {busy ? "处理中…" : "编译试算"}
        </button>
        <input
          value={actor}
          placeholder="操作人"
          onChange={(e) => sign(e.target.value)}
        />
        <button onClick={() => run("save")}>保存草稿</button>
        {same && last.payload.status === "draft" && (
          <button onClick={() => run("enabled")}>审核启用</button>
        )}
        {same && last.payload.status === "enabled" && (
          <button onClick={() => run("withdrawn")}>撤回</button>
        )}
      </div>
      {error && <p role="alert">{error}</p>}
      {active && (
        <details>
          <summary>
            条件树 · {states[active.status]}{" "}
            {baseline &&
              d.origin === id &&
              " / 原版 · " + states[baseline.status]}{" "}
            {active.missing_fields.map((k) => fields[k].label).join("、")}　查看
            DRL
          </summary>
          <pre>{active.drl}</pre>
        </details>
      )}
      <div className={"hc-split " + (view === "双栏" ? "both" : "")}>
        {view !== "页面" && (
          <ConditionFlow
            key={
              view +
              JSON.stringify(tree, (k, v) =>
                k === "children" || k === ""
                  ? v
                  : Array.isArray(v) || typeof v === "object"
                    ? v
                    : undefined,
              )
            }
            draft={d}
            fields={fields}
            phases={phases}
            states={states}
            result={active}
            open={open}
          />
        )}
        <Modal
          title="编辑条件"
          open={editing !== null}
          onCancel={() => open(null)}
          footer={null}
          width={680}
        >
          <div className="ce">
            {editing !== null && group(editing)}
            <button className="ce-primary" onClick={() => open(null)}>
              完成
            </button>
          </div>
        </Modal>
        {view !== "画布" && (
          <div>
            <b>条件配置</b>
            {group("0")}
          </div>
        )}
      </div>
      <h4>规则与动作</h4>
      {Object.entries({
        pack: "规则包",
        code: "规则编码",
        action: "命中提示",
        source: "依据",
        target: "动作目标",
      }).map(([k, label]) => (
        <label key={k}>
          {label}
          <input
            value={d[k]}
            onChange={(e) => update({ [k]: e.target.value })}
          />
        </label>
      ))}
      {select(
        d.direction,
        { allow: "允许", avoid: "避免" },
        (direction) => update({ direction }),
        "动作方向",
      )}
      <h4>试算病例 · 独立于规则阈值</h4>
      {keys.map((k) => (
        <label key={k}>
          {fields[k].label} {fields[k].unit}
          {k === "scd_risk_percent"
            ? "由下列病例值计算"
            : valueBox(
                k,
                inputs[k],
                (x) => change({ ...inputs, [k]: x === "" ? undefined : x }),
                "病例 " + fields[k].label,
              )}
        </label>
      ))}
      <button className="ce-primary" onClick={() => run("test")}>
        编译试算
      </button>{" "}
      {states[active?.status]}
    </fieldset>
  );
}
