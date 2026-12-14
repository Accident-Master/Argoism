import React, {useState} from "react";

export function StataAnalysis({input, dictionary, run, api, act, busy, Field, openRun}) {
  const [outcome, setOutcome] = useState("");
  const [predictor, setPredictor] = useState("");
  const [cluster, setCluster] = useState("");
  const [mode, setMode] = useState("exploration");
  const [preview, setPreview] = useState(null);
  const allowed = input.selector.columns;
  const numeric = dictionary.columns.filter(c => ["integer","decimal","float"].includes(c.physical_type) &&
    allowed.includes(c.physical_name));
  const exploration = mode === "formal" && run?.mode === "exploration" && run?.state === "succeeded" &&
    run?.stata_lock && run.input_locks[0].grant_id === input.grant_id && run.stata_lock.fields.outcome === outcome &&
    run.stata_lock.fields.predictor === predictor && run.stata_lock.fields.cluster === cluster;
  const {principal_id, ...scope} = input;
  const body = {...scope, template:"ols_cluster_v1", mode, outcome, predictor, cluster,
    ...(exploration ? {exploration_run_id:run.run_id} : {})};

  const select = (label, value, update, choices) => <select aria-label={label} value={value} disabled={busy} onChange={e=>{
    update(e.target.value); setPreview(null);
  }}><option value="">请选择</option>{choices.map(name => <option key={name}>{name}</option>)}</select>;

  return <section className="panel" aria-label="Stata 受控回归">
    <h2>Stata 受控回归</h2>
    <p>使用当前计算授权 · 带截距的单解释变量 OLS · 聚类标准误</p>
    <div className="grid">
      <Field label="因变量">{select("因变量", outcome, setOutcome, numeric.map(c=>c.physical_name))}</Field>
      <Field label="解释变量">{select("解释变量", predictor, setPredictor, numeric.map(c=>c.physical_name))}</Field>
      <Field label="聚类字段">{select("聚类字段", cluster, setCluster, allowed)}</Field>
      <Field label="Stata 运行模式"><select aria-label="Stata 运行模式" value={mode} disabled={busy} onChange={e=>{
        setMode(e.target.value); setPreview(null);
      }}><option value="exploration">探索运行</option><option value="formal">正式重跑</option></select></Field>
    </div>
    <button disabled={busy || !outcome || !predictor || !cluster || outcome === predictor} onClick={()=>act(async()=>{
      const summary = await api("/stata/preview", body);
      setPreview({summary, body, key:crypto.randomUUID()});
    }, "Stata 预览已就绪")}>预览 Stata do-file</button>
    {preview && <>
      <StataLocks lock={preview.summary.data} environment={preview.summary.environment_lock}/>
      <details open><summary>实际 do-file</summary><pre data-testid="stata-do-file">{preview.summary.do_file}</pre></details>
      <button className="primary" disabled={busy} onClick={()=>act(async()=>{
        const value = await api("/stata/runs", {...preview.body, expected_preview_hash:preview.summary.preview_hash}, "POST", preview.key);
        await openRun(value.run_id); setPreview(null);
      }, preview.body.mode === "formal" ? "Stata 正式重跑待 Owner 确认" : "Stata 探索已提交")}>
        {preview.body.mode === "formal" ? "提交 Stata 正式重跑" : "提交 Stata 探索"}
      </button>
    </>}
  </section>;
}

export function StataLocks({lock, environment}) {
  return <dl aria-label="Stata 冻结摘要">
    <dt>数据与样本</dt><dd>V{lock.snapshot_version} · {lock.input_rows} 行 · 原件 <code>{lock.source_sha256}</code>
      <br/>实际 Stata 输入 <code>{lock.prepared_sha256}</code><br/>样本键 <code>{lock.eligible_sample_keys_sha256}</code></dd>
    <dt>回归变量</dt><dd>因变量 {lock.fields.outcome} · 解释变量 {lock.fields.predictor} · 聚类 {lock.fields.cluster}</dd>
    <dt>代码</dt><dd>do-file <code>{environment.template_sha256}</code>{lock.commit_id && <> · Git <code>{lock.commit_id}</code></>}</dd>
    <dt>环境</dt><dd>Stata/{environment.edition} {environment.version} · 超时 {environment.timeout_seconds} 秒 · 可执行文件 <code>{environment.binary_sha256}</code></dd>
    {lock.exploration_run_id && <><dt>关联探索</dt><dd><code>{lock.exploration_run_id}</code></dd></>}
    {lock.source_refs.map(source => <React.Fragment key={source.source_id}>
      <dt>来源</dt><dd>{source.rights_note}</dd></React.Fragment>)}
  </dl>;
}

export function StataResult({result}) {
  const unit = result.units?.outcome;
  return <section aria-label="Stata 回归结果" data-testid="stata-result">
    <h3>Stata 回归结果</h3>
    <p>{result.observations} 项观测 · {result.clusters} 簇 · 排除 {result.excluded} 行{unit && ` · 因变量单位 ${unit}`}</p>
    <table><thead><tr><th>参数</th><th>系数</th><th>聚类标准误</th><th>p 值</th></tr></thead>
      <tbody>{result.terms.map(term=><tr key={term.name}><td>{term.name}</td><td>{term.coefficient}</td>
        <td>{term.std_error}</td><td>{term.p_value ?? "—"}</td></tr>)}</tbody></table>
    <p>实际样本键 SHA-256 <code>{result.sample_keys_sha256}</code></p>
  </section>;
}
