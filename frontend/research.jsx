import React, {useState} from "react";
import "./research.css";

const panel = {kind:"panel",entity:["city_id"],wave:"year"};
const cross = {kind:"cross_section",entity:["city_id"]};
const repeated = {kind:"repeated_cross_section",entity:["sample_id"],wave:"wave"};
const pseudo = {kind:"pseudo_panel",entity:["cohort"],wave:"wave"};
const templates = {
  master: {
    sources:{main:{structure:panel},cities:{structure:cross}},
    recipe:{inputs:["main","cities"],primary:"main",output_structure:panel,steps:[
      {op:"join",source:"cities",left:["city_id"],right:["city_id"],how:"left",cardinality:"m:1",columns:{group_flag:"group_flag"}},
      {op:"ratio",field:"gdp",denominator:"population",from_unit:"亿元",denominator_unit:"万人",unit:"元/人",factor:"10000",scale:2,output:"gdp_pc"},
      {op:"lag_year",field:"gdp",entity:["city_id"],year:"year",output:"lag_gdp"},
    ]},
  },
  cohorts: {
    sources:{survey:{structure:repeated}},
    recipe:{inputs:["survey"],primary:"survey",output_structure:pseudo,steps:[
      {op:"weighted",cohort:"cohort",wave:"wave",value:"value",cell_weight_col:"weight",output:"weighted_mean",scale:2},
    ]},
  },
};

const pretty = value => JSON.stringify(value,null,2);
const path = value => encodeURIComponent(value.trim());

const impactNames = {affected:"涉及取值或样本",unknown:"依赖未知，待复核",
  mention_only:"仅在说明中提及",unaffected:"未使用变更字段"};

export function ImpactSummary({report}) {
  if (!report) return null;
  const outputs = new Set(report.paths.map(edge=>edge.field));
  return <section aria-label="下游影响">
    <p>{outputs.size>0 && "下游字段 "+[...outputs].join("、")+" · "}相关视图 {report.views.length} 份</p>
    {report.runs.length > 0 && <table><thead><tr><th>运行 ID</th><th>影响</th><th>依据</th></tr></thead>
      <tbody>{report.runs.map(run=><tr key={run.run_id}>
        <td><code>{run.run_id}</code></td><td>{impactNames[run.impact]}</td>
        <td>{run.inputs.map(input=>[
          input.basis==="declared" ? "用户声明" : input.basis==="stata_template" ? "Stata 模板" : "未声明",
          input.values.length>0 && "取值 "+input.values.join("、"),
          input.sample.length>0 && "样本 "+input.sample.join("、"),
          input.mentions.length>0 && "提及 "+input.mentions.join("、"),
          run.impact==="unknown" && input.selected.length>0 && "选中列 "+input.selected.join("、"),
        ].filter(Boolean).join(" · ")).join(" / ")}</td>
      </tr>)}</tbody></table>}
    <details><summary>传播路径与视图摘要</summary><pre>{pretty({paths:report.paths,views:report.views})}</pre></details>
  </section>;
}

function ChangedFields({fields}) {
  if (!fields.length) return <p>未发现业务值或定义变化</p>;
  return <ul>{fields.map(item=><li key={item.field}>{item.field} {[
    item.sample_changed && "样本键变化",item.values_changed && "业务值变化",
    item.definition_changed && "定义变化",item.renamed && "改名",
    "old_unit" in item && (item.old_unit || "无单位")+" → "+(item.new_unit || "无单位"),
  ].filter(Boolean).join(" · ")}</li>)}</ul>;
}

function CandidateImpact({report}) {
  if (!report) return null;
  return <section data-testid="candidate-impact" aria-label="主库发布前影响">
    <h3>主库发布前影响</h3>
    {!report.before ? <p>首次建库，暂无下游视图与运行。</p> : <>
      <p>预演基线 <code>{report.before}</code></p>
      <ChangedFields fields={report.fields}/>
      {report.views.length>0 && <ul>{report.views.map((view,i)=>
        <li key={i}>视图 <code>{view.view_ref}</code> · {view.row_count} 行 · {view.fields.join("、")}</li>)}</ul>}
      <ImpactSummary report={report}/>
      {!report.runs.length && <p>预演时未发现涉及变更的运行。</p>}
    </>}
  </section>;
}

