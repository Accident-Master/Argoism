import React,{useState,useEffect} from "react";
import {Graph,Timeline,states} from "./Graph.jsx";
import {ExtensionCenter} from "./ExtensionCenter.jsx";
import {TwfeConfigSection,TwfeOutcome,TWFE_CAPABILITY} from "./TwfeView.jsx";
import "./methods.css";

const routes={13:"计量研究",14:"计量方法",15:"研究工作流"};
const path="/research-v3";
const heads=rows=>rows.filter(x=>!rows.some(y=>y.previous===x.id)).reverse();
const show=x=>JSON.stringify(x,null,2);
const Evidence=({title,value})=><details><summary>{title}</summary><pre>{typeof value==="string"?value:show(value)}</pre></details>;
const itemName=x=>x.body.name||x.body.manifest?.name;
const status={registered:"已登记",reviewed:"已审阅",candidate:"候选",disabled:"停用"};
const bindingLabels={pilot:"固定试点",asset_twfe:"双向固定效应",reused:"原样复用",derived:"关联派生",inspiration_only:"仅供参考",none:"自由探索"};
const blank={name:"",origin:"user",author:"",source:"",location:"",license:"",estimand:"",theory:"",assumptions:"",literature:"",reason:"",counterexample:"",implementations:{},diagnostics:[],proof:null,proof_obligation:""};
const fmtNum=v=>v==null?"—":(Number.isInteger(Number(v))?String(Number(v)):String(Number(Number(v).toPrecision(10))));
const fmtFilter=f=>f?.operator==="between"&&Array.isArray(f.value)&&f.value.length===2?`${f.field} ${f.value[0]}–${f.value[1]}`:`${f?.field||""} ${f?.operator||""} ${JSON.stringify(f?.value)}`.trim();
const fmtKeyFilters=fs=>fs?.length?fs.map(fmtFilter).join("、"):"";
function versionDiff(a,b){
  return Object.keys({...a,...b}).filter(k=>show(a[k])!==show(b[k])).map(k=>k+"\n− "+show(a[k])+"\n+ "+show(b[k])).join("\n")||"内容相同";
}
function proofLabel(b){
  if(b.proof&&b.proof_status==="verified"&&b.proof_binding?.theorem===b.proof)return `已匹配证书：${b.proof}`;
  if(b.proof_status==="expired")return `证明已失效或过期：${b.proof||b.proof_obligation||""}`;
  if(b.proof_status==="needs_reevaluation")return "前提或实现已变更，待重新评估证明";
  if(b.proof)return `未核验（无真实绑定）：${b.proof}`;
  if(b.proof_obligation)return `已声明义务（未验证）：${b.proof_obligation}`;
  return "未绑定证明义务";
}

function MethodForm({initial,onSave,onCancel,busy}){
  const [m,setM]=useState(initial);
  const [rawMode,setRawMode]=useState(false);
  const [rawText,setRawText]=useState(show(initial));
  const setField=(k,v)=>setM(prev=>{
    const next={...prev,method:{...prev.method,[k]:v}};
    setRawText(show(next));
    return next;
  });
  const f=m.method;
  return <form noValidate={rawMode} className="v3-block v3-form-card" onSubmit={e=>{
    e.preventDefault();
    try{onSave(rawMode?JSON.parse(rawText):m)}catch(err){alert(err.message)}
  }}>
    <h3>{m.parent?(m.fork?"分支新建方法":"修订方法版本"):"登记新方法"}</h3>
    <div className="v3-preview-grid">
      <label>方法名称<input required value={f.name||""} onChange={e=>setField("name",e.target.value)}/></label>
      <label>来源类型<select value={f.origin||"user"} onChange={e=>setField("origin",e.target.value)}>
        <option value="user">研究者自建 (user)</option>
        <option value="paper">文献提取 (paper)</option>
      </select></label>
      <label>作者<input required value={f.author||""} onChange={e=>setField("author",e.target.value)}/></label>
      <label>来源或运行出处<input required value={f.source||""} onChange={e=>setField("source",e.target.value)}/></label>
      <label>具体定位（页码/公式/运行ID）<input required value={f.location||""} onChange={e=>setField("location",e.target.value)}/></label>
      <label>许可说明<input required value={f.license||""} onChange={e=>setField("license",e.target.value)}/></label>
      <label>估计对象<input required value={f.estimand||""} onChange={e=>setField("estimand",e.target.value)}/></label>
      <label>理论依据<input required value={f.theory||""} onChange={e=>setField("theory",e.target.value)}/></label>
      <label>适用前提<input required value={f.assumptions||""} onChange={e=>setField("assumptions",e.target.value)}/></label>
      <label>文献出处<input required value={f.literature||""} onChange={e=>setField("literature",e.target.value)}/></label>
      <label>修改或登记理由<input required value={f.reason||""} onChange={e=>setField("reason",e.target.value)}/></label>
      <label>反例或边界条件<input required value={f.counterexample||""} onChange={e=>setField("counterexample",e.target.value)}/></label>
      <label>声明证明义务（可选，仅声明待核验命题）<input placeholder="例如 Residual.uniqueSlope（不会自动标为已验证）" value={f.proof_obligation||""} onChange={e=>setField("proof_obligation",e.target.value)}/></label>
    </div>
    <details className="v3-advanced" onToggle={e=>setRawMode(e.target.open)}>
      <summary>高级选项：直接编辑原始 JSON</summary>
      <textarea aria-label="版本内容" value={rawText} onChange={e=>setRawText(e.target.value)}/>
    </details>
    <div className="hd-bar">
      <button type="submit" className="primary" disabled={busy}>保存版本</button>
      <button type="button" onClick={onCancel}>放弃</button>
    </div>
  </form>;
}

