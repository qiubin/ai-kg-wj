import ConditionEditor from "./ConditionEditor";
import React, { useEffect, useState } from "react";
import { Button, InputNumber, Select, Tag, Alert } from "antd";
import "./clinical.css";
import ClinicalCanvas from "./ClinicalCanvas";

const { drl, helper, artifact } = __HCM_SOURCE__;
const states = {
  HIT: "命中",
  NO_MATCH: "未命中",
  NOT_APPLICABLE: "不适用",
  INSUFFICIENT_DATA: "资料不足",
};
const phases = {
  male: "男",
  female: "女",
  none: "未使用",
  maintenance: "维持期",
  initiating: "拟启用",
  initiation_phase_12w: "起始 12 周",
};
const sample = {
  age_years: 42,
  confirmed_hcm: true,
  resting_lvotg_mmhg: 105,
  hypotension_or_resting_severe_dyspnea: true,
  active_verapamil_order: true,
};
async function request(path, inputs) {
  const res = await fetch(
    "/api/knowledge/" + path,
    inputs
      ? {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ inputs }),
        }
      : {},
  );
  if (!res.ok)
    throw Error(
      res.status === 422 ? "请检查输入范围和单位" : "无法获取规则或执行结果",
    );
  return res.json();
}
export default function ClinicalRules() {
  const [editing, edit] = useState(true);
  const [view, layout] = useState("双栏"),
    [selected, select] = useState("");
  function jump(k) {
    tab("条件与试算");
    select(k);
    if (view === "画布") layout("双栏");
    requestAnimationFrame(() => {
      const label = document.getElementById("hc-" + k);
      label?.scrollIntoView({ block: "nearest" });
      label?.querySelector("input")?.focus();
    });
  }
  const [data, setData] = useState(),
    [error, setError] = useState(""),
    [id, choose] = useState("HCM-G12");
  const [inputs, change] = useState(sample),
    [run, update] = useState(),
    [mode, tab] = useState("条件与试算");
  useEffect(() => {
    request("hcm-lab/golden-rules")
      .then(setData)
      .catch((e) => setError(e.message));
  }, []);
  useEffect(() => {
    let active = true;
    setError("");
    update(null);
    const timer = setTimeout(
      () =>
        request("clinical-lab/simulate", inputs)
          .then((v) => {
            if (active) update(v);
          })
          .catch((e) => {
            if (active) setError(e.message);
          }),
      180,
    );
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [inputs]);
  if (!data)
    return <div style={{ padding: 24 }}>{error || "正在读取 HCM 规则…"}</div>;
  const s = data.rules.find((r) => r.id === id),
    result = run?.results.find((r) => r.rule_id === id);
  const start = drl.indexOf('rule "' + id + '"'),
    code = drl.slice(start, drl.indexOf("\nend", start) + 4);
  const verified = run?.artifact === artifact && start >= 0;
  return (
    <div className="hc-view">
      <aside>
        <h3>肥厚型心肌病 · {data.rules.length}</h3>
        {data.rules.map((r) => (
          <button
            key={r.id}
            title={r.title}
            aria-pressed={id === r.id}
            onClick={() => {
              choose(r.id);
              select("");
            }}
          >
            <b>{r.id.slice(4)}</b> {r.title}
          </button>
        ))}
      </aside>
      <main>
        <div className="hc-line">
          <strong>
            {id}　{s.module_label}
          </strong>
          <Tag color={s.published ? "green" : "orange"}>
            {s.published ? "已发布" : "未发布 · 沙箱"}
          </Tag>
        </div>
        <h2>{s.title}</h2>
        <div className="hc-line">
          <span>原版 {s.version.slice(0, 10)}</span>
          <span>
            {verified
              ? "Drools · 源码版本一致 " + artifact.slice(0, 10)
              : "源码版本待核对"}
          </span>
        </div>
        <div className="hc-switch" style={{ flexWrap: "wrap" }}>
          <Button
            type={editing ? "primary" : "default"}
            onClick={() => edit(true)}
          >
            配置规则
          </Button>
          <Button
            style={{ marginRight: "auto" }}
            type={!editing ? "primary" : "default"}
            onClick={() => edit(false)}
          >
            原版试算
          </Button>
          {["双栏", "画布", "页面"].map((v) => (
            <Button
              key={v}
              type={view === v ? "primary" : "default"}
              onClick={() => layout(v)}
            >
              {v}
            </Button>
          ))}
        </div>
        <div hidden={!editing}>
          <ConditionEditor
            key={id}
            rule={s}
            baseline={result}
            inputs={inputs}
            change={change}
            view={view}
            states={states}
            phases={phases}
          />
        </div>
        {!editing && (
          <div className={"hc-split " + (view === "双栏" ? "both" : "")}>
            {view !== "页面" && (
              <ClinicalCanvas
                key={id}
                rule={s}
                fields={data.input_fields}
                inputs={inputs}
                result={result}
                states={states}
                phases={phases}
                selected={selected}
                jump={jump}
              />
            )}
            {view !== "画布" && (
              <div className="hc-detail">
                <div className="hc-tabs">
                  {["条件与试算", "DRL 源码", "Java 辅助类", "指南证据"].map(
                    (m) => (
                      <Button
                        key={m}
                        type={mode === m ? "primary" : "default"}
                        onClick={() => tab(m)}
                      >
                        {m}
                      </Button>
                    ),
                  )}
                </div>
                {error && <Alert type="error" message={error} />}
                {mode === "条件与试算" ? (
                  <>
                    <section>
                      <b>适用人群</b>
                      <p>{s.population}</p>
                      <b>判断条件</b>
                      <p>{s.logic_summary}</p>
                    </section>
                    <div className="hc-line">
                      <b>合成病例 · 修改字段自动执行</b>
                      <Button
                        size="small"
                        onClick={() => {
                          update(null);
                          change({});
                        }}
                      >
                        清空
                      </Button>
                      <Button
                        size="small"
                        onClick={() => {
                          if (inputs !== sample) update(null);
                          change(sample);
                          choose("HCM-G12");
                        }}
                      >
                        恢复 G12 输入
                      </Button>
                    </div>
                    <div className="hc-fields">
                      {s.required_inputs.map((k) => {
                        const f = data.input_fields[k],
                          props = {
                            value: inputs[k],
                            placeholder: "未记录",
                            style: { width: "100%" },
                            "aria-label": f.label,
                            onChange: (v) => {
                              update(null);
                              change({ ...inputs, [k]: v ?? undefined });
                            },
                          };
                        return (
                          <label
                            key={k}
                            id={"hc-" + k}
                            onFocus={() => select(k)}
                            className={selected === k ? "focused" : ""}
                          >
                            {f.label} {f.unit}
                            {f.type === "number" ? (
                              <InputNumber {...props} />
                            ) : (
                              <Select
                                {...props}
                                allowClear
                                options={(f.options || [true, false]).map(
                                  (v) => ({
                                    value: v,
                                    label: phases[v] || (v ? "是" : "否"),
                                  }),
                                )}
                              />
                            )}
                          </label>
                        );
                      })}
                    </div>
                    <section className="hc-result">
                      {result ? (
                        <>
                          <strong>
                            {run.engine}　{states[result.status]}
                          </strong>
                          <p>{result.summary}</p>
                          {result.missing_labels.join("、")}
                          {result.triggered_factors.join(" · ")}
                        </>
                      ) : error ? (
                        "无判定"
                      ) : (
                        "执行中…"
                      )}
                    </section>
                  </>
                ) : mode === "指南证据" ? (
                  <section>
                    {s.bound_quotes.length
                      ? s.bound_quotes.map((q, i) => (
                          <p key={i}>
                            第 {q.page_no ?? "待核"} 页　{q.quote}
                          </p>
                        ))
                      : "未绑定指南原文"}
                    <p>审核阻断项 {s.blockers.length}</p>
                  </section>
                ) : verified ? (
                  <pre>{mode === "DRL 源码" ? code : helper}</pre>
                ) : (
                  <p>未确认源码与运行版本一致，请检查服务。</p>
                )}
              </div>
            )}
          </div>
        )}
      </main>
    </div>
  );
}