function OutputSample({review}) {
  if (!review.sample?.length) return null;
  const columns = Object.keys(review.sample[0]);
  const pseudo = review.request.recipe.output_structure.kind === "pseudo_panel";
  return <details open>
    <summary>构造结果预览 · 共 {review.lock.rows} 行，展示前 {review.sample.length} 行</summary>
    {pseudo && <p>各波次独立抽样，同一编号可能对应不同受访者。群组均值只能用于比较群组变化。</p>}
    <div className="research-scroll"><table aria-label="构造结果样本">
      <thead><tr>{columns.map(name=><th scope="col" key={name}>{name}</th>)}</tr></thead>
      <tbody>{review.sample.map((row,index)=><tr key={index}>
        {columns.map(name=><td key={name}>{row[name]===null?"缺失":row[name]===""?"空字符串":String(row[name])}</td>)}
      </tr>)}</tbody>
    </table></div>
    <details><summary>执行步骤、排除与缺失明细</summary><pre>{pretty(review.report)}</pre></details>
  </details>;
}

function Review({Field,review,busy,act,api,onPublish}) {
  const [acceptLoss,setAcceptLoss] = useState(false);
  const [reason,setReason] = useState("");
  if (!review.bound_hash) return null;
  return <>
    <OutputSample review={review}/>
    <details open><summary>联接匹配与损失</summary>
      {review.report.joins.length ? <table><thead><tr>
        <th>步骤</th><th>匹配</th><th>左独有</th><th>右独有</th><th>输出</th>
      </tr></thead><tbody>{review.report.joins.map((join,index)=><tr key={index}>
        <td>{join.step}</td><td>{join.left_matched}</td><td>{join.left_only}</td><td>{join.right_only}</td><td>{join.output_rows}</td>
      </tr>)}</tbody></table> : <p>无联接步骤</p>}
      {review.report.joins.some(join=>join.left_only||join.right_only) &&
        <Field label="已审阅并接受匹配损失"><input type="checkbox" checked={acceptLoss} onChange={e=>setAcceptLoss(e.target.checked)}/></Field>}
    </details>
    <details open><summary>逐键差异</summary>
      <p>新增 {review.diff.added.length} 行，删除 {review.diff.removed.length} 行，改变 {review.diff.cells.length} 个单元格</p>
      <pre data-testid="research-diff">{pretty(review.diff)}</pre>
    </details>
    <details><summary>冻结脚本、输入、环境与输出摘要</summary>
      <pre>{pretty({script:JSON.parse(review.script),lock:review.lock,confirmation:review.bound_hash})}</pre>
    </details>
    <CandidateImpact report={review.research_impact}/>
    {review.state === "validated" && <>
      <Field label="发布说明"><input value={reason} onChange={e=>setReason(e.target.value)}/></Field>
      <button className="primary" disabled={busy||!reason.trim()} onClick={()=>act(async()=>{
        const published=await api("/changes/"+path(review.candidate_id)+"/confirm",{
          expected_base:review.base_snapshot_id,expected_hash:review.bound_hash,accept_loss:acceptLoss,reason:reason.trim(),
        });
        await onPublish(published);
      },"研究主库已发布")}>Owner 确认发布主库</button>
    </>}
  </>;
}