function Assets({data,send,api,act,busy,go,v3Bridge}){
  const [q,query]=useState(""),[draft,setDraft]=useState(null),[note,review]=useState(""),[scope,setScope]=useState("仅人工核对来源、适用前提与程序可复用性，不构成数学证明");
  const rows=data.methods;
  const openTwfeForNewAsset=methodId=>{
    if(v3Bridge){
      v3Bridge.setForm({sourceMode:"asset",assetMode:"asset_twfe",method:methodId,grantId:undefined,fieldMapping:undefined,parent:undefined,specNotice:"",goal:undefined},true);
      v3Bridge.selectRun("");
      v3Bridge.setOpenSection(true);
    }
    if(go)go(13);
  };
  return <>
    <div className="hd-bar"><h2>方法与来源</h2>
      <input placeholder="查找名称、估计对象或来源" aria-label="检索版本" value={q} onChange={e=>query(e.target.value)}/>
      <button className="primary" onClick={()=>setDraft({action:"method",method:{...blank,origin:"user",license:"本地合成 A0"}})}>登记方法</button>
    </div>
    {draft&&<MethodForm key={draft.parent||"new"} initial={draft} busy={busy} onCancel={()=>setDraft(null)} onSave={body=>send(body,()=>setDraft(null))}/>}
    {heads(rows).filter(x=>show(x.body).toLowerCase().includes(q.toLowerCase())).map(x=>{
      const b=x.body, active=b.enabled!==false&&b.status!=="disabled", prior=rows.filter(y=>y.stream===x.stream&&y.id!==x.id);
      const isVerified=Boolean(b.proof&&b.proof_status==="verified"&&b.proof_binding?.theorem===b.proof);
      const isTwfeHead=active&&b.status==="registered";
      const linkedRuns=data.runs.filter(r=>[x,...prior].some(y=>y.id===r.method));
      return <section key={x.id} className="v3-block">
        <div className="hd-bar">
          <h2>{itemName(x)}</h2>
          <span className="v3-pill v3-pill-info">V{x.version}</span>
          <span className={`v3-pill v3-pill-${active?"ok":"neutral"}`}>{status[b.status]||b.status}</span>
          <span className={`v3-pill v3-pill-${isVerified?"ok":b.proof_status==="expired"||b.proof_status==="needs_reevaluation"?"warn":"neutral"}`}>{proofLabel(b)}</span>
          <div className="push hd-bar">
            {isTwfeHead&&<button type="button" className="primary" onClick={()=>openTwfeForNewAsset(x.id)}>用于新资产</button>}
            <button onClick={()=>setDraft({action:"method",parent:x.id,method:{...b,origin:"user",proof:null,proof_binding:null,proof_status:undefined}})}>修订</button>
            <button onClick={()=>setDraft({action:"method",parent:x.id,fork:true,method:{...b,origin:"user",proof:null,proof_binding:null,proof_status:undefined}})}>分支</button>
            {active&&<button onClick={()=>send({action:"toggle",id:x.id})}>停用</button>}
          </div>
        </div>
        {x._scope_notice&&<p className="hd-warning">{x._scope_notice}</p>}
        <div className="v3-ext-meta">
          <span><b>来源与灵感</b>：{b.origin} · {b.source} ({b.location}){b.inspiration?` · 灵感参考 ${b.inspiration.name}`:""}</span>
          <span><b>估计对象</b>：{b.estimand}{b.design?.estimator?` [${b.design.estimator} · ${b.design.outcome}]`:""}</span>
          <span><b>理论依据</b>：{b.theory}</span>
          <span><b>适用前提</b>：{b.assumptions}</span>
          <span><b>文献出处</b>：{b.literature}</span>
          <span><b>适用诊断</b>：{b.diagnostics?.length?b.diagnostics.join("、"):"无预设结构诊断"}</span>
          <span><b>反例边界</b>：{b.counterexample}</span>
          <span><b>证明义务与核验</b>：{b.proof_obligation||"无"} · {b.proof_binding?`已绑定运行 ${b.proof_binding.plan?.slice(0,8)} (${b.proof_binding.source_file})`:"无研究级核验证书"}{b.library_theorem?` · 定理库 ${b.library_theorem.theorem}（仅库级定义）`:""}</span>
          {b.proof_evaluation?.reason&&<span><b>判定说明</b>：{b.proof_evaluation.reason}</span>}
          {b.review&&<span><b>人工审阅</b>：{b.review}（范围：{b.review_scope||"仅核对来源与复用"}）</span>}
        </div>
        {b.status==="candidate"&&<div className="hd-bar">
          <input placeholder="审阅理由" value={note} onChange={e=>review(e.target.value)}/>
          <input placeholder="审阅范围" value={scope} onChange={e=>setScope(e.target.value)}/>
          <button className="primary" disabled={!note.trim()||busy} onClick={()=>send({action:"review",id:x.id,note,review_scope:scope})}>审阅升版</button>
        </div>}
        {linkedRuns.length>0&&<div className="tw-linked-runs" aria-label="关联研究记录">
          <small className="v3-meta" style={{display:"block",marginBottom:4}}>关联研究（{linkedRuns.length}）</small>
          <div className="hd-bar" style={{margin:0}}>
            {linkedRuns.slice(0,8).map(r=><button key={r.id} type="button" className="tw-run-chip"
              onClick={()=>v3Bridge?.openRunInResearch(r.id,"v3")}>
              <span>{r.goal}</span>
              <small>{r.capability===TWFE_CAPABILITY?(r.twfe_quarantined?"已隔离":r.twfe_match?"双引擎一致":states[r.phase]):states[r.phase]}</small>
            </button>)}
          </div>
        </div>}
        <Evidence title="来源、实现与版本证据" value={b}/>
        <Evidence title="关联研究（原始 JSON）" value={linkedRuns}/>
        {prior.map(y=><details key={y.id}>
          <summary>历史只读 V{y.version}（{y._scope_notice||"不可修改"}）· 对照当前差异</summary>
          {y._scope_notice&&<p className="hd-warning">{y._scope_notice}</p>}
          <pre>{versionDiff(y.body,b)}</pre>
          <button onClick={()=>send({action:"rollback",id:x.id,version:y.id})}>从此版本恢复</button>
        </details>)}
      </section>;
    })}
  </>;
}

