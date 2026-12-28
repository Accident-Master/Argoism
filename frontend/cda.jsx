import React, {useState} from "react";

const labels = {
  exact:"完全一致", within_tolerance:"容差内", outside_tolerance:"超限", authority_missing:"权威缺失",
  external_missing:"外部缺失", both_missing:"两侧缺失", authority_only:"权威独有", external_only:"外部独有",
  nominal_vs_real:"名义与实际口径不同", resident_vs_registered:"常住与户籍口径不同",
  missing_definition:"字典缺少定义", definition_mismatch:"定义不同", unit_mismatch:"单位不可换算",
  non_numeric_measure:"字段不是数值", integer_policy_year_required:"政策年份须为同单位整数",
};

const fields = ({authority_field, external_field}) => ({authority_field, external_field});
const byField = (rows, name) => rows.filter(row => row.authority_field === name);
const names = rows => [...new Set(rows.map(row => row.authority_field))];
const initialChoices = rows => Object.fromEntries(names(rows).map(name => {
  const choices = byField(rows, name).filter(row => row.eligible !== false);
  return [name, choices.length === 1 ? choices[0].external_field : ""];
}));

export function CDA({api, act, busy, Field, openCandidate, openRun}) {
  const [assets, setAssets] = useState([]);
  const [assetQuery, setAssetQuery] = useState("");
  const [versions, setVersions] = useState({});
  const [selection, setSelection] = useState({authority_snapshot_id:"", external_snapshot_id:""});
  const [scope, setScope] = useState(null);
  const [proposal, setProposal] = useState(null);
  const [selectedKeys, setSelectedKeys] = useState({});
  const [selectedMeasures, setSelectedMeasures] = useState({});
  const [tolerance, setTolerance] = useState({absolute:"0", relative:"0.005", near_zero:"0.000001"});
  const [reason, setReason] = useState("");
  const [enabledRecipe, setEnabledRecipe] = useState(true);
  const [recipe, setRecipe] = useState({numerator:"gdp",denominator:"population",city:"C01",from_year:2020,to_year:2021});
  const [alignment, setAlignment] = useState(null);
  const [report, setReport] = useState(null);
  const [measure, setMeasure] = useState("gdp");
  const [chosen, setChosen] = useState({});
  const [changeReason, setChangeReason] = useState("");
  const [head, setHead] = useState(null);

  async function findAssets() {
    const matches = new Map();
    let cursor = 0;
    do {
      const result = await api("/datasets?" + new URLSearchParams({query:assetQuery,cursor}));
      for (const row of result.matches) if (row.asset_type === "csv") matches.set(row.dataset_id,row);
      cursor = result.next_cursor;
    } while (cursor !== null && matches.size < 50);
    setAssets([...matches.values()]);
  }

  async function chooseAsset(role, datasetId) {
    const history = datasetId ? await api("/datasets/" + datasetId + "/versions") : null;
    setVersions(current=>({...current,[role]:{id:datasetId, items:history?.versions || []}}));
    choose(role, history?.head_snapshot_id || "");
  }

  function choose(role, id) {
    setSelection({...selection,[role]:id});
    setProposal(null);
    setAlignment(null);
    setReport(null);
    setChosen({});
    setHead(null);
  }

  async function suggest() {
    const full = await api("/cda/access", selection);
    const {session_id,authority_grant_id,external_grant_id} = full;
    setScope({session_id,authority_grant_id,external_grant_id});
    const suggested = await api("/cda/suggest", full);
    setProposal(suggested);
    setSelectedKeys(initialChoices(suggested.keys));
    setSelectedMeasures(initialChoices(suggested.measures));
    setAlignment(null);
    setReport(null);
    setChosen({});
    setHead(null);
  }

  function chooseMapping(rows, mapping) {
    return Object.entries(mapping).filter(([, value]) => value).map(([name,value]) =>
      byField(rows,name).find(row => row.external_field === value));
  }
  const chosenMeasures = proposal ? chooseMapping(proposal.measures, selectedMeasures) : [];
  const availableRecipe = unit => chosenMeasures.filter(row => row.authority_unit === unit);
  const path = alignment ? "/cda/alignments/" + alignment.alignment_id : "";

  async function readReport(identifier=alignment.alignment_id) {
    const query = new URLSearchParams(scope).toString();
    const observed = await api("/cda/alignments/" + identifier + "/report?" + query);
    if(report?.report_hash!==observed.report_hash)setChosen({});
    setReport(observed);
    setMeasure(current => current in observed.summary ? current : Object.keys(observed.summary)[0]);
    return observed;
  }

  async function confirm() {
    const saved = await api("/cda/alignments", {...selection,...scope,
      keys:chooseMapping(proposal.keys, selectedKeys).map(fields),
      measures:chosenMeasures.map(row=>({...fields(row),policy:row.policy,tolerance})),
      reason, analysis:enabledRecipe ? {
        ...recipe, numerator:availableRecipe("亿元").some(row=>row.authority_field===recipe.numerator)
          ? recipe.numerator : availableRecipe("亿元")[0]?.authority_field,
        denominator:availableRecipe("万人").some(row=>row.authority_field===recipe.denominator)
          ? recipe.denominator : availableRecipe("万人")[0]?.authority_field,
      } : null});
    setReport(null);setAlignment(saved);
    setHead(null);
    setChosen({});
    await readReport(saved.alignment_id);
  }

  async function exportReport() {
    const latest = await readReport();
    const url = URL.createObjectURL(new Blob([JSON.stringify(latest,null,2)+"\n"], {type:"application/json"}));
    const link = document.createElement("a");
    link.href = url; link.download = "cda-difference.json"; link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  const picks=Object.entries(chosen).filter(([,entry])=>entry);
  const outside=picks.filter(([,e])=>e.state!=="external_only"&&e.measure!==measure);
  async function adopt() {
    if(outside.length&&!window.confirm("还包含 "+outside.length+" 项其他指标补缺，请核对所选清单。继续提交全部已选项？"))return;
    const entries = Object.values(chosen).filter(Boolean);
    const result = await api(path + "/changes", {...scope, expected_report_hash:report.report_hash, reason:changeReason,
      fill:entries.filter(entry=>entry.state==="authority_missing").map(({key,measure})=>({key,measure})),
      add:entries.filter(entry=>entry.state==="external_only").map(entry=>entry.key)});
    await openCandidate(result.candidate_id);
  }

  async function loadHead() {
    const current = await api("/datasets/" + alignment.authority.dataset_id + "/versions");
    setHead(current.versions.find(item=>item.snapshot_id === current.head_snapshot_id));
  }

  async function run(mode, snapshotId) {
    const result = await api(path + "/runs", {...scope, expected_report_hash:report.report_hash,
      mode, expected_snapshot_id:snapshotId});
    await openRun(result.run_id);
  }

  return <>
    <section className="panel">
      <h2>选择比较版本</h2>
      <div className="inline"><Field label="搜索 CDA 资产"><input value={assetQuery} onChange={e=>setAssetQuery(e.target.value)}/></Field>
      <button disabled={busy} onClick={()=>act(findAssets,"快照列表已载入")}>查找已发布快照</button></div>
      <div className="grid">
        {Object.entries({authority_snapshot_id:"权威快照",external_snapshot_id:"外部快照"}).map(([role,label])=>
          <div key={role}>
            <Field label={label.replace("快照","资产")}><select aria-label={label.replace("快照","资产")} value={versions[role]?.id || ""}
              disabled={busy} onChange={e=>act(()=>chooseAsset(role,e.target.value),"历史版本已载入")}>
              <option value="">请选择</option>{assets.map(asset=><option value={asset.dataset_id} key={asset.dataset_id}>{asset.name}</option>)}
            </select></Field>
            <Field label={label}><select aria-label={label} disabled={busy} value={selection[role]} onChange={e=>choose(role,e.target.value)}>
              <option value="">请选择</option>
              {versions[role]?.items.map(item=><option value={item.snapshot_id} key={item.snapshot_id}>V{item.version}</option>)}
            </select></Field>
          </div>)}
      </div>
      <button disabled={busy || !selection.authority_snapshot_id || !selection.external_snapshot_id ||
        selection.authority_snapshot_id===selection.external_snapshot_id}
        onClick={()=>act(suggest,"已生成映射候选")}>授予两侧读取并提议映射</button>
    </section>
    {proposal && <section className="panel">
      <h2>确认口径、单位和容差</h2>
      <p>权威 V{proposal.authority.version}，{proposal.authority.visible_rows} 行。外部 V{proposal.external.version}，{proposal.external.visible_rows} 行。</p>
      <div className="grid">{names(proposal.keys).map(name=>
        <Field key={name} label={name + " 对应主键"}><select aria-label={name + " 对应主键"} value={selectedKeys[name]}
          onChange={e=>setSelectedKeys({...selectedKeys,[name]:e.target.value})}><option value="">请选择</option>
          {byField(proposal.keys,name).map(row=><option key={row.external_field}>{row.external_field}</option>)}
        </select></Field>)}</div>
      <div className="grid">{names(proposal.measures).map(name=>
        <Field key={name} label={name + " 对应指标"}><select aria-label={name + " 对应指标"} value={selectedMeasures[name]}
          onChange={e=>setSelectedMeasures({...selectedMeasures,[name]:e.target.value})}><option value="">不比较</option>
          {byField(proposal.measures,name).map(row=><option key={row.external_field} value={row.external_field} disabled={!row.eligible}>
            {row.external_field} {row.eligible ? "" : labels[row.reason] || row.reason}
          </option>)}
        </select></Field>)}</div>
      <table><thead><tr><th>权威字段及定义</th><th>外部字段及定义</th><th>依据</th></tr></thead><tbody>
        {proposal.measures.map(row=><tr key={row.authority_field + "/" + row.external_field}>
          <td>{row.authority_field}（{row.authority_unit}）<br/>{row.authority_definition}</td>
          <td>{row.external_field}（{row.external_unit}）<br/>{row.external_definition}</td>
          <td>{row.eligible ? `按${row.basis==="shared_alias" ? "共享别名" : "字段名"}匹配，外部值 × ${row.factor}` : labels[row.reason] || row.reason}
            {row.policy==="integer_exact" && row.eligible ? "，整数严格相等" : ""}</td></tr>)}
      </tbody></table>
      <div className="grid">{Object.entries({absolute:"绝对容差",relative:"相对容差",near_zero:"近零阈值"}).map(([key,label])=>
        <Field key={key} label={label}><input value={tolerance[key]} onChange={e=>setTolerance({...tolerance,[key]:e.target.value})}/></Field>)}</div>
      <label className="toggle"><input type="checkbox" checked={enabledRecipe} onChange={e=>setEnabledRecipe(e.target.checked)}/>锁定人均 GDP 分析定义</label>
      {enabledRecipe && <div className="grid">
        {Object.entries({numerator:["GDP 指标","亿元"],denominator:["人口指标","万人"]}).map(([name,[label,unit]])=>
          <Field key={name} label={label}><select aria-label={label} value={availableRecipe(unit).some(row=>row.authority_field===recipe[name]) ?
            recipe[name] : availableRecipe(unit)[0]?.authority_field || ""} onChange={e=>setRecipe({...recipe,[name]:e.target.value})}>
            {availableRecipe(unit).map(row=><option key={row.authority_field}>{row.authority_field}</option>)}
          </select></Field>)}
        {Object.entries({city:"分析城市",from_year:"起始年份",to_year:"结束年份"}).map(([key,label])=>
          <Field key={key} label={label}><input type={key==="city" ? "text" : "number"} value={recipe[key]}
            onChange={e=>setRecipe({...recipe,[key]:key==="city" ? e.target.value : Number(e.target.value)})}/></Field>)}
      </div>}
      <Field label="确认依据"><input value={reason} onChange={e=>setReason(e.target.value)}/></Field>
      <button className="primary" disabled={busy || !reason.trim() || !chosenMeasures.length ||
        !Object.values(selectedKeys).length || Object.values(selectedKeys).some(value=>!value) ||
        (enabledRecipe && (!availableRecipe("亿元").length || !availableRecipe("万人").length))}
        onClick={()=>act(confirm,"映射已确认，差异报告已生成")}>Owner 确认映射并比较</button>
    </section>}
    {report && <section className="panel">
      <h2>逐键差异</h2>
      <p>报告 SHA-256 <code>{report.report_hash}</code></p>
      <div className="actions">
        <button disabled={busy} onClick={()=>act(exportReport,"差异报告已导出")}>导出差异报告</button>
        <Field label="比较指标"><select aria-label="比较指标" value={measure} onChange={e=>setMeasure(e.target.value)}>
          {Object.keys(report.summary).map(name=><option key={name}>{name}</option>)}</select></Field>
      </div>
      {report.summary[measure] && <p data-testid="cda-summary">共同有效 {report.summary[measure].joint_valid}
        {" / "}权威有效 {report.summary[measure].authority_valid}，共同键 {report.summary[measure].common_keys}。
        完全一致 {report.summary[measure].exact}，容差内 {report.summary[measure].within_tolerance}，超限 {report.summary[measure].outside_tolerance}，
        权威缺失 {report.summary[measure].authority_missing}，外部独有 {report.summary[measure].external_only}。
        最大相对偏差 {report.summary[measure].max_relative_difference == null ? "未定义" :
          new Intl.NumberFormat("zh-CN",{style:"percent",maximumSignificantDigits:4}).format(Number(report.summary[measure].max_relative_difference))}。</p>}
      <table><thead><tr><th>主键</th><th>权威值</th><th>外部原值</th><th>换算值</th><th>状态</th><th>选为候选</th></tr></thead><tbody>
        {report.rows.filter(row=>row.measure===measure).map(row=>{
          const key = JSON.stringify(row.key);
          const textKey = Object.values(row.key).join(" / ");
          const selectionKey = JSON.stringify([row.key, row.state==="external_only" ? null : row.measure]);
          return <tr key={key}><td>{textKey}</td><td>{row.authority ?? "—"}</td><td>{row.external ?? "—"}</td>
            <td>{row.converted_external ?? "—"}</td><td>{labels[row.state]}</td><td>
              {["authority_missing","external_only"].includes(row.state) && row.converted_external !== null &&
                <input className="cda-select" type="checkbox"
                  aria-label={(row.state==="external_only" ? "新增观测 " : "补缺 " + row.measure + " ") + textKey}
                  checked={Boolean(chosen[selectionKey])}
                  onChange={e=>setChosen({...chosen,[selectionKey]:e.target.checked ?
                    {key:row.key,measure:row.measure,state:row.state}:null})}/>}
            </td></tr>;
        })}
      </tbody></table>
      {picks.length>0&&<div className="picks"><b>已选 {picks.length} 项 · 当前筛选外 {outside.length} 项</b>
        {picks.map(([id,e])=><button key={id} onClick={()=>setChosen(old=>({...old,[id]:null}))}>
          移除 {e.state==="external_only"?"整行新增":e.measure+" 补缺"} {Object.values(e.key).join(" / ")}</button>)}
      </div>}
      <Field label="修订理由"><input value={changeReason} onChange={e=>setChangeReason(e.target.value)}/></Field>
      <button disabled={busy || !changeReason.trim() || !Object.values(chosen).some(Boolean)}
        onClick={()=>act(adopt,"已生成候选，等待 Owner 确认")}>生成反向 Data PR</button>
    </section>}
    {report && alignment.analysis && <section className="panel">
      <h2>按同一分析定义运行</h2>
      <p>{alignment.analysis.city} 的 {alignment.analysis.from_year} 到 {alignment.analysis.to_year} 年人均 GDP 变化</p>
      <div className="actions">
        <button disabled={busy} onClick={()=>act(()=>run("exploration",alignment.external.snapshot_id),"探索计算已提交")}>提交外部探索</button>
        <button disabled={busy} onClick={()=>act(loadHead,"已读取当前权威版本")}>读取当前权威版本</button>
        {head && <button disabled={busy} onClick={()=>act(()=>run("formal",head.snapshot_id),"权威正式重跑待确认")}>
          提交权威 V{head.version} 正式重跑</button>}
      </div>
    </section>}
  </>;
}