function Trace({Field,api,act,busy,snapshot,setSnapshot,openAnalysis,beginRebuild}) {
  const [field,setField]=useState("");
  const [after,setAfter]=useState("");
  const [trace,setTrace]=useState(null);
  const [impact,setImpact]=useState(null);
  const [lock,setLock]=useState(null);
  return <section className="panel research" aria-label="变量血缘与重新分析">
    <h2>变量血缘与重新分析</h2>
    <Field label="查询快照 ID"><input value={snapshot} onChange={e=>{setSnapshot(e.target.value);setTrace(null);setImpact(null);setLock(null);}}/></Field>
    <Field label="字段名"><input value={field} onChange={e=>setField(e.target.value)}/></Field>
    <div className="actions">
      <button disabled={busy||!snapshot.trim()||!field.trim()} onClick={()=>act(async()=>setTrace(await api(
        "/research/snapshots/"+path(snapshot)+"/fields/"+path(field)+"/lineage")),"已读取变量血缘")}>查询变量血缘</button>
      <button disabled={busy||!snapshot.trim()} onClick={()=>act(()=>openAnalysis(snapshot.trim()),"已打开分析会话")}>使用此主库创建分析会话</button>
      <button disabled={busy||!snapshot.trim()} onClick={()=>act(async()=>setLock(await api(
        "/research/snapshots/"+path(snapshot)+"/reconstruct",{})),"已重建原锁结果")}>按原锁重建</button>
    </div>
    {trace && <>
      <p>变量 ID <code>{trace.field.variable_id}</code> · 修订 {trace.field.revision}</p>
      <table><thead><tr><th>方向</th><th>快照</th><th>字段</th><th>用途</th></tr></thead><tbody>
        {[...trace.upstream.map(row=>["上游",row.source_snapshot_id,row.source_field,row.role]),
          ...trace.downstream.map(row=>["下游",row.snapshot_id,row.field,row.role])].map((row,index)=>
          <tr key={index}>{row.map((cell,i)=><td key={i}>{cell}</td>)}</tr>)}
      </tbody></table>
      <ImpactSummary report={{...trace,paths:trace.downstream}}/>
      <details><summary>历史修订与来源原件</summary><pre>{pretty({history:trace.history,originals:trace.original_sources})}</pre></details>
    </>}
    {lock && <p data-testid="research-reconstructed">内容摘要 <code>{lock.content_hash}</code></p>}
    <Field label="对照版本 ID"><input value={after} onChange={e=>setAfter(e.target.value)}/></Field>
    <button disabled={busy||!snapshot.trim()||!after.trim()} onClick={()=>act(async()=>setImpact(await api(
      "/research/snapshots/"+path(snapshot)+"/impact?after="+path(after))),"已读取版本影响")}>比较版本影响</button>
    {impact && <div aria-label="版本影响结果">
      <ChangedFields fields={impact.fields}/>
      <ImpactSummary report={impact}/>
      <button disabled={busy} onClick={()=>act(()=>beginRebuild(impact),"已在配方中替换权威来源，请审阅")}>用新来源重建当前配方</button>
    </div>}
  </section>;
}

