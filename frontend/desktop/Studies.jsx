import React,{useEffect,useRef,useState} from "react";
import {Icon} from "./icons.jsx";
import "./study.css";

const examples={demo:"双目标 · 基准",unknown:"可行性未知",conflict:"新增冲突 X",public:"湘潭 · 制度记录",firm:"企业工序",ols:"批量计量",theory:"纯理论 · Lean",archive:"湘潭 · 规划沿革"};
const theory={definition:"对象与定义",assumption:"可行集与偏好假设",proposition:"待检验命题",alternative:"备择解释",reject:"可证伪条件",boundary:"适用边界",pool:"跨主体合并依据"};
import {Library,Steps,Formula,Draft,Dialog,Counts,states as names} from "./StudyDesk.jsx";
import {Weights,Predictions} from "./StudyPlots.jsx";
function save(name,content){
  const a=document.createElement("a");
  a.download=name;a.href=URL.createObjectURL(new Blob([content]));
  a.click();setTimeout(()=>URL.revokeObjectURL(a.href),2000);
}
import {Design,Experiments,Protocol,Grid} from "./StudyDesign.jsx";
function Result({mark,step,task,spec,onTrace,onReveal,validation,onClaim,stale,invalid}){
  const [labels,label]=useState({});
  const [claim,state]=useState({claim:"",against:"",scope:"",items:[spec.items[0]]});
  const [saved,snapshot]=useState(JSON.stringify(claim));
  useEffect(()=>{mark((!validation&&Object.values(labels).some(Boolean))||saved!==JSON.stringify(claim))},[labels,validation,saved,claim]);
  const finite=task.results.finite,proof=task.results.lean||task.results.theory;
  return <>
    <div className="study-page" hidden={step!==3}><section className="panel">
      <div className="study-title" role="status"><h2>{spec.config.theory_only?"纯理论验证":"目标权重"}</h2><span className="badge">{stale?"历史 · ":""}{names[task.state]}</span></div>
      {!spec.config.theory_only&&<Weights task={task} spec={spec} onTrace={onTrace}/>}
    </section>
    <section className="panel"><h2>有限排序与证明</h2>
      {Object.entries(spec.theorems||{}).map(([id,text])=><p key={id}>{id}　{text}　<strong>{proof?.statements.includes(id)?(invalid?.includes(id)?"历史通过，依赖已变化":stale?"历史通过":"已证明"):spec.registry?.scope.includes(id)?"无通过回执":"未选"}</strong></p>)}
      <p className="muted">仅证明上述数学命题。端点回代验证可行性，界限、现实假设和研究者填写的命题须另外核对。</p>
      {finite&&<><p>{finite.status}　{finite.constant?"常数效用可行，弱比较无辨别力。":""}
      {Object.entries(finite.utility||{}).map(([a,u])=>a+" = "+u).join("，")}</p>
      {finite.cycle&&<><Grid records={finite.cycle.map(r=>({事件:r.event,较优:r.chosen,关系:r.strict?"严格优于":"不劣于",比较:r.other,依据:r.basis}))}/><button onClick={()=>onTrace(finite.cycle)}>查看严格矛盾环</button></>}</>}
      <p>{spec.proof}{spec.config.lean&&" · "+(proof&&stale?"历史回执，须复核":proof?.status||"没有通过凭据")}</p>
      {proof&&<details><summary>命题、依赖与见证</summary><pre>{proof.tool+"\n"+proof.log+"\n"+proof.source}</pre></details>}
      {task.results.python&&<p>Python　{task.results.python.status}</p>}
      {task.results.ols&&<p>Python OLS　斜率 {task.results.ols.slope}　截距 {task.results.ols.intercept}　样本 {task.results.ols.n} 行</p>}
      {task.results.stata&&<><p>Stata　{task.results.stata.interpretation}</p><Grid records={task.results.stata.terms}/><p>Holm 校正　截距 {task.holm?.stata_intercept??"无有效值"}　斜率 {task.holm?.stata_slope??"无有效值"}</p></>}
      {["failed","cancelled","interrupted"].includes(task.state)&&<p className="study-warning">该次计划未完成。核查下方记录，修正后新建修订、预演并重新批准。</p>}
      {task.log.some(r=>r.trace)&&<details><summary>各项样本与比较</summary>
        <p>失败或中断项仅列计划范围。输入摘要覆盖全表主键，预测与反事实另列。</p>
        {task.log.filter(r=>r.trace).map(({run_id,item,trace:t})=><details key={run_id}><summary>{item} · {t.sample==="不适用"?"经验样本不适用":t.input_count+" 行输入 · "+t.events.length+" 事件 · "+t.rows.length+" 行分析"}</summary>
          <p>子运行 {run_id}　样本 {t.sample}</p>
          {t.pairs.length>0&&<Grid records={t.pairs.map(x=>({事件:x.event,实选:x.chosen,替代:x.other,行号:x.rows}))}/>}
          <p>留出 {t.holdout.map(x=>x.row).join("、")||"无"}　反事实 {t.counter.map(x=>x.row).join("、")||"无"}</p>
          {t.rows.length>0&&<button onClick={()=>onTrace([t])}>回查参与行</button>}</details>)}
      </details>}
      {task.log.filter(r=>r.item==="stata"&&r.error?.includes("ConversionSyntax")).map(r=>
        <p key={r.run_id} className="study-warning">Stata 回归无法将输入转换为十进制数。请核对 {spec.analysis?.x}、{spec.analysis?.y} 的参与行，将能精确表示的分数改为等值小数，核实后新建修订。原始错误见下方记录。</p>)}
      <details><summary>全部尝试与错误</summary><Grid records={task.log.map(r=>({运行:r.run_id,任务:r.item,状态:names[r.state],原因:r.error||"",结束:r.ended}))}/></details>
    </section>
    </div><div hidden={step!==4}>
    {(!stale||validation)&&task.state==="completed"&&<section className="panel"><h2>留出与研究主张</h2>
      <p>{spec.config.theory_only?"纯理论 · 留出与经验样本不适用":(validation?.status||"未验证")+" · "+spec.config.rule}</p>
      <Predictions result={task.results["weights:0"]} spec={spec} validation={validation} onTrace={onTrace}/>
      {spec.exposure?.blocked?.length>0&&<p className="study-warning">留出样本已有接触或历史依据不足，不能再次计分。</p>}
      {validation?<><p>集合覆盖 {validation.hits}/{validation.n} · 唯一正确 {validation.unique_hits}/{validation.n} · 全菜单平均 {validation.baseline_mean} · 平均集合大小 {validation.mean_size} · 无法判定 {validation.ambiguous}</p><details><summary>计分明细与基线覆盖</summary><Grid records={validation.rows}/></details></>:
      !stale&&!spec.exposure?.blocked?.length&&Object.keys(spec.data.menus).length>0&&Object.keys(task.results["weights:0"].predictions).length>0&&<>
        <div className="study-form">{Object.entries(spec.data.menus).map(([e,m])=><label key={e}>{e} 实选
          <select value={labels[e]||""} onChange={ev=>label({...labels,[e]:ev.target.value})}><option value="">暂不揭示</option>
            {Object.keys(m).map(k=><option key={k}>{k}</option>)}</select></label>)}</div>
        <button disabled={Object.keys(spec.data.menus).some(e=>!labels[e])} onClick={()=>confirm("将永久记录首次揭示，继续吗？")&&onReveal(labels)}>提交首次揭示</button></>}
      {!stale&&<><h3>研究主张与依据</h3><div className="study-form">{Object.entries({claim:"研究主张",scope:"适用范围",against:"反向证据",unverified:"尚未核实"}).map(([k,t])=>
        <label key={k}>{t}<input value={claim[k]||""} onChange={e=>state({...claim,[k]:e.target.value})}/></label>)}</div>
      <h3>选择支持项</h3><div className="actions">{spec.items.map(k=><label key={k}><input type="checkbox" checked={claim.items.includes(k)}
        onChange={e=>state({...claim,items:e.target.checked?[...claim.items,k]:claim.items.filter(x=>x!==k)})}/>{k}</label>)}</div>
      <div className="actions"><label><input type="checkbox" checked={!!claim.accept} onChange={e=>state({...claim,accept:e.target.checked})}/> 本人接纳此运行作为记录依据</label>
      <button className="primary" disabled={!claim.items.length} onClick={()=>{onClaim(claim,()=>{const next={...claim,accept:false};snapshot(JSON.stringify(next));state(v=>v===claim?next:v)})}}>记录主张与运行依据</button></div></>}
    </section>}
    </div>
  </>
}
export function Studies({api,meta,dirty}){
  const [index,setIndex]=useState(),[cfg,setCfg]=useState(),[project,setProject]=useState();
  const [preview,setPreview]=useState(),[busy,setBusy]=useState(false),[error,setError]=useState("");
  const [focus,trace]=useState([]),[person,setPerson]=useState(""),[version,setVersion]=useState();
  const [notes,mark]=useState(false);
  const [filter,filterBy]=useState("全部");
  const [edited,changed]=useState(false);
  const [step,setStep]=useState(0);
  const positions=useRef({}),restore=useRef(null);
  React.useLayoutEffect(()=>{
    if(restore.current==null)return;
    const main=document.getElementById("main");
    main.scrollTop=restore.current;
    restore.current=null;
  });
  function move(to,reset=false){
    const main=document.getElementById("main");
    if(reset)positions.current={};
    else positions.current[step]=main.scrollTop;
    restore.current=positions.current[to]||0;
    if(step===to)main.scrollTop=restore.current;
    setStep(to);
  }
  function home(){
    if((edited||notes)&&!confirm("放弃未保存的编辑？"))return;
    mark(false);setCfg(null);setProject(null);setError("");setPreview(null);changed(false);move(0,true)
  }
  const rows=project?.records||[],plans=rows.filter(r=>r.kind==="v1_project");
  const rev=plans.find(r=>r.id===version)||plans.at(-1);
  const latest=kind=>rows.findLast(r=>r.kind==="v1_"+kind&&r.body.revision===rev?.id);
  const task=latest("attempt")?.body,approved=project?.confirmed,active=["queued","running","cancelling"].includes(task?.state);
  const stale=project&&(rev?.id!==project.current?"历史修订 · 后续理论或输入已有更新":project.stale);
  const spec=preview?.spec??(edited?null:rev?.body.spec);
  const change=part=>{setCfg({...cfg,...part});setPreview(null);changed(true);trace([]);setError("")};
  const setGoal=(i,part)=>change({goals:cfg.goals.map((g,j)=>j===i?{...g,...part}:g)});
  const load=async()=>setIndex(await api("/studies"));
  async function act(fn){
    if(busy)return;
    setBusy(true);setError("");
    try{await fn()}catch(e){setError(e.message)}finally{setBusy(false)}
  }
  function fresh(key){
    if(edited&&!confirm("舍弃当前未冻结的草稿？"))return;
    move(0,true);setCfg(structuredClone(index.templates[key]));changed(false);setProject(null);setVersion(null);trace([]);setError("");setPreview(null)
  }
  async function open(id,action){
    const data=await api("/studies/"+id);
    const ready=data.records.some(r=>r.kind==="v1_attempt"&&r.body.revision===data.current);
    move(["claim","validate"].includes(action)?4:action==="access"?2:ready?3:2,true);
    setProject(data);setVersion(data.current);
    setCfg(data.records.find(r=>r.id===data.current).body.spec.config);
    setPreview(null);changed(false);trace([]);
  }
  function send(action,extra={},success){
    act(async()=>{
      const r=await api("/studies/"+(project?.project||"new"),{action,revision:rev?.id,...extra});
      success?.();
      await open(r.project,action);await load();
    })
  }
  useEffect(()=>{act(load)},[]);
  useEffect(()=>{
    dirty.current=edited||notes;
    const warn=e=>{if(edited||notes){e.preventDefault();e.returnValue=true}};
    window.addEventListener("beforeunload",warn);
    return ()=>{dirty.current=false;window.removeEventListener("beforeunload",warn)}
  },[edited,notes]);
  useEffect(()=>{
    if(!active)return;
    let live=true,timer;
    async function poll(){
      try{
        const next=await api("/studies/"+project.project);
        if(live)setProject(next)
      }catch(e){if(live)setError(e.message)}
      if(live)timer=setTimeout(poll,700)
    }
    timer=setTimeout(poll,500);
    return ()=>{live=false;clearTimeout(timer)}
  },[active,project?.project]);
  function field(key,text){
    return <label>{text}<input value={cfg[key]||""} onChange={e=>change({[key]:e.target.value})}/></label>
  }
  useEffect(()=>{
    if(error)document.querySelector(".study [role=alert]")?.focus()
  },[error]);
  function correct(){
    const row=error.match(/第 (\d+) 行/);
    const data=/行|列|方案/.test(error),goal=/目标|尺度|字段/.test(error);
    move(data?0:goal?1:2,true);setError("");
    requestAnimationFrame(()=>{
      const el=document.querySelector(data?".prepare textarea":goal?".study-goal input":".study input[type=number]");
      if(!el)return;
      if(data)el.closest("details").open=true;
      el.focus();
      if(row){
        const start=el.value.split("\n").slice(0,Number(row[1])-1).join("\n").length+1;
        el.setSelectionRange(start,el.value.indexOf("\n",start)<0?el.value.length:el.value.indexOf("\n",start));
      }
    });
  }
  const resultVisible=!!task&&!edited&&!preview;
  const draft=!project||edited;
  const max=resultVisible&&!active?4:resultVisible?3:2;
  return <div className="study">
    {error&&<p className="study-warning" role="alert" tabIndex={-1}>{error} <button className="quiet" onClick={correct}>返回修正</button></p>}
    <fieldset disabled={busy} aria-busy={busy}>
    {!index&&!error&&<p role="status">正在读取项目…</p>}
    {index&&!cfg&&<Library api={api} index={index} examples={examples} fresh={fresh} open={id=>act(()=>open(id))}/>}
    {cfg&&<>
    <div className="study-top" data-long={cfg.title.length>65||spec?.data.incomplete?.length>6}>
    <div className="study-head">
      <button className="quiet" onClick={home}><Icon name="left" size={17}/>项目列表</button>
      <h1>{cfg.title||"未命名研究"}</h1>
      {project&&<><select aria-label="理论修订" value={rev.id} onChange={e=>{
        if((edited||notes)&&!confirm("切换后放弃未冻结草稿？"))return;
        const r=plans.find(r=>r.id===e.target.value);
        mark(false);move(rows.some(x=>x.kind==="v1_attempt"&&x.body.revision===r.id)?3:2,true);setVersion(r.id);setCfg(r.body.spec.config);changed(false);setPreview(null);trace([])
      }}>{plans.map(r=><option key={r.id} value={r.id}>R{r.version} · {r.body.spec.config.title}</option>)}</select>
      <button disabled={edited||active} onClick={()=>act(async()=>{const r=await api("/studies/"+project.project+"/bundle?revision="+rev.id);
        save("研究证据-R"+rev.version+".zip",Uint8Array.from(atob(r.zip),c=>c.charCodeAt(0)))})}>{rev.id===project.current?"导出最新证据包":"导出历史证据 R"+rev.version}</button></>}
    </div>
    <div className="meta-line"><div className="study-meta">
      <span>{cfg.theory_only?"纯理论":cfg.synthetic?"虚构演示":"公开资料"}</span>
      {!cfg.theory_only&&<><span>{cfg.seen?"已查看":"申报未查看"}</span>
        <span>{cfg.seen||cfg.synthetic||spec?.exposure?.known?"非独立验证":"独立性待核"}</span></>}
      {spec?.data.incomplete?.length>0&&<span>资料不完整 · {spec.data.incomplete.join("、")}</span>}
      {stale&&<span className="obsolete">已过期 · {stale} · {edited?"修订草稿":"本版仅供查阅"}</span>}
      {draft&&<span>{preview?"预演待冻结":"未冻结"}</span>}
      {busy&&<span role="status">处理中…</span>}
    </div>
    <div className="version-tools">
    {resultVisible&&active&&<button className="destructive" onClick={()=>send("cancel")}>取消计划</button>}
    {!edited&&!preview&&project&&<div className="rev-tools"><button className="quiet" disabled={active} onClick={()=>{if(notes&&!confirm("放弃未保存的编辑？"))return;mark(false);move(0,true);const t=index.templates.demo;change({...t,...cfg,stop:t.stop,rule:t.rule,family:t.family,certificate:cfg.theory_only?false:(cfg.certificate??true)})}}>新建修订</button>
      <button className="quiet" onClick={()=>act(()=>open(project.project))}>刷新记录</button></div>}
    </div></div>
    <Steps step={step} move={move} max={max}/>
    </div>
    <section className="panel prepare" hidden={step!==0}>
      <fieldset disabled={!draft}>
      <h2>研究资料</h2>
      <div className="study-form">{field("title","项目名")}{field("group","稳定偏好组")}
        <label>资料范围<select value={String(cfg.synthetic)} onChange={e=>change({synthetic:e.target.value==="true"})}>
          <option value="true">虚构练习</option><option value="false">A0 公开资料</option></select></label>
      </div>
      {!cfg.theory_only&&<>
      <div className="data-tools"><div className="actions">
        <button className="quiet" onClick={()=>save("决策模板.csv","\ufeff"+cfg.csv)}>下载可编辑模板</button>
        <label>导入决策 CSV<input type="file" accept=".csv" onChange={e=>{const f=e.target.files[0];if(f)act(async()=>change({csv:await f.text(),snapshot:null}))}}/></label>
        {meta&&<button onClick={()=>act(async()=>{const d=await api("/studies/source/"+meta.snapshot_id);change({snapshot:d.snapshot,csv:d.csv,synthetic:d.synthetic})})}>使用当前快照 · {meta.name}</button>}
      </div>
      <div className="actions"><label>已发布 A0 主库快照 ID<select id="study-master"><option value="">选择已发布的 D2 主库</option>{index.masters.map(d=><option key={d.snapshot_id} value={d.snapshot_id}>{d.name} · V{d.version} · {d.snapshot_id.slice(0,8)}</option>)}</select></label>
        <button onClick={()=>act(async()=>{const id=document.getElementById("study-master").value;if(!id)throw Error("请先选择主库");const d=await api("/studies/source/"+encodeURIComponent(id));change({snapshot:d.snapshot,csv:d.csv,synthetic:d.synthetic})})}>绑定主库</button></div></div>
      <details><summary>查看或修改原始表 · {cfg.snapshot?"已绑定快照":"项目内副本"}</summary>
        <textarea aria-label="选择数据" rows={10} wrap="off" value={cfg.csv} onChange={e=>change({csv:e.target.value,snapshot:null})}/>
        <p>每行一项完整方案。留出或反事实选择填写未知，反事实不计分。原始列名需对应下列目标，缺值留空。修改内容会解除快照绑定。</p></details>
      </>}
      </fieldset>
      {!cfg.theory_only&&<Draft csv={cfg.csv} goals={cfg.goals}/>}
      {cfg.theory_only&&<p>纯理论研究无需决策表。下一步请核对定义，在计划中选取 Lean 命题。</p>}
      <div className="next-step"><button className="primary" onClick={()=>move(1)}>核对目标与假设<Icon name="right" size={16}/></button></div>
    </section>
    <section className="panel mapping" hidden={step!==1}>
      <fieldset disabled={!draft}>
      {!cfg.theory_only&&<>
      <h2>最终目标映射</h2>
      <Formula goals={cfg.goals}/>
      {cfg.goals.map((g,i)=><div className="study-goal" key={i}>
        <label>字段<input title={g.field} value={g.field} onChange={e=>setGoal(i,{field:e.target.value})}/></label>
        <label>测量依据与代理假设<input placeholder="填写测量依据…" value={g.measurement||""} onChange={e=>setGoal(i,{measurement:e.target.value})}/></label>
        <label>单位<input value={g.unit} onChange={e=>setGoal(i,{unit:e.target.value})}/></label>
        <label>方向<select value={g.sign} onChange={e=>setGoal(i,{sign:Number(e.target.value)})}><option value="1">收益 ↑</option><option value="-1">成本 ↓</option></select></label>
        <label>除以尺度<input value={g.scale} onChange={e=>setGoal(i,{scale:e.target.value})}/></label>
        {cfg.goals.length>2&&<button onClick={()=>change({goals:cfg.goals.filter((_,j)=>j!==i)})}>移除</button>}
      </div>)}
      {cfg.goals.length<5&&<button onClick={()=>change({goals:[...cfg.goals,{field:"",unit:"",scale:"1",sign:1}]})}>添加目标</button>}
      <details><summary>选择权限与财政依据</summary>
        <p>逐行约束仍以决策表为准。此处记录共同依据及人工判断，程序不推定选择权或核算财政净额。</p>
        <div className="study-form">{Object.entries({authority:"决策权限依据",budget:"财政口径与约束",unit:"预算单位",source:"文件及来源位置"}).map(([k,t])=>
          <label key={k}>{t}<input value={cfg.checks?.[k]||""} onChange={e=>change({checks:{...cfg.checks,[k]:e.target.value}})}/></label>)}
          <label>人工核验状态<select value={cfg.checks?.state||"待核"} onChange={e=>change({checks:{...cfg.checks,state:e.target.value}})}><option>待核</option><option>存在争议</option><option>人工核对</option></select></label>
        </div></details>

</>}
      <label>引用冻结理论<select value={cfg.reference||""} onChange={e=>{
        const ref=index.references.find(x=>x.revision===e.target.value);
        change(ref?{reference:ref.revision,theory:ref.theory,definitions:ref.definitions}:{reference:null})
      }}><option value="">独立编辑（解除引用）</option>{index.references.map(x=><option key={x.revision} value={x.revision}>{x.title} · R{x.version} · {x.revision.slice(0,8)}</option>)}</select></label>
      <p className="muted">引用将载入该版本的理论与数学定义。修改前请解除引用。假说、数据和证明范围需单独核对。</p>
      <details><summary>定义、假设与可证伪条件</summary><div className="study-form">
        {Object.entries(theory).map(([k,t])=><label key={k}>{t}<textarea value={cfg.theory[k]??""} onChange={e=>change({theory:{...cfg.theory,[k]:e.target.value}})}/></label>)}</div></details>
      {cfg.definitions&&cfg.hypothesis?<Design cfg={cfg} change={change}/>:<p className="muted">本修订未登记数学定义与假说。</p>}
    </fieldset>
      <div className="next-step"><button className="primary" onClick={()=>move(2)}>核对实验计划<Icon name="right" size={16}/></button></div>
    </section>
    {draft&&!preview&&<section className="panel plan" hidden={step!==2}>
      <div className="study-title"><h2>实验计划</h2><small>预算上限 {cfg.budget} 项，每项 {cfg.seconds} 秒</small></div>
      <div className="study-form">
        {!cfg.theory_only&&<>
        <label>研究模式<select value={cfg.mode} onChange={e=>change({mode:e.target.value})}><option>探索</option><option>权威重跑</option></select></label>
        <label>拟合容差 · 逗号分隔<input value={cfg.errors.join(",")} onChange={e=>change({errors:e.target.value.split(/[,，]/)})}/></label></>}
        <label>任务预算<input name="budget" type="number" value={cfg.budget} onChange={e=>change({budget:Number(e.target.value)})}/></label>
        <label>单项秒数<input name="deadline" type="number" value={cfg.seconds} onChange={e=>change({seconds:Number(e.target.value)})}/></label>
        {!cfg.theory_only&&<>{field("notes","研究备注（不执行）")}{field("blind","独立保管依据")}</>}
      </div>
      {!cfg.theory_only&&<div className="safeguard"><label><input type="checkbox" checked={cfg.seen} onChange={e=>change({seen:e.target.checked})}/> 已查看验证资料</label>
        <span>已接触的样本不能用于独立验证。</span></div>}
      <h3>计算与证明</h3>
      <div className="actions">{!cfg.theory_only&&Object.entries({lean:"Lean · AF01–05",stata:"Stata · 聚类 OLS"}).map(([k,t])=>
        <label key={k}><input type="checkbox" checked={cfg[k]} onChange={e=>change({[k]:e.target.checked})}/> {t}</label>)}
        {!cfg.theory_only&&<label><input type="checkbox" checked={!!cfg.analysis.python} onChange={e=>change({analysis:{...cfg.analysis,python:e.target.checked}})}/> Python 精确 OLS</label>}</div>
      <p className="muted">Lean 需本机 4.19.0 工具链。{!cfg.theory_only&&"Stata 需本机授权和十进制数据。"}预演将检查已选工具和任务预算。</p>
      <Experiments cfg={cfg} change={change}/>
      <small>{cfg.theory_only?"仅编译内置 AF01–05，理论文字用于登记，无需数据。":"Python 核验基准端点。Stata 按事件聚类，按所选字段原值计算，截距与斜率同族，仅用于描述。项目内冻结不证明数据独立。"}</small>
      <div className="next-step"><button className="primary" onClick={()=>act(async()=>{const r=await api("/studies/preview",cfg);setPreview(r);
          move(2,true)})}>预演研究计划</button></div>
    </section>}
    {spec&&<>
      <section className="panel" hidden={step!==2}>
        <div className="study-title"><h2>{preview?"核对冻结范围":"已冻结计划"}</h2><span className="badge">{spec.limits.items} 项 · 最长约 {spec.limits.max_seconds} 秒</span></div>
        {!cfg.theory_only&&<Counts data={spec.data} goals={spec.config.goals}/>}
        <p className="muted">{spec.config.mode}　{spec.items.map(x=>({finite:"有限排序",python:"端点复核",ols:"Python 回归",stata:"Stata 回归",theory:"理论",lean:"证明"}[x]||x.replace("weights:","拟合容差 ").replace("scenario:","情景索引 "))).join("　")}　{spec.proof}</p>
        <details><summary>执行规则、接触史与依赖</summary><Protocol spec={spec}/></details>
        {spec.registry?.reference&&<p>引用 R{spec.registry.reference.version} · {spec.registry.reference.revision} · {spec.registry.reference.digest}</p>}
        {!cfg.theory_only&&spec.registry?.checks&&<p>权限与预算 · {Object.values(spec.registry.checks).join("　")}</p>}
        <details><summary>核对假设、输入与计算环境</summary>
          {Object.entries(theory).map(([k,t])=><p key={k}>{t}　{spec.config.theory[k]}</p>)}
          <p>停止规则　{spec.config.stop}　留出　{spec.config.rule}　检验族　{spec.config.family}　{spec.tests?.join("、")}</p>
          <Grid records={spec.registry?.mapping||spec.config.goals}/><pre>{JSON.stringify({binding:spec.binding,environment:spec.environment},null,2)}</pre>
          <p>摘要　{preview?.expected||rev?.fingerprint}</p>
        </details>
        <div className="next-step">
          {preview?<><button onClick={()=>setPreview(null)}>调整计划</button><button className="primary" onClick={()=>send("freeze",{config:cfg,previous:project?.current,expected:preview.expected})}>冻结为新修订</button></>:
            !task&&!stale&&<>{!approved&&<button className="primary" onClick={()=>send("approve",{expected:rev.fingerprint})}>负责人批准计划</button>}
              {approved&&<button className="primary" onClick={()=>send("start",{items:spec.items})}>执行冻结计划</button>}</>}
          {task&&!draft&&<button className="primary" onClick={()=>move(3)}>查看运行结果</button>}
        </div>
        {!preview&&project&&!stale&&<details><summary>受托 Agent 与建议</summary>
          <p>项目 {project.project}　修订 {rev.id}</p>
          <label>已有会话的受托主体 ID<input value={person} onChange={e=>setPerson(e.target.value)}/></label>
          <div className="actions">{[true,false].map(enable=><button key={String(enable)} disabled={!person} onClick={()=>send("access",{principal:person,enable})}>{enable?"授权本修订":"撤销授权"}</button>)}</div>
          {rows.filter(r=>r.kind==="v1_proposal"&&r.body.revision===rev.id).map(r=><p key={r.id}>{r.body.note}</p>)}</details>}
      </section>
      {resultVisible&&<Result mark={mark} step={step} invalid={project.changed_proofs?.[rev.id]} stale={stale} key={rev.id} spec={spec} task={task} onTrace={edges=>{
        trace(edges.flatMap(r=>r.rows.map(n=>({...spec.data.rows[n-2],行号:n}))))}}
        validation={latest("validation")?.body} onReveal={labels=>send("validate",{labels})} onClaim={(info,success)=>send("claim",info,success)}/>}
      {step===4&&!edited&&!preview&&rows.filter(r=>r.kind==="v1_claim"&&r.body.revision===rev.id).map(({id,version,body:c})=>
        <section key={id} className="panel"><h3>主张记录 {version} · {stale?"已过期":"当前修订"}</h3>
          <p>{c.statement}</p><p>范围　{c.scope}　反向证据　{c.against}</p><p>{c.acceptance}　{c.review}　{c.unverified}</p>
          <p>运行 {c.run}　{c.propositions?.join("、")}　{c.sample==="不适用"?"经验样本不适用":""}</p>
          <Grid records={(c.links||[]).map(l=>({支持项:l.item,子运行:l.run_id,回执:l.hash,样本:l.sample}))}/>
        </section>)}
      {step===4&&!edited&&!preview&&project?.findings?.length>0&&<section className="panel"><h3>跨修订检索</h3>
        <div className="actions">{["全部","未完成","反向证据","未显著"].map(k=><button key={k} aria-pressed={filter===k} onClick={()=>filterBy(k)}>{k}</button>)}</div>
        <Grid records={project.findings.filter(f=>filter==="全部"||f.category===filter).map(f=>({修订:"R"+plans.find(p=>p.id===f.revision)?.version,类型:f.category,项目:f.item,记录:f.detail,运行:f.run}))}/>
      </section>}
      {step===3&&resultVisible&&!active&&<div className="next-step"><button className="primary" onClick={()=>move(4)}>查看验证与证据<Icon name="right" size={16}/></button></div>}
      {step===4&&(stale||task?.state!=="completed")&&<p>本版仅供核对历史记录，不能揭示或接纳。</p>}
      {focus.length>0&&<Dialog name="原始决策与来源" close={()=>trace([])}><Grid records={focus} goals={spec.config.goals}/></Dialog>}
    </>}
    </>}
    </fieldset>
  </div>
}