function Outcome({run,send,act,busy,onModifySpec,extraPanel}){
  const s=run.state.summary, stats=run.results.Python?.payload, sv=s?.skill_verification, dc=s?.declarative_checks;
  const [cand,setCand]=useState(null);
  const [rawJson,setRawJson]=useState("");
  const [useRaw,setUseRaw]=useState(false);

  function openSave(a){
    const isPilot=!!run.plan.pilot;
    const origM=run.method_record?.body;
    const est=run.plan.design?.estimator||"探索估计";
    const body={
      action:"method",
      attempt:a.id,
      method:{
        ...blank,
        name:`${run.plan.goal} · ${a.body.node}`,
        origin:"agent",
        source:a.id,
        location:run.id,
        author:a.body.job?.author===run.plan.principal?"本机受托客户端":"研究者本机运行",
        license:"虚构 A0",
        skill:isPilot?run.plan.skill:null,
        estimand:isPilot?(origM?.estimand||run.plan.goal):`${est}（${run.plan.design?.outcome||"TFP_LP"}）`,
        assumptions:run.plan.design?.assumptions||run.plan.assumptions,
        theory:isPilot?(origM?.theory||"共同年份冲击与企业时不变异质性"):`探索性估计（${est}），仅保留样本统计描述`,
        literature:isPilot?(origM?.literature||"虚构文献 A · 第 3 表"):"无预设文献（源自本机探索运行）",
        reason:"保留实算与程序供独立复核",
        counterexample:isPilot?"核心解释变量被企业效应完全吸收":"横坐标零变异或缺少必需列时不可估计",
        diagnostics:isPilot?(origM?.diagnostics||[]):[],
        proof:(isPilot&&run.plan.proof&&run.state.nodes.lean?.state==="done")?run.plan.proof.theorem:null,
        proof_obligation:isPilot?"Residual.uniqueSlope":null,
        design:run.plan.design,
        inspiration:origM?{method_id:run.plan.method,name:origM.name,note:"运行参考上下文，不继承无关理论与证明"}:null,
      },
    };
    setCand(body);
    setRawJson(show(body));
    setUseRaw(false);
  }

  const showStats=!s?.slope_blocked&&run.plan.pilot&&stats?.estimates;
  const ds=run.dataset_status;
  const inVer=dc?.input_verification, exVer=dc?.execution_verification, stCon=dc?.statistical_conclusion;
  const failCodes=new Set((dc?.results||[]).filter(r=>r.status==="failed").map(r=>r.code));
  const outName=dc?.bound_params?.outcome||run.plan.design?.outcome||"—";
  const expName=dc?.bound_params?.exposure||run.plan.design?.exposure||"—";
  const phase=run.state.phase;
  let alertMsg="";
  if(run.historical_mismatch_notice){
    alertMsg=run.historical_mismatch_notice;
  }else if(s?.slope_blocked){
    if(dc?.receipt_complete===false||(exVer&&exVer.sample_digest_matched===false)){
      alertMsg="样本证据缺失或回执异常，结果已隔离"+(dc?.reason?`（${dc.reason}）`:"");
    }else if(dc?.consistency_mismatch){
      alertMsg="口径或数值校验冲突，结果已隔离"+(dc?.reason?`（${dc.reason}）`:"");
    }else if(failCodes.has("zero_obs")){
      alertMsg="有效观测为 0，请放宽筛选";
    }else if(failCodes.has("insufficient_obs")){
      alertMsg="有效观测不足（< 2 条），请放宽筛选";
    }else if(failCodes.has("zero_variance")){
      alertMsg="解释变量无变化，请更换变量";
    }else{
      alertMsg=s.blocked_output?.reason||s.remediation||dc?.reason||"未通过核验";
    }
  }else if(phase==="revoked"){
    alertMsg="授权已撤销，运行已终止";
  }else if(phase==="expired"){
    alertMsg="研究期限已过，运行已终止";
  }else if(phase==="failed"){
    alertMsg=s?.execution||"运行失败，请查看详情";
  }
  const keyScopeLabel=ds?(fmtKeyFilters(ds.key_filters)?`授权 ${fmtKeyFilters(ds.key_filters)}`:`授权 ${ds.materialized_rows} 行`):"";
  const slopeVal=stats?.slope!=null?Number(stats.slope):null;
  const slopeText=slopeVal!==null?fmtNum(slopeVal):"—";
  const sampleOk=Boolean(exVer?.sample_digest_matched&&dc?.receipt_complete!==false);
  const numericOk=exVer?.numeric_verified===true;

  return <section className="v3-block" aria-label="研究结果摘要">
    {alertMsg&&<div role="alert" className="v3-feedback is-error" style={{marginTop:0,marginBottom:12}}>
      <span>{alertMsg}</span>
      {onModifySpec&&<button type="button" className="primary" onClick={()=>onModifySpec(run)}>调整重跑</button>}
    </div>}
    <div className="v3-outcome-head">
      <strong>{run.plan.pilot&&s?.replication==="一致"?"两路复算一致":"研究结果"}</strong>
      {!run.plan.pilot&&<span className={`v3-pill ${s?.slope_blocked?"v3-pill-danger":phase==="revoked"?"v3-pill-warn":phase==="expired"?"v3-pill-neutral":"v3-pill-neutral"}`}>
        {s?.slope_blocked?"已隔离":phase==="revoked"?"已撤销":phase==="expired"?"已过期":"仅描述性"}
      </span>}
    </div>
    {ds&&<div className="v3-scope-strip">
      <span>{ds.dataset_name} V{ds.frozen_version}{ds.is_head?"":`（已有 V${ds.latest_version}，本结果锚定 V${ds.frozen_version}）`}</span>
      <span>{keyScopeLabel}</span>
      <span>{dc?.bound_params?.sample_filter||run.plan.design?.sample_filter||"无附加筛选"}</span>
    </div>}
    {s&&run.plan.pilot&&<p className="v3-meta">{s.contract} · {s.proof} · {s.interpretation}</p>}
    {!run.plan.pilot&&dc&&<>
      <div className="v3-result-hero">
        <div className="v3-result-eq">{outName} ← {expName}{dc.controls_role==="complete_case_filter_only"?"（含控制过滤）":""}</div>
        <div className="v3-result-val">
          <span>{stCon?.estimator||run.plan.design?.estimator||"Sen 斜率"}</span>
          <strong>{s?.slope_blocked?"—":slopeText}</strong>
        </div>
      </div>
      <div className="v3-funnel-row">
        {ds?.materialized_rows!=null&&inVer?.filtered_rows!=null&&inVer.filtered_rows!==ds.materialized_rows
          ?<span>授权 {ds.materialized_rows} 行 · 筛选 {inVer.filtered_rows} 行</span>
          :<span>授权 {inVer?.filtered_rows??ds?.materialized_rows??"—"} 行</span>}
        <span>缺失 {inVer?.dropped_missing_rows??"—"} 行</span>
        <span>有效 {inVer?.valid_obs??stats?.valid_obs??"—"} 行</span>
        <span>配对 {s?.slope_blocked?"—":(stats?.pairs??"—")} 对</span>
      </div>
    </>}
    {sv&&run.plan.pilot&&<div className={`v3-sv-box v3-sv-${sv.status}`}>
      <div><strong>工作流规则（{sv.rule_id||"Skill"} {sv.rule_version||""}）</strong>：{sv.reason}</div>
      {sv.source_file&&<small>{sv.source_file} · {sv.source_sha256?.slice(0,12)}</small>}
      {sv.evidence?.matched_log_excerpt&&<pre>{sv.evidence.matched_log_excerpt}</pre>}
    </div>}
    {showStats&&<>
      <p>样本 {stats.N}　企业 {stats.G}　自由度 {stats.df}　单例流失 {stats.rounds.join(" → ")}</p>
      <table><thead><tr>{["变量","系数","聚类 SE","双侧 p","下限","上限"].map(t=><th key={t}>{t}</th>)}</tr></thead>
      <tbody>{Object.entries(stats.estimates).sort(([a],[b])=>[run.plan.design.exposure,...run.plan.design.controls].indexOf(a)-[run.plan.design.exposure,...run.plan.design.controls].indexOf(b)).map(([name,values])=><tr key={name}><td>{name}</td>{values.map((v,i)=><td key={i}>{v.toPrecision(7)}</td>)}</tr>)}</tbody></table>
    </>}
    {cand&&<form aria-label="候选来源" className="v3-block v3-form-card" onSubmit={e=>{
      e.preventDefault();
      try{send(useRaw?JSON.parse(rawJson):cand,()=>setCand(null))}catch(err){act(()=>{throw err})}
    }}>
      <h3>保存方法候选</h3>
      <div className="v3-preview-grid">
        <label>候选名称<input required value={cand.method.name} onChange={e=>setCand({...cand,method:{...cand.method,name:e.target.value}})}/></label>
        <label>估计对象<input required value={cand.method.estimand} onChange={e=>setCand({...cand,method:{...cand.method,estimand:e.target.value}})}/></label>
        <label>理论依据<input required value={cand.method.theory} onChange={e=>setCand({...cand,method:{...cand.method,theory:e.target.value}})}/></label>
        <label>适用前提<input required value={cand.method.assumptions} onChange={e=>setCand({...cand,method:{...cand.method,assumptions:e.target.value}})}/></label>
        <label>文献出处<input required value={cand.method.literature} onChange={e=>setCand({...cand,method:{...cand.method,literature:e.target.value}})}/></label>
        <label>反例边界<input required value={cand.method.counterexample} onChange={e=>setCand({...cand,method:{...cand.method,counterexample:e.target.value}})}/></label>
      </div>
      <p className="v3-meta">证明：{cand.method.proof||"未绑定"} · 诊断：{cand.method.diagnostics?.join("、")||"无"}</p>
      <details className="v3-advanced" onToggle={e=>setUseRaw(e.target.open)}>
        <summary>编辑原始 JSON</summary>
        <textarea value={rawJson} onChange={e=>setRawJson(e.target.value)}/>
      </details>
      <div className="hd-bar">
        <button type="submit" className="primary" disabled={busy}>登记候选</button>
        <button type="button" onClick={()=>setCand(null)}>取消</button>
      </div>
    </form>}
    <div className="v3-outcome-foot">
      {!run.plan.pilot&&dc?<div className="v3-verify-line">
        {!s?.slope_blocked?(<>
          <span className={sampleOk?"v3-verify-ok":"v3-verify-warn"}>{sampleOk?"✓ 样本一致":"! 样本未核对"}</span>
          <span className={numericOk?"v3-verify-ok":"v3-verify-muted"}>{numericOk?"✓ 数值已复核":`· ${exVer?.numeric_status||"数值未复核"}`}</span>
        </>):(!sampleOk?<span className="v3-verify-warn">! 样本证据缺失</span>:null)}
      </div>:<span/>}
      <details className="v3-advanced" style={{margin:0}}>
        <summary>运行详情</summary>
        <p className="v3-meta">ID <code>{run.id.slice(0,12)}</code>{run.skill_record?` · ${run.skill_record.body.name} ${run.skill_record.body.version||""}`:""}{stats?.equal_x_pairs?` · 等 X 剔除 ${stats.equal_x_pairs} 对`:""}</p>
        {dc?.results?.length>0&&<div style={{marginTop:8}}>
          {dc.results.map(item=><div key={item.check} className={`v3-sv-box v3-sv-${item.status==="passed"?"verified":item.status==="failed"?"failed":"not_applicable"}`}>
            <div><strong>{item.check}</strong>（{item.status==="passed"?"通过":item.status==="failed"?"拦截":"不适用"}）：{item.reason}</div>
            {item.metrics&&Object.keys(item.metrics).length>0&&<small style={{fontVariantNumeric:"tabular-nums"}}>
              {item.metrics.filtered_rows!==undefined?`筛选 ${item.metrics.filtered_rows} · 缺失剔除 ${item.metrics.dropped_missing_rows} · 有效 ${item.metrics.valid_obs}`:""}
              {item.metrics.distinct_exposure!==undefined?` · 自变量取值数 ${item.metrics.distinct_exposure}`:""}
              {item.metrics.per_column_missing?` · 列缺失 ${Object.entries(item.metrics.per_column_missing).map(([c,n])=>`${c}:${n}`).join(" ")}`:""}
            </small>}
          </div>)}
        </div>}
        {s&&<Evidence title="摘要详情" value={s}/>}
        {run.attempts.map(a=><div key={a.id} className="hd-bar"><Evidence title={`${a.body.node} · ${a.body.result.diagnosis||"日志与产物"}`} value={a}/>
          {a.body.result.payload&&<button className="push" onClick={()=>openSave(a)}>保存 {a.body.node} 候选</button>}</div>)}
        <Evidence title="冻结计划" value={run.plan}/>
        {extraPanel}
      </details>
    </div>
  </section>;
}