export function Research({Field,api,act,busy,openAnalysis}) {
  const [name,setName]=useState("");
  const [definition,setDefinition]=useState(pretty(templates.master));
  const [assets,setAssets]=useState([]);
  const [role,setRole]=useState("main");
  const [source,setSource]=useState("");
  const [sourceSearch,setSourceSearch]=useState("");
  const [id,setId]=useState("");
  const [list,setList]=useState([]);
  const [review,setReview]=useState(null);
  const [base,setBase]=useState(null);
  const [snapshot,setSnapshot]=useState("");
  const [reason,setReason]=useState("");

  function template(value) {
    setId("");
    setReview(null);
    setBase(null);
    setDefinition(pretty(templates[value]));
    setRole(Object.keys(templates[value].sources)[0]);
  }
  async function open(identifier) {
    const candidate=await api("/changes/"+path(identifier));
    if (!candidate.request || candidate.kind !== "script") throw Error("请输入脚本候选 ID");
    setId(identifier);
    setReview(candidate);
    setName(candidate.name);
    setReason(candidate.request.reason);
    setDefinition(pretty({sources:candidate.request.sources,recipe:candidate.request.recipe}));
    if (candidate.published_snapshot_id) setSnapshot(candidate.published_snapshot_id);
    setBase(candidate.base_snapshot_id && !candidate.published_snapshot_id ?
      {dataset_id:candidate.dataset_id,base_snapshot_id:candidate.base_snapshot_id} : null);
  }
  async function listAssets() {
    const query=encodeURIComponent(sourceSearch.trim());
    const found=new Map();
    let cursor=0;
    do {
      const result=await api("/datasets?query="+query+"&cursor="+cursor);
      for (const row of result.matches) if (row.data_layer==="D1" && row.variable_id) found.set(row.snapshot_id,row);
      cursor=result.next_cursor;
    } while(cursor!==null);
    setAssets([...found.values()]);
    setSource("");
  }
  async function save() {
    const body=JSON.parse(definition);
    const result=await api("/changes",{...body,...base,kind:"script",name:name.trim(),reason:reason.trim()});
    await open(result.candidate_id);
  }
  async function rebuild(impact) {
    if (!review?.published_snapshot_id) throw Error("先重开已发布的主库候选");
    const request=JSON.parse(definition);
    const matches=Object.values(request.sources).filter(item=>item.snapshot_id===impact.before);
    if (!matches.length) throw Error("对照版本需对应当前配方的来源");
    for (const item of matches) item.snapshot_id=impact.after;
    setBase({dataset_id:review.dataset_id,base_snapshot_id:review.published_snapshot_id});
    setDefinition(pretty(request));
    setId("");
    setReview(null);
  }

  return <>
    <section className="panel research" aria-label="构造配方">
      <h2>构造配方</h2>
      <div className="actions">
        <button disabled={busy} onClick={()=>template("master")}>载入 F1 合并与滞后配方</button>
        <button disabled={busy} onClick={()=>template("cohorts")}>载入 F2 拟面板配方</button>
      </div>
      <Field label="研究主库名称"><input value={name} onChange={e=>{setName(e.target.value);setReview(null);setId("");}}/></Field>
      <Field label="构造说明"><input value={reason} onChange={e=>{setReason(e.target.value);setReview(null);setId("");}}/></Field>
      <Field label="来源搜索"><input value={sourceSearch} onChange={e=>setSourceSearch(e.target.value)}/></Field>
      <div className="actions">
        <button disabled={busy} onClick={()=>act(listAssets,"已读取来源资产")}>查找来源资产</button>
        <Field label="来源角色"><input value={role} onChange={e=>setRole(e.target.value)}/></Field>
        <Field label="当前来源快照"><select aria-label="当前来源快照" value={source} onChange={e=>setSource(e.target.value)}>
          <option value="">选择来源</option>
          {assets.map(item=><option key={item.snapshot_id} value={item.snapshot_id}>{item.name} · {item.snapshot_id}</option>)}
        </select></Field>
        <button disabled={!source||busy} onClick={()=>act(()=>{
          const body=JSON.parse(definition);
          if (!body.sources[role]) throw Error("来源角色须与配方一致");
          body.sources[role].snapshot_id=source;
          setReview(null);
          setId("");
          setDefinition(pretty(body));
        },"已固定来源快照")}>使用来源快照</button>
      </div>
      <details open className="recipe-source"><summary>配方及来源 JSON</summary><Field label="编辑配方"><textarea aria-label="配方及来源 JSON" spellCheck={false} rows={6} value={definition}
        onChange={e=>{setDefinition(e.target.value);setReview(null);setId("");}}/></Field></details>
      {base && <p>待构造的基线 <code>{base.base_snapshot_id}</code></p>}
      <button disabled={busy||!name.trim()||!reason.trim()} onClick={()=>act(save,"已保存脚本候选")}>保存脚本候选</button>
    </section>
    <section className="panel research" aria-label="审阅脚本候选">
      <h2>审阅脚本候选</h2>
      <Field label="脚本候选 ID"><input value={id} onChange={e=>{setId(e.target.value);setReview(null);}}/></Field>
      <div className="actions">
        <button disabled={busy} onClick={()=>act(async()=>setList((await api("/research/candidates")).candidates),"已读取候选列表")}>查找脚本候选</button>
        <button disabled={busy||!id.trim()} onClick={()=>act(()=>open(id.trim()),"已重开脚本候选")}>重开脚本候选</button>
        <button disabled={busy||!review||!["draft","validated"].includes(review.state)}
          onClick={()=>act(async()=>setReview({...review,...await api("/changes/"+path(review.candidate_id)+"/preview",{})}),"脚本预演完成")}>预演冻结配方</button>
      </div>
      {list.length>0 && <ul>{list.map(row=><li key={row.candidate_id}><button disabled={busy} onClick={()=>
        act(()=>open(row.candidate_id),"已重开脚本候选")}>{row.name} · {row.state} · {row.candidate_id}</button></li>)}</ul>}
      {review && <>
        <p data-testid="research-status">{review.state} {review.published_snapshot_id}</p>
        {review.published_snapshot_id && <button disabled={busy} onClick={()=>{
          setBase({dataset_id:review.dataset_id,base_snapshot_id:review.published_snapshot_id});
          setReview(null);
          setId("");
        }}>基于此版本修订配方</button>}
        {review.conflicts?.length>0 && <pre>{pretty(review.conflicts)}</pre>}
        <Review key={review.candidate_id} Field={Field} review={review} busy={busy} api={api} act={act}
          onPublish={async()=>open(review.candidate_id)}/>
      </>}
    </section>
    <Trace Field={Field} api={api} act={act} busy={busy} snapshot={snapshot} setSnapshot={setSnapshot}
      openAnalysis={openAnalysis} beginRebuild={rebuild}/>
  </>;
}