export function ResearchTab({page,api,act,busy,home,refresh,v3Bridge,go}){
  const [data,store]=useState(),[localId,setLocalId]=useState(""),[run,read]=useState(),[preview,lock]=useState(),[localForm,setLocalForm]=useState({}),[retrySrc,setRetrySrc]=useState({});
  const [error,warn]=useState(""),[tplState,setTplState]=useState({busy:false,error:"",estimate:null});
  const [twfeState,setTwfeState]=useState({busy:false,error:"",data:null});
  const tplSeq=React.useRef(0),pvSeq=React.useRef(0),twfeSeq=React.useRef(0);
  const form=v3Bridge?v3Bridge.state.form:localForm;
  const id=v3Bridge?v3Bridge.state.runId:localId;
  const select=nextId=>{if(v3Bridge)v3Bridge.selectRun(nextId);else setLocalId(nextId);};
  const setFormRaw=(patch,dirtyFlag)=>{
    if(v3Bridge)v3Bridge.setForm(patch,dirtyFlag);
    else setLocalForm(prev=>typeof patch==="function"?patch(prev):{...prev,...patch});
  };
  const reload=async()=>{const d=await api(path);store(d);return d};
  useEffect(()=>{reload().catch(e=>warn(e.message))},[]);
  useEffect(()=>{
    setRetrySrc({});
    if(!id){read(null);return;}
    let live=true,timer;
    async function poll(){
      try{const r=await api(path+"/"+id);if(live){read(r);if(r.state.phase==="active")timer=setTimeout(poll,750)}}
      catch(e){if(live)warn(e.message)}
    }
    poll();return ()=>{live=false;clearTimeout(timer)}
  },[id,data]);
  const send=(body,after)=>act(async()=>{
    const r=await api(path,body);await reload();lock(null);after?.(r);
  });

  const authorizedSources=data?.authorized_sources||[];
  const eligibleSources=authorizedSources.filter(x=>x.eligible);
  const sourceMode=form.sourceMode||(eligibleSources.length>0?"asset":"batch");
  const isAssetMode=sourceMode==="asset";
  const assetMode=isAssetMode?(form.assetMode||"explore"):"explore";
  const isAssetTwfe=isAssetMode&&assetMode==="asset_twfe";
  const activeAsset=isAssetMode?(eligibleSources.find(x=>x.grant_id===form.grantId)||eligibleSources[0]||null):null;
  const batch=data?.inputs?.filter(x=>x.body.expires>new Date().toISOString()).at(-1);
  const methods=data?heads(data.methods).filter(x=>x.body.status!=="disabled"):[];
  const skills=data?heads(data.skills).filter(x=>x.body.enabled):[];
  const m=isAssetMode?null:(form.method===null?null:(methods.find(x=>x.id===form.method)||methods.find(x=>x.body.status==="registered")||methods[0]||null));
  const pilot=Boolean(!isAssetMode&&m?.body.status==="registered"&&!form.explore);
  const controlledOn=!pilot&&!isAssetTwfe&&(form.controlledMode!==undefined?form.controlledMode:isAssetMode);

  const rawColsMeta=isAssetMode?(activeAsset?.columns||[]):
    (batch?.body.columns||Object.keys(data?.design?.units||{})).map(c=>({
      name:c,physical_type:(c==="code"||c==="year")?"integer":"decimal",
      unit:data?.design?.units?.[c]||"",role:(c==="code"||c==="year")?"key":"numeric",
    }));
  const colNames=rawColsMeta.map(c=>c.name);
  const numericCols=rawColsMeta.filter(c=>c.role==="numeric"&&["integer","decimal","float","number"].includes(c.physical_type));
  const numericNames=numericCols.map(c=>c.name);
  const selOutcome=form.outcome&&numericNames.includes(form.outcome)?form.outcome:(numericNames.includes("TFP_LP")?"TFP_LP":numericNames[0]||"");
  const selExposure=form.exposure&&numericNames.includes(form.exposure)?form.exposure:(numericNames.includes("ln数字化转型")?"ln数字化转型":numericNames.find(c=>c!==selOutcome)||numericNames[0]||"");
  const selFilter=form.sampleFilter??"";
  const sameVarError=Boolean(!pilot&&selOutcome&&selExposure&&selOutcome===selExposure);
  const studyProject=form.project||"SPEC-01";
  const assetKey=(isAssetMode&&activeAsset)?`${activeAsset.session_id}:${activeAsset.grant_id}:${activeAsset.snapshot_id}`:"";
  const mappingKey=form.fieldMapping?JSON.stringify(form.fieldMapping):"";
  const selectedSkillId=(!pilot&&form.skill&&form.skill!=="__none__"&&skills.some(x=>x.id===form.skill))?form.skill:(!pilot&&form.skill!=="__none__"&&isAssetMode?(skills[0]?.id||"__none__"):"__none__");

  useEffect(()=>{
    let live=true;
    if(!data||!isAssetTwfe||!activeAsset){
      setTwfeState(prev=>prev.busy||prev.error||prev.data?{busy:false,error:"",data:null}:prev);
      return ()=>{live=false;};
    }
    const seq=++twfeSeq.current;
    setTwfeState(prev=>({...prev,busy:true,error:""}));
    const req={
      asset:{session_id:activeAsset.session_id,grant_id:activeAsset.grant_id,snapshot_id:activeAsset.snapshot_id},
      project:studyProject,
      ...(form.fieldMapping?{field_mapping:form.fieldMapping}:{}),
    };
    api(path+"/asset-twfe/template",req).then(res=>{
      if(!live||seq!==twfeSeq.current)return;
      setTwfeState({busy:false,error:"",data:res});
    }).catch(e=>{
      if(!live||seq!==twfeSeq.current)return;
      setTwfeState({busy:false,error:e.message||"双向固定效应模板校验失败",data:null});
    });
    return ()=>{live=false;};
  },[Boolean(data),isAssetTwfe,assetKey,studyProject,mappingKey]);

  useEffect(()=>{
    let live=true;
    if(!data||pilot||!controlledOn||(isAssetMode&&!activeAsset)||(!isAssetMode&&!batch)){
      setTplState(prev=>prev.busy||prev.error?{busy:false,error:"",estimate:null}:prev);
      return ()=>{live=false;};
    }
    if(!selOutcome||!selExposure||sameVarError){
      setTplState({busy:false,error:sameVarError?"因变量与解释变量不能为同一字段":"",estimate:null});
      return ()=>{live=false;};
    }
    const seq=++tplSeq.current;
    setTplState(prev=>({...prev,busy:true,error:""}));
    const body={
      ...(isAssetMode?{asset:{session_id:activeAsset.session_id,grant_id:activeAsset.grant_id,snapshot_id:activeAsset.snapshot_id}}:{batch:batch.id}),
      outcome:selOutcome,exposure:selExposure,sample_filter:selFilter,estimator:"Sen slope",project:studyProject,
      skill:selectedSkillId!=="__none__"?selectedSkillId:form.skill,
    };
    api(path+"/template",body).then(res=>{
      if(!live||seq!==tplSeq.current)return;
      setTplState({busy:false,error:"",estimate:res.resource_estimate||null});
      setFormRaw({
        explore:true,tool:"Python",controlledMode:true,design:show(res.design),src:res.program,
        checkBinding:res.check_binding,controlledSignature:res.program,
      },false);
    }).catch(e=>{
      if(!live||seq!==tplSeq.current)return;
      setTplState({busy:false,error:e.message||"受控口径校验未通过",estimate:null});
      setFormRaw({checkBinding:null,controlledSignature:""},false);
    });
    return ()=>{live=false;};
  },[Boolean(data),isAssetMode,assetKey,batch?.id,pilot,controlledOn,selOutcome,selExposure,selFilter,studyProject,form.skill]);

  if(!data)return <p role="status">{error||"读取版本…"}</p>;
  if(page===15)return <ExtensionCenter home={home} api={api} busy={busy} act={act} refresh={refresh} v3Data={data} reloadV3={reload} defaultFilter="all" v3Bridge={v3Bridge}/>;

  const pilotSkill=pilot?(skills.find(x=>x.id===m?.body.skill)||skills.find(x=>x.body.source===data.upstream_source||x.body.pinned)):null;
  const explicitSkillMissing=Boolean(!pilot&&form.skill&&form.skill!=="__none__"&&!skills.some(x=>x.id===form.skill));
  const rawMissingSkill=explicitSkillMissing?data.skills.find(x=>x.id===form.skill):null;
  const skill=pilot?pilotSkill:(form.skill==="__none__"||!form.skill?(isAssetMode?skills[0]||null:null):(skills.find(x=>x.id===form.skill)||null));
  const projectMismatch=Boolean(skill&&skill.body.project!=="*"&&skill.body.project!==studyProject);
  const canReuseM=Boolean(m&&m.body.status!=="registered"&&m.body.design&&m.body.implementations);
  const effectiveBinding=pilot?"pilot":!m?"none":!canReuseM?(form.binding==="derived"?"derived":"inspiration_only"):(form.binding||"reused");
  const defaultDesign=canReuseM&&effectiveBinding==="reused"?m.body.design:{sample:"全部非缺失观测",outcome:selOutcome,exposure:selExposure,sample_filter:selFilter,estimator:"Sen slope",assumptions:m?.body.assumptions||"仅描述性探索"};
  const tool=form.tool||Object.keys(m?.body.implementations||{})[0]||"Python";
  const currentDesignText=form.design!==undefined?form.design:show(defaultDesign);
  const currentSrc=form.src!==undefined?form.src:(effectiveBinding==="reused"?(m?.body.implementations?.[tool]||""):"");
  const isControlledSrc=Boolean(form.controlledSignature&&currentSrc&&currentSrc===form.controlledSignature&&tool==="Python");

  const update=(d,dirtyFlag=true)=>{
    pvSeq.current+=1;
    lock(null);
    setFormRaw(d,dirtyFlag);
  };
  const applyTemplate=()=>act(async()=>{
    const seq=++tplSeq.current;pvSeq.current+=1;lock(null);
    setTplState({busy:true,error:"",estimate:null});
    try{
      const body={
        ...(isAssetMode?{asset:{session_id:activeAsset.session_id,grant_id:activeAsset.grant_id,snapshot_id:activeAsset.snapshot_id}}:{batch:batch?.id}),
        outcome:selOutcome,exposure:selExposure,sample_filter:selFilter,estimator:"Sen slope",project:studyProject,skill:skill?.id,
      };
      const res=await api(path+"/template",body);
      if(seq!==tplSeq.current)return;
      setTplState({busy:false,error:"",estimate:res.resource_estimate||null});
      setFormRaw({
        explore:true,tool:"Python",controlledMode:true,design:show(res.design),src:res.program,
        checkBinding:res.check_binding,controlledSignature:res.program,
        specNotice:`已同步受控 Sen 模板（因变量 ${selOutcome} / 自变量 ${selExposure}${selFilter?` / 条件 ${selFilter}`:""}），可直接预演并批准执行。`,
      });
    }catch(e){
      if(seq===tplSeq.current)setTplState({busy:false,error:e.message||"带入模板失败",estimate:null});
      throw e;
    }
  });
  const twfeMethodRec=data?((twfeState.data?.method_id&&data.methods.find(x=>x.id===twfeState.data.method_id))||methods.find(x=>x.body.status==="registered")||null):null;
  const twfeSkillRec=data?((twfeState.data?.skill_id&&data.skills.find(x=>x.id===twfeState.data.skill_id))||skills.find(x=>x.body.source===data.upstream_source&&x.body.pinned)||null):null;
  const plan=()=>act(async()=>{
    if(isAssetTwfe){
      if(!activeAsset)throw Error("请先选择已授权数据资产");
      if(!twfeState.data?.mapping_valid)throw Error(twfeState.data?.mapping_error||"请先完成 13 列字段映射");
      if(!twfeMethodRec||!twfeSkillRec?.body.pinned)throw Error("缺少已登记方法或固定提交版 Stata for Economists");
      const seq=++pvSeq.current;
      const effMap=form.fieldMapping||twfeState.data.field_mapping;
      const request={
        asset:{session_id:activeAsset.session_id,grant_id:activeAsset.grant_id,snapshot_id:activeAsset.snapshot_id},
        method:twfeMethodRec.id,
        skill:twfeSkillRec.id,
        mode:"asset_twfe",
        goal:form.goal||`${activeAsset.dataset_name} · ${effMap.outcome||"TFP_LP"} ~ ${effMap["ln数字化转型"]||"ln数字化转型"}`,
        project:studyProject,
        seconds:45,
        attempts:1,
        lean:false,
        tools:["Stata","Python"],
        destination:"local",
        field_mapping:effMap,
      };
      const pvRes=await api(path+"/preview",request);
      if(seq!==pvSeq.current)return;
      lock({...pvRes,request});
      return;
    }
    if(explicitSkillMissing)throw Error("所选工作流版本已停用或不在当前可用列表，请重新选择工作流后预演");
    if(sameVarError)throw Error("因变量与解释变量不能为同一字段");
    if(controlledOn&&tplState.error)throw Error(tplState.error);
    if(controlledOn&&(!form.controlledSignature||!form.checkBinding))throw Error("受控参数仍在同步或未通过校验，请稍候或核对输入条件");
    const seq=++pvSeq.current;
    const parsedDesign=pilot?data.design:JSON.parse(currentDesignText);
    const programs=pilot?{}:(currentSrc.trim()?{[tool]:currentSrc}:(effectiveBinding==="reused"&&m?.body.implementations?.[tool]?{[tool]:m.body.implementations[tool]}:{[tool]:""}));
    const cb=!pilot&&(form.checkBinding||(parsedDesign.exposure&&parsedDesign.outcome?{
      mode:isControlledSrc?"controlled_a0":"declared",outcome:parsedDesign.outcome,exposure:parsedDesign.exposure,
      controls:parsedDesign.controls||[],sample_filter:parsedDesign.sample_filter||"",estimator:parsedDesign.estimator||"Sen slope",
    }:undefined));
    const resolvedBinding=pilot?undefined:(effectiveBinding==="none"?(form.parent?"derived":undefined):effectiveBinding);
    const sourceField=isAssetMode
      ?{asset:{session_id:activeAsset.session_id,grant_id:activeAsset.grant_id,snapshot_id:activeAsset.snapshot_id}}
      :{batch:batch.id};
    const request={...sourceField,method:m?m.id:null,skill:skill?skill.id:null,mode:pilot?"pilot":"explore",
      goal:form.goal||(isAssetMode?`${activeAsset?.dataset_name||"数据资产"} · ${selOutcome} ~ ${selExposure}`:"数字化转型与企业生产率的条件关联"),
      project:studyProject,seconds:45,attempts:pilot?1:2,lean:pilot&&!form.skip,tools:pilot?["Stata","Python"]:[tool],
      design:parsedDesign,programs,...(resolvedBinding?{binding:resolvedBinding}:{}),parent:form.parent,
      ...(cb?{check_binding:cb}:{})};
    const pvRes=await api(path+"/preview",request);
    if(seq!==pvSeq.current)return;
    lock({...pvRes,request});
  });
  const pendingSkill=v3Bridge?.state?.pendingSkill;
  const linkedCandidates=run?data.methods.filter(cm=>run.attempts.some(a=>a.id===cm.body.source)||cm.body.location===run.id):[];
  const canPreview=isAssetTwfe
    ?Boolean(!busy&&activeAsset&&!twfeState.busy&&twfeState.data?.mapping_valid&&!twfeState.data?.already_accepted&&twfeMethodRec&&twfeSkillRec?.body.pinned)
    :(!busy&&!explicitSkillMissing&&!sameVarError&&(!controlledOn||(!tplState.busy&&!tplState.error))
      &&(isAssetMode?Boolean(activeAsset&&selOutcome&&selExposure):Boolean(batch&&(pilot?Boolean(m):true))));

  return <div className="v3-methods">
    {page!==13?<Assets {...{data,send,api,act,busy,go,v3Bridge}}/>:id?<><div className="hd-bar"><button onClick={()=>{select("");read(null);reload()}}>返回研究</button>
      {run&&<><h2>{run.plan.goal}</h2><small>{states[run.state.phase]}{!run.plan.pilot&&run.plan.method_binding&&run.plan.method_binding!=="none"?` · ${bindingLabels[run.plan.method_binding]||run.plan.method_binding}`:""}</small>
      {run.plan.capability===TWFE_CAPABILITY
        ?<button className="push" onClick={()=>{
          update({sourceMode:"asset",assetMode:"asset_twfe",grantId:undefined,fieldMapping:undefined,method:run.plan.method||null,parent:undefined,specNotice:"",goal:undefined});
          select("");read(null);
        }}>用于新资产</button>
        :<button className="push" onClick={()=>{
          const nextTool=Object.keys(run.plan.tools||{})[0]||"Python";
          const d=run.plan.design||{};
          const isA=run.plan.source_kind==="asset"&&run.plan.asset;
          update({
            parent:id,explore:true,sourceMode:isA?"asset":"batch",assetMode:"explore",grantId:isA?run.plan.asset.grant_id:form.grantId,
            method:run.plan.method||null,skill:run.plan.skill||"__none__",tool:nextTool,
            outcome:d.outcome||selOutcome,exposure:d.exposure||selExposure,sampleFilter:d.sample_filter||"",
            controlledMode:Boolean(run.plan.check_binding?.mode==="controlled_a0"),
            goal:run.plan.goal,design:show(d),binding:run.plan.method?"derived":"none",src:"",checkBinding:null,controlledSignature:"",
            specNotice:"已带入原规格，请调整后重新预览。",
          });
          select("");read(null);
        }}>关联新规格</button>}
      {run.state.phase==="active"&&<button onClick={()=>send({action:"cancel",run:id})}>取消研究</button>}
      {run.state.phase==="active"&&<button onClick={()=>send({action:"revoke",run:id})}>撤销许可</button>}</>}</div>
      {run?.id===id&&(run.plan.capability===TWFE_CAPABILITY?<>
        {run.state.phase==="active"&&<Graph run={run} busy={busy} command={(action,node,note)=>send({action,node,note,run:id})}/>}
        <TwfeOutcome key={run.id} run={run} onNewAssetPlan={r=>{
          update({sourceMode:"asset",assetMode:"asset_twfe",grantId:undefined,fieldMapping:undefined,method:r.plan.method||null,parent:undefined,specNotice:"",goal:undefined});
          select("");read(null);
        }}/>
        {run.state.phase==="active"&&<Timeline run={run}/>}
      </>:<>
        {(run.state.phase==="active"||run.plan.pilot)&&<Graph run={run} busy={busy} command={(action,node,note)=>send({action,node,note,run:id})}/>}
        {Object.entries(run.state.nodes).filter(([k,n])=>!run.plan.pilot&&run.state.phase==="active"&&["failed","external"].includes(n.state)).map(([k,n])=>{
          const nodeRetrySrc=retrySrc[k]!==undefined?retrySrc[k]:(n.source||"");
          return <div key={k} className="v3-block">
            <p className="v3-feedback is-error">{k} · {n.error}</p><textarea aria-label="修改研究程序" value={nodeRetrySrc} onChange={e=>setRetrySrc(prev=>({...prev,[k]:e.target.value}))}/>
            <button disabled={!nodeRetrySrc.trim()} onClick={()=>send({action:"submit",node:k,run:id,source:nodeRetrySrc,parent:n.latest,design:run.plan.design})}>提交程序</button></div>;
        })}
        <Outcome key={run.id} {...{run,send,act,busy}}
          extraPanel={!(run.state.phase==="active"||run.plan.pilot)?<>
            {linkedCandidates.length>0&&<p className="v3-meta">关联候选：{linkedCandidates.map(cm=>`${cm.body.name} (V${cm.version} · ${status[cm.body.status]})`).join("；")}</p>}
            <Graph run={run} busy={busy} command={(action,node,note)=>send({action,node,note,run:id})}/>
            <Timeline run={run}/>
          </>:null}
          onModifySpec={r=>{
            const nextTool=Object.keys(r.plan.tools||{})[0]||"Python";
            const d=r.plan.design||{};
            const isA=r.plan.source_kind==="asset"&&r.plan.asset;
            update({
              parent:r.id,explore:true,sourceMode:isA?"asset":"batch",grantId:isA?r.plan.asset.grant_id:form.grantId,
              method:r.plan.method||null,skill:r.plan.skill||"__none__",tool:nextTool,
              outcome:d.outcome||selOutcome,exposure:d.exposure||selExposure,sampleFilter:d.sample_filter||"",
              controlledMode:Boolean(isA||r.plan.check_binding?.mode==="controlled_a0"),
              goal:r.plan.goal,design:show(d),binding:r.plan.method?"derived":"none",src:"",checkBinding:null,controlledSignature:"",
              specNotice:"已带入原口径，请修改后重新预览。",
            });
            select("");read(null);
          }}/>
        {(run.state.phase==="active"||run.plan.pilot)&&<Timeline run={run}/>}
      </>)}
    </>:<>
      <div className="hd-bar"><h1>计量研究</h1></div>
      {pendingSkill&&<div role="alertdialog" aria-label="确认应用工作流" className="v3-inline-confirm is-rollback">
        <p>是否切换工作流为「{pendingSkill.skillName} ({pendingSkill.skillVersion})」？当前数据与目标将保留。</p>
        <div className="hd-bar" style={{margin:0}}>
          <button className="primary" onClick={()=>{
            update({skill:pendingSkill.skillId,explore:!pendingSkill.isPilot,
              method:pendingSkill.isPilot?form.method:null,
              binding:pendingSkill.isPilot?"pilot":(form.method?(form.binding||"inspiration_only"):"none"),
              specNotice:`已切换工作流为「${pendingSkill.skillName}」。`});
            v3Bridge.clearPendingSkill();
          }}>确认切换</button>
          <button onClick={()=>v3Bridge.clearPendingSkill()}>保留原草稿</button>
        </div>
      </div>}
      <section className="v3-block">
        <div className="hd-bar" style={{justifyContent:"space-between",marginTop:0}}>
          <h2 style={{margin:0}}>{isAssetMode?"新建研究":pilot?"SPEC-01":"自主探索"}</h2>
          <div className="v3-pills" role="tablist" aria-label="选择研究数据来源">
            <button type="button" role="tab" aria-selected={isAssetMode} aria-pressed={isAssetMode}
              onClick={()=>update({sourceMode:"asset",method:null,explore:true,binding:"none",controlledMode:true,src:"",design:undefined,specNotice:""})}>从资产库选择</button>
            <button type="button" role="tab" aria-selected={!isAssetMode} aria-pressed={!isAssetMode}
              onClick={()=>update({sourceMode:"batch",controlledMode:false,src:"",design:undefined,specNotice:""})}>内置练习</button>
          </div>
        </div>

        {isAssetMode?(
          !activeAsset?<div className="v3-guide-box">
            <strong>暂无可用计算授权</strong>
            <p className="v3-meta" style={{margin:"4px 0 8px"}}>请导入数据并在「会话与委托」授予 compute 权限，现有草稿已保留。</p>
            {authorizedSources.some(s=>!s.eligible)&&<ul>{authorizedSources.filter(s=>!s.eligible).map(s=><li key={s.grant_id}>{s.dataset_name} V{s.version}：{s.ineligible_reason}</li>)}</ul>}
            <div className="hd-bar">
              {go&&<button type="button" className="primary" onClick={()=>go(0)}>去导入数据</button>}
              {go&&<button type="button" onClick={()=>go(3)}>去授权</button>}
              <button type="button" disabled={busy} onClick={()=>act(reload)}>刷新</button>
            </div>
          </div>:<>
            <div className="v3-spec-grid">
              <label>数据版本<select aria-label="选择已授权数据资产" value={activeAsset.grant_id} onChange={e=>update({grantId:e.target.value,outcome:undefined,exposure:undefined,fieldMapping:undefined,controlledMode:!isAssetTwfe})}>
                {authorizedSources.map(s=><option key={s.grant_id} value={s.grant_id} disabled={!s.eligible}>
                  {s.dataset_name} · V{s.version} ({s.allowed_columns.length} 列){!s.eligible?` [不可用: ${s.ineligible_reason}]`:""}
                </option>)}
              </select></label>
              <label>研究目标<input value={form.goal??(isAssetTwfe?`${activeAsset?.dataset_name||"企业面板"} · ${twfeState.data?.outcome_source||"TFP_LP"} ~ ${twfeState.data?.exposure_source||"ln数字化转型"}`:isAssetMode?`${activeAsset?.dataset_name||"企业面板"} · ${selOutcome} ~ ${selExposure}`:"数字化转型与企业生产率的条件关联")} onChange={e=>update({goal:e.target.value})}/></label>
              <label>项目<select aria-label="研究项目" value={studyProject} onChange={e=>update({project:e.target.value})}>
                <option value="SPEC-01">SPEC-01</option>
                <option value="SPEC-02">SPEC-02</option>
              </select></label>
            </div>
            <div className="hd-bar" style={{justifyContent:"space-between",margin:"4px 0 0"}}>
              <p className="v3-meta" style={{margin:0}}>
                V{activeAsset.version} · 主键 {activeAsset.key_fields.join(", ")} · {activeAsset.key_filters?.length?`范围 ${fmtKeyFilters(activeAsset.key_filters)} · `:""}只算不取 · 获准列：{activeAsset.allowed_columns.join("、")}
              </p>
              <div className="v3-pills" role="group" aria-label="选择资产分析模式">
                <button type="button" aria-pressed={!isAssetTwfe} onClick={()=>update({assetMode:"explore",controlledMode:true,src:"",specNotice:""})}>Sen 探索</button>
                <button type="button" aria-pressed={isAssetTwfe} onClick={()=>update({assetMode:"asset_twfe",controlledMode:false,fieldMapping:undefined,src:"",specNotice:""})}>双向固定效应</button>
              </div>
            </div>
          </>
        ):<>
          <div className="hd-bar">
            <span>{batch?`内置样本 · ${batch.id.slice(0,8)} (${(batch.body.columns||[]).length} 列)`:"未导入内置样本"}</span>
            {batch?<button onClick={()=>send({action:"close",id:batch.id})}>结束批次</button>
              :<button className="primary" onClick={()=>act(async()=>{await api(path+"/import",{});await reload()})}>导入样本</button>}
          </div>
          {batch&&<div className="v3-spec-grid" style={{marginTop:6}}>
            <label>研究目标<input value={form.goal??"数字化转型与企业生产率的条件关联"} onChange={e=>update({goal:e.target.value})}/></label>
            <label>项目<select aria-label="研究项目" value={studyProject} onChange={e=>update({project:e.target.value})}>
              <option value="SPEC-01">SPEC-01</option>
              <option value="SPEC-02">SPEC-02</option>
            </select></label>
          </div>}
        </>}

        {(isAssetMode?Boolean(activeAsset):(batch&&(pilot?Boolean(m):true)))&&isAssetTwfe&&<TwfeConfigSection
          asset={activeAsset}
          twfeState={twfeState}
          mapping={form.fieldMapping}
          onMappingChange={(role,val)=>{
            const base=form.fieldMapping||twfeState.data?.field_mapping||twfeState.data?.mapping_suggested||{};
            update({fieldMapping:{...base,[role]:val}});
          }}
          methodRec={twfeMethodRec}
          skillRec={twfeSkillRec}
          preview={preview}
          onPreview={plan}
          onApprove={()=>send({action:"approve",request:preview.request,expected:preview.expected},r=>{
            update({parent:undefined,specNotice:""},false);select(r.id);
          })}
          canPreview={canPreview}
          busy={busy}
        />}
        {(isAssetMode?Boolean(activeAsset):(batch&&(pilot?Boolean(m):true)))&&!isAssetTwfe&&<>
        {!isAssetMode&&<div className="hd-bar">
          {methods.length>0&&<select aria-label="选择方法" value={m?.id||"__none__"} onChange={e=>{
            if(e.target.value==="__none__"){update({method:null,explore:true,binding:"none",src:"",design:undefined,specNotice:""});return;}
            const nextM=methods.find(x=>x.id===e.target.value);
            const nextTool=Object.keys(nextM?.body.implementations||{})[0]||"Python";
            const nextCanReuse=Boolean(nextM&&nextM.body.status!=="registered"&&nextM.body.design&&nextM.body.implementations);
            update({
              method:e.target.value,tool:nextTool,explore:nextM?.body.status!=="registered",controlledMode:false,
              skill:nextM?.body.status==="registered"?undefined:form.skill,
              binding:nextCanReuse?"reused":"inspiration_only",design:undefined,
              src:nextCanReuse?(nextM.body.implementations[nextTool]||""):"",specNotice:"",
            });
          }}>
            {methods.map(x=><option key={x.id} value={x.id}>{itemName(x)} · V{x.version} ({status[x.body.status]})</option>)}
            <option value="__none__">不指定基准方法</option>
          </select>}
          {m?.body.status==="registered"&&<button onClick={()=>{
            const nextExplore=!form.explore;
            update({explore:nextExplore,controlledMode:false,skill:nextExplore?form.skill:undefined,binding:nextExplore?"inspiration_only":"pilot",design:undefined,src:"",specNotice:""});
          }}>{pilot?"改为探索":"固定规格"}</button>}
        </div>}
        {explicitSkillMissing&&<div role="alert" className="v3-feedback is-error">所选工作流已失效，请重新选择或改用通用探索。</div>}
        {projectMismatch&&<div role="alert" className="v3-feedback is-error">工作流「{itemName(skill)}」仅适用 {skill.body.project}，与 {studyProject} 不符。</div>}
        {pilot?<><p className="v3-meta">双向固定效应 · 企业聚类 · Stata 与 Python 并行</p>
        <label><input type="checkbox" checked={!form.skip} onChange={()=>update({skip:!form.skip})}/> Lean · 残差化斜率唯一性</label></>:<>
        <div className="v3-spec-divider">
          <div className="v3-spec-grid">
            <label>因变量<select aria-label="因变量" value={selOutcome} onChange={e=>update({outcome:e.target.value,controlledSignature:"",checkBinding:null})}>
              {numericCols.map(c=><option key={c.name} value={c.name}>{c.name}{c.unit?` · ${c.unit}`:""}</option>)}
            </select></label>
            <label>解释变量<select aria-label="核心自变量" value={selExposure} onChange={e=>update({exposure:e.target.value,controlledSignature:"",checkBinding:null})}>
              {numericCols.map(c=><option key={c.name} value={c.name}>{c.name}{c.unit?` · ${c.unit}`:""}</option>)}
            </select></label>
            <label>样本筛选<input aria-label="样本过滤条件" placeholder={colNames.includes("period")?"例如 period >= 2020…":"例如 year >= 2019…"} value={selFilter} onChange={e=>update({sampleFilter:e.target.value,controlledSignature:"",checkBinding:null})}/></label>
          </div>
          {sameVarError&&<div role="alert" className="v3-feedback is-error" style={{marginTop:8}}>因变量与解释变量不能相同。</div>}
          {tplState.error&&!sameVarError&&<div role="alert" className="v3-feedback is-error" style={{marginTop:8}}>{tplState.error}</div>}
          <div className="v3-spec-bar">
            <span>
              Sen 斜率 1.0（仅描述）
              {tplState.busy?" · 测算中…":tplState.estimate?` · 有效 ${tplState.estimate.valid_obs} 行 · 最多 ${tplState.estimate.max_pairs} 对`:""}
              {!isControlledSrc&&currentSrc.trim()?" · 自编脚本（仅人工核对）":""}
            </span>
            <div className="hd-bar" style={{margin:0}}>
              <select aria-label="选择工作流" value={explicitSkillMissing?form.skill:(skill?.id||"__none__")} onChange={e=>update({skill:e.target.value})}>
                {explicitSkillMissing&&<option value={form.skill} disabled>已停用：{rawMissingSkill?itemName(rawMissingSkill):form.skill.slice(0,8)}</option>}
                {skills.map(x=><option key={x.id} value={x.id}>{itemName(x)} ({x.body.version||`V${x.version}`})</option>)}
                <option value="__none__">通用探索</option>
              </select>
              {!(controlledOn&&isControlledSrc)&&<button type="button" disabled={busy||sameVarError} onClick={applyTemplate}>套用模板</button>}
              <button type="button" disabled={busy} onClick={()=>{
                if(controlledOn)update({controlledMode:false,checkBinding:null,controlledSignature:"",specNotice:"已切换为自编脚本（仅人工核对）。"});
                else update({controlledMode:true,specNotice:""});
              }}>{controlledOn?"自编脚本":"受控模板"}</button>
            </div>
          </div>
        </div>
        {!isAssetMode&&m&&<div className="hd-bar">
          <label>绑定<select aria-label="方法绑定模式" value={effectiveBinding} onChange={e=>{
            const nextB=e.target.value;
            if(nextB==="reused"&&canReuseM){
              const rTool=Object.keys(m.body.implementations)[0]||"Python";
              update({binding:"reused",controlledMode:false,tool:rTool,design:show(m.body.design),src:m.body.implementations[rTool]||"",controlledSignature:"",checkBinding:null,specNotice:""});
            }else{
              const sameAsOld=currentSrc===(m.body.implementations?.[tool]||"");
              update({binding:nextB,controlledMode:false,src:sameAsOld?"":currentSrc,specNotice:sameAsOld?"已清空旧程序，请编写新程序。":""});
            }
          }}>
            {canReuseM&&<option value="reused">原样复用</option>}
            <option value="derived">关联派生</option>
            <option value="inspiration_only">仅供参考</option>
          </select></label>
          <select aria-label="运行插件" value={tool} onChange={e=>{
            const nextTool=e.target.value;
            if(effectiveBinding==="reused"&&canReuseM&&!m.body.implementations?.[nextTool]){
              update({tool:nextTool,binding:"derived",src:"",controlledSignature:"",specNotice:"已更换插件，请重新编写程序。"});
            }else if(effectiveBinding==="reused"&&canReuseM){
              update({tool:nextTool,src:m.body.implementations[nextTool]||"",controlledSignature:"",specNotice:""});
            }else{
              update({tool:nextTool,src:"",controlledSignature:"",specNotice:""});
            }
          }}>{[...Object.keys(data.tools),...heads(data.plugins).filter(x=>x.body.enabled).map(x=>x.id)].map(k=><option key={k} value={k}>{data.plugins.find(x=>x.id===k)?.body.manifest.name||k}</option>)}</select>
        </div>}
        {form.specNotice&&<p className="v3-feedback">{form.specNotice}</p>}
        <details className="v3-advanced">
          <summary>高级</summary>
          <p className="v3-meta">工作流：{skill?itemName(skill):"无"} · 绑定：{controlledOn?(form.checkBinding&&isControlledSrc?"受控模板":"待同步"):"自定义"} · 检查：{skill?.body.checks?.join("、")||"无"}</p>
          <textarea aria-label="探索规格" value={currentDesignText} onChange={e=>{
            const nextD=e.target.value;
            if(effectiveBinding==="reused"&&canReuseM&&nextD!==show(m.body.design)){
              const sameAsOld=currentSrc===(m.body.implementations?.[tool]||"");
              update({design:nextD,controlledMode:false,binding:"derived",src:sameAsOld?"":currentSrc,controlledSignature:"",specNotice:"规格已改：切换为关联派生。"});
            }else{
              update({design:nextD,controlledMode:false,controlledSignature:"",checkBinding:null});
            }
          }}/>
          <textarea aria-label="分析程序" placeholder="编写分析程序，或使用受控模板" value={currentSrc} onChange={e=>{
            const nextS=e.target.value;
            if(effectiveBinding==="reused"&&canReuseM&&nextS!==(m.body.implementations?.[tool]||"")){
              update({src:nextS,controlledMode:false,binding:"derived",controlledSignature:"",specNotice:"程序已改：切换为关联派生。"});
            }else{
              update({src:nextS,controlledMode:false,controlledSignature:"",checkBinding:null});
            }
          }}/>
        </details></>}
        {!preview&&<div className="hd-bar">
          <button type="button" className="primary" disabled={!canPreview} onClick={plan}>预览</button>
        </div>}
        {preview&&(()=>{
          const pvKey=fmtKeyFilters(preview.plan.asset?.key_filters||(preview.plan.asset?.grant_id===activeAsset?.grant_id?activeAsset?.key_filters:null));
          const pvEst=preview.plan.design?.estimator==="Sen slope"?"Sen 斜率 1.0":(preview.plan.design?.estimator||"Sen 斜率 1.0");
          const pvRe=preview.plan.resource_estimate;
          const pvHasFilter=Boolean((preview.plan.design?.sample_filter||"").trim());
          return <div className="v3-preview-card is-valid" aria-label="研究执行计划预演">
            <div className="v3-preview-top">
              <h2 style={{margin:0}}>研究执行计划 · {preview.plan.design?.outcome} ← {preview.plan.design?.exposure||"—"}</h2>
              <div className="hd-bar" style={{margin:0}}>
                <button type="button" className="primary" disabled={busy} onClick={()=>send({action:"approve",request:preview.request,expected:preview.expected},r=>{
                  update({parent:undefined,specNotice:""},false);select(r.id);
                })}>批准并运行</button>
                <button type="button" disabled={!canPreview} onClick={plan}>更新预览</button>
              </div>
            </div>
            <div className="v3-preview-summary">
              <span>{preview.plan.source_kind==="asset"?`${preview.plan.asset?.dataset_name} V${preview.plan.asset?.snapshot_version}`:"内置数据"} · {pvKey?`授权 ${pvKey}`:preview.plan.asset?.materialized_rows?`授权 ${preview.plan.asset.materialized_rows} 行`:"全量样本"} · {preview.plan.design?.sample_filter||"无附加筛选"} · {pvEst} · 本机限 {preview.plan.limits?.seconds||45}s</span>
              {pvRe&&<span>{pvHasFilter?`筛选 ${pvRe.filtered_rows} 行`:`授权 ${pvRe.filtered_rows} 行`} · 有效 {pvRe.valid_obs} 行 · 最多 {pvRe.max_pairs} 对（删缺失）</span>}
            </div>
            <Evidence title="计划详情" value={preview.plan}/>
          </div>;
        })()}
        </>}
      </section>
      <h2>研究记录</h2>
      {!data.runs.length&&<p className="muted">暂无计量运行记录。</p>}
      {data.runs.map(r=><button key={r.id} className="hd-row" onClick={()=>select(r.id)}>
        <span>{r.goal}<small style={{display:"block"}}>{r.method_name||""}{r.skill_name?` · ${r.skill_name}`:""}{r.method_binding&&r.method_binding!=="none"?` · ${bindingLabels[r.method_binding]||r.method_binding}`:""}</small></span>
        <small>{new Date(r.date).toLocaleString()} · {r.capability===TWFE_CAPABILITY?(r.twfe_quarantined?"已隔离":r.twfe_match===true?"双引擎一致":states[r.phase]):(r.check_pass_status==="旧记录口径冲突"?"旧记录口径冲突":states[r.phase])}</small>
      </button>)}
    </>}
  </div>;
}
export const tabName=page=>routes[page];
