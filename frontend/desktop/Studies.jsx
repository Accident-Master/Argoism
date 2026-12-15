import React,{useEffect,useRef,useState} from "react";
import {Icon} from "./icons.jsx";
import "./study.css";

const examples={demo:"双目标 · 基准",unknown:"可行性未知",conflict:"新增冲突 X",public:"湘潭 · 制度记录",firm:"企业工序",ols:"批量计量",theory:"纯理论 · Lean",archive:"湘潭 · 规划沿革"};
const theory={definition:"对象与定义",assumption:"可行集与偏好假设",proposition:"待检验命题",alternative:"备择解释",reject:"可证伪条件",boundary:"适用边界",pool:"跨主体合并依据"};
const names={queued:"排队中",running:"正在计算",cancelling:"取消中",cancelled:"已取消",interrupted:"中断",failed:"失败",completed:"完成",succeeded:"通过",timeout:"超时"};
const rational=x=>Number(x.split("/")[0])/Number(x.split("/")[1]||1);
function save(name,content){
  const a=document.createElement("a");
  a.download=name;a.href=URL.createObjectURL(new Blob([content]));
  a.click();setTimeout(()=>URL.revokeObjectURL(a.href),2000);
}
import {Design,Experiments,Protocol,Grid} from "./StudyDesign.jsx";
function Result({task,spec,onTrace,onReveal,validation,onClaim,stale,invalid}){
  const [item,select]=useState("weights:0"),[labels,label]=useState({});
  const [claim,state]=useState({claim:"",against:"",scope:"",items:[spec.items[0]]});
  const result=task.results[item],finite=task.results.finite,proof=task.results.lean||task.results.theory;
  return <>
    <section className="panel">
      <div className="study-title"><h2>{spec.config.theory_only?"纯理论验证":"目标权重"}</h2><span className="badge">{names[task.state]}</span></div>
      {!spec.config.theory_only&&<>
      <div className="actions">{spec.items.filter(k=>k.startsWith("weights:")||k.startsWith("scenario:")).map(k=>
        <button key={k} aria-pressed={item===k} onClick={()=>select(k)}>{k==="weights:0"?"基准":k.startsWith("scenario:")?"情景 "+(Number(k.slice(9))+1):"拟合容差 "+k.slice(8)}</button>)}</div>
      {!result?<p>{task.error||"未得到可核验的解，请查看任务记录。"}</p>:<>
      <h3>{result.status}</h3>
      {spec.data.incomplete.length>0&&<p className="study-warning">资料不完整 · {spec.data.incomplete.join("、")}，仅使用有依据的比较。</p>}
      {result.bounds.map((b,i)=><details className="bound" key={i}><summary>
        {spec.config.goals[i].field}　<strong>[{b.low}, {b.high}]</strong>
        <span className="axis"><i style={{left:rational(b.low)*100+"%",width:(rational(b.high)-rational(b.low))*100+"%"}}/></span>
        </summary><p>下端联合权重　{b.left.join(" · ")}　上端联合权重　{b.right.join(" · ")}</p>
        <button onClick={()=>onTrace(result.constraints)}>追溯约束与来源</button></details>)}
      <p className="muted">各区间为边际界，不能任意拼接。{result.arithmetic}，拟合容差 {result.tolerance}。权重不代表因果效应或社会福利。</p>
      {result.conflict&&<div className="actions">{result.conflict.map((r,i)=><button key={i} onClick={()=>onTrace([r])}>冲突 · {r.event}</button>)}</div>}
      <div className="actions">{result.constraints.map((r,i)=><button key={i} onClick={()=>onTrace([r])}>{r.event}　Δ {r.delta.join("，")}</button>)}</div>
      {result.prior_only&&<p>以下预测仅由先验和菜单推出。</p>}
      {Object.entries(result.counter||{}).map(([e,r])=><details key={e}><summary>反事实 · {e}　{r.robust||r.possible.join(" / ")}</summary><Grid records={r.differences}/></details>)}
      {Object.entries(result.predictions).map(([e,r])=><details key={e}><summary>{e}　{r.robust?"稳健支持 "+r.robust:"无法唯一判定 · "+r.possible.join(" / ")}</summary>
        <Grid records={r.differences}/></details>)}
      </>}
      </>}
    </section>
    <section className="panel"><h2>有限排序与证明</h2>
      {Object.entries(spec.theorems||{}).map(([id,text])=><p key={id}>{id}　{text}　<strong>{proof?.statements.includes(id)?(invalid?.includes(id)?"历史通过，依赖已变化":stale?"历史通过":"已证明"):spec.registry?.scope.includes(id)?"无通过回执":"未选"}</strong></p>)}
      <p className="muted">仅证明上述数学命题。端点回代验证可行性，界限、现实假设和研究者填写的命题须另外核对。</p>
      {finite&&<><p>{finite.status}　{finite.constant?"常数效用可行，弱比较无辨别力。":""}
      {Object.entries(finite.utility||{}).map(([a,u])=>a+" = "+u).join("，")}</p>
      {finite.cycle&&<button onClick={()=>onTrace(finite.cycle)}>查看严格矛盾环</button>}</>}
      <p>{spec.proof}{spec.config.lean&&" · "+(proof?.status||"没有通过凭据")}</p>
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
    {!stale&&task.state==="completed"&&<section className="panel"><h2>留出与研究主张</h2>
      <p>{spec.config.theory_only?"纯理论 · 留出与经验样本不适用":(validation?.status||"未验证")+" · "+spec.config.rule}</p>
      {validation?<><p>集合覆盖 {validation.hits}/{validation.n} · 唯一正确 {validation.unique_hits}/{validation.n} · 全菜单平均 {validation.baseline_mean} · 平均集合大小 {validation.mean_size} · 无法判定 {validation.ambiguous}</p><Grid records={validation.rows}/></>:
      !spec.exposure?.blocked?.length&&Object.keys(spec.data.menus).length>0&&Object.keys(task.results["weights:0"].predictions).length>0&&<>
        <div className="study-form">{Object.entries(spec.data.menus).map(([e,m])=><label key={e}>{e} 实选
          <select value={labels[e]||""} onChange={ev=>label({...labels,[e]:ev.target.value})}><option value="">暂不揭示</option>
            {Object.keys(m).map(k=><option key={k}>{k}</option>)}</select></label>)}</div>
        <button disabled={Object.keys(spec.data.menus).some(e=>!labels[e])} onClick={()=>confirm("将永久记录首次揭示，继续吗？")&&onReveal(labels)}>提交首次揭示</button></>}
      <div className="study-form">{Object.entries({claim:"研究主张",scope:"适用范围",against:"反向证据",unverified:"尚未核实"}).map(([k,t])=>
        <label key={k}>{t}<input value={claim[k]||""} onChange={e=>state({...claim,[k]:e.target.value})}/></label>)}</div>
      <h3>选择支持项</h3><div className="actions">{spec.items.map(k=><label key={k}><input type="checkbox" checked={claim.items.includes(k)}
        onChange={e=>state({...claim,items:e.target.checked?[...claim.items,k]:claim.items.filter(x=>x!==k)})}/>{k}</label>)}</div>
      <label><input type="checkbox" checked={!!claim.accept} onChange={e=>state({...claim,accept:e.target.checked})}/> 本人接纳此运行作为记录依据</label>
      <button disabled={!claim.items.length} onClick={()=>{onClaim(claim);state({...claim,accept:false})}}>记录主张与运行依据</button>
    </section>}
  </>
}
export function Studies({api,meta,dirty}){
  const [index,setIndex]=useState(),[cfg,setCfg]=useState(),[project,setProject]=useState();
  const [preview,setPreview]=useState(),[busy,setBusy]=useState(false),[error,setError]=useState("");
  const [focus,trace]=useState([]),[person,setPerson]=useState(""),[version,setVersion]=useState();
  const [filter,filterBy]=useState("全部");
  const [edited,changed]=useState(false);
  const detail=useRef(),stage=useRef();
  const rows=project?.records||[],plans=rows.filter(r=>r.kind==="v1_project");
  const rev=plans.find(r=>r.id===version)||plans.at(-1);
  const latest=kind=>rows.findLast(r=>r.kind==="v1_"+kind&&r.body.revision===rev?.id);
  const task=latest("attempt")?.body,approved=project?.confirmed,active=["queued","running","cancelling"].includes(task?.state);
  const stale=project&&(rev?.id!==project.current?"历史修订 · 后续理论或输入已有更新":project.stale);
  const spec=preview?.spec||(!edited&&rev?.body.spec);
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
    setCfg(structuredClone(index.templates[key]));changed(false);setProject(null);setVersion(null);trace([]);setError("");setPreview(null)
  }
  async function open(id){
    const data=await api("/studies/"+id);
    setProject(data);setVersion(data.current);
    setCfg(data.records.find(r=>r.id===data.current).body.spec.config);
    setPreview(null);changed(false);trace([]);
  }
  function send(action,extra={}){
    act(async()=>{
      const r=await api("/studies/"+(project?.project||"new"),{action,revision:rev?.id,...extra});
      await open(r.project);await load();
      if(action!=="access")requestAnimationFrame(()=>stage.current?.scrollIntoView({block:"start"}));
    })
  }
  useEffect(()=>{act(load)},[]);
  useEffect(()=>{
    dirty.current=edited;
    const warn=e=>{if(edited){e.preventDefault();e.returnValue=true}};
    window.addEventListener("beforeunload",warn);
    return ()=>{dirty.current=false;window.removeEventListener("beforeunload",warn)}
  },[edited]);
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
  const resultVisible=!!task&&!edited&&!preview;
  return <div className="study">
    {error&&<p className="study-warning" role="alert">{error}</p>}
    <fieldset disabled={busy}>
    {index&&<section className="panel">
      <div className="study-title"><h2><Icon name="layers"/>　决策与目标权衡</h2><span className="badge">个人 · A0</span></div>
      <div className="actions">{Object.keys(examples).filter(k=>index.templates[k]).map(k=><button key={k} onClick={()=>fresh(k)}>{examples[k]}</button>)}</div>
      {index.projects.length>0&&<div className="study-list">{index.projects.map(p=><button key={p.id} aria-pressed={project?.project===p.id}
        onClick={()=>{if(!edited||confirm("放弃未冻结草稿？"))act(()=>open(p.id))}}>{p.title} · R{p.version}</button>)}</div>}
      {!cfg&&<p className="muted">选择模板开始，或重开已冻结项目。选择数据、定义目标、预演计划后，再决定是否运行。</p>}
    </section>}
    {cfg&&<>
    <div className="study-steps" aria-label="研究进度">{["准备资料","核对假设","预演批准","检查结果","验证导出"].map((t,i)=><span key={t} aria-current={i===(preview?2:edited?1:!project?0:task?.state==="completed"?4:task?3:2)?"step":undefined}>{i+1}　{t}</span>)}</div>
    <div className="study-head">
      <h2>{cfg.title}</h2><span className="badge">{cfg.synthetic?"虚构演示":"公开资料"}</span>
      {project&&<><select aria-label="理论修订" value={rev.id} onChange={e=>{
        if(edited&&!confirm("切换后放弃未冻结草稿？"))return;
        const r=plans.find(r=>r.id===e.target.value);
        setVersion(r.id);setCfg(r.body.spec.config);changed(false);setPreview(null);trace([])
      }}>{plans.map(r=><option key={r.id} value={r.id}>R{r.version} · {r.body.spec.config.title}</option>)}</select>
      <button disabled={edited} onClick={()=>act(async()=>{const r=await api("/studies/"+project.project+"/bundle?revision="+rev.id);
        save("研究证据-R"+rev.version+".zip",Uint8Array.from(atob(r.zip),c=>c.charCodeAt(0)))})}>{rev.id===project.current?"导出最新证据包":"导出历史证据 R"+rev.version}</button></>}
    </div>
    {stale&&<p className="study-warning">{stale} · 本版仅供查阅</p>}
    {!edited&&!preview&&project&&<div className="actions"><button onClick={()=>{const t=index.templates.demo;change({...t,...cfg,stop:t.stop,rule:t.rule,family:t.family,certificate:cfg.theory_only?false:(cfg.certificate??true)})}}>新建修订</button>
      <button onClick={()=>act(()=>open(project.project))}>刷新记录</button></div>}
    {(!project||edited)&&<section className="panel">
      <h2>理论与选择数据</h2>
      <div className="study-form">{field("title","项目名")}{field("group","稳定偏好组")}
        <label>资料范围<select value={String(cfg.synthetic)} onChange={e=>change({synthetic:e.target.value==="true"})}>
          <option value="true">虚构练习</option><option value="false">A0 公开资料</option></select></label>
      </div>
      <label>引用冻结理论<select value={cfg.reference||""} onChange={e=>{
        const ref=index.references.find(x=>x.revision===e.target.value);
        change(ref?{reference:ref.revision,theory:ref.theory,definitions:ref.definitions}:{reference:null})
      }}><option value="">独立编辑（解除引用）</option>{index.references.map(x=><option key={x.revision} value={x.revision}>{x.title} · R{x.version} · {x.revision.slice(0,8)}</option>)}</select></label>
      <p className="muted">引用将载入该版本的理论与数学定义。修改前请解除引用。假说、数据和证明范围需单独核对。</p>
      <details><summary>定义、假设与可证伪条件</summary><div className="study-form">
        {Object.entries(theory).map(([k,t])=><label key={k}>{t}<textarea value={cfg.theory[k]} onChange={e=>change({theory:{...cfg.theory,[k]:e.target.value}})}/></label>)}</div></details>
      <Design cfg={cfg} change={change}/>
      {!cfg.theory_only&&<>
      <div className="actions">
        <button onClick={()=>save("决策模板.csv","\ufeff"+cfg.csv)}>下载可编辑模板</button>
        <label>导入决策 CSV<input type="file" accept=".csv" onChange={e=>{const f=e.target.files[0];if(f)act(async()=>change({csv:await f.text(),snapshot:null}))}}/></label>
        {meta&&<button onClick={()=>act(async()=>{const d=await api("/studies/source/"+meta.snapshot_id);change({snapshot:d.snapshot,csv:d.csv,synthetic:d.synthetic})})}>使用当前快照 · {meta.name}</button>}
      </div>
      <div className="actions"><label>已发布 A0 主库快照 ID<select id="study-master"><option value="">选择已发布的 D2 主库</option>{index.masters.map(d=><option key={d.snapshot_id} value={d.snapshot_id}>{d.name} · V{d.version} · {d.snapshot_id.slice(0,8)}</option>)}</select></label>
        <button onClick={()=>act(async()=>{const id=document.getElementById("study-master").value;if(!id)throw Error("请先选择主库");const d=await api("/studies/source/"+encodeURIComponent(id));change({snapshot:d.snapshot,csv:d.csv,synthetic:d.synthetic})})}>绑定主库</button></div>
      <details><summary>查看或修改原始表 · {cfg.snapshot?"已绑定快照":"项目内副本"}</summary>
        <textarea aria-label="选择数据" rows={10} wrap="off" value={cfg.csv} onChange={e=>change({csv:e.target.value,snapshot:null})}/>
        <p>每行一项完整方案。留出或反事实选择填写未知，反事实不计分。原始列名需对应下列目标，缺值留空。修改内容会解除快照绑定。</p></details>
      <details><summary>选择权限与财政依据</summary>
        <p>逐行约束仍以决策表为准。此处记录共同依据及人工判断，程序不推定选择权或核算财政净额。</p>
        <div className="study-form">{Object.entries({authority:"决策权限依据",budget:"财政口径与约束",unit:"预算单位",source:"文件及来源位置"}).map(([k,t])=>
          <label key={k}>{t}<input value={cfg.checks?.[k]||""} onChange={e=>change({checks:{...cfg.checks,[k]:e.target.value}})}/></label>)}
          <label>人工核验状态<select value={cfg.checks?.state||"待核"} onChange={e=>change({checks:{...cfg.checks,state:e.target.value}})}><option>待核</option><option>存在争议</option><option>人工核对</option></select></label>
        </div></details>
      <h3>最终目标映射</h3>
      {cfg.goals.map((g,i)=><div className="study-goal" key={i}>
        <label>字段<input value={g.field} onChange={e=>setGoal(i,{field:e.target.value})}/></label>
        <label>测量依据与代理假设<input value={g.measurement||""} onChange={e=>setGoal(i,{measurement:e.target.value})}/></label>
        <label>单位<input value={g.unit} onChange={e=>setGoal(i,{unit:e.target.value})}/></label>
        <label>方向<select value={g.sign} onChange={e=>setGoal(i,{sign:Number(e.target.value)})}><option value="1">收益 ↑</option><option value="-1">成本 ↓</option></select></label>
        <label>除以尺度<input value={g.scale} onChange={e=>setGoal(i,{scale:e.target.value})}/></label>
        {cfg.goals.length>2&&<button onClick={()=>change({goals:cfg.goals.filter((_,j)=>j!==i)})}>移除</button>}
      </div>)}
      {cfg.goals.length<5&&<button onClick={()=>change({goals:[...cfg.goals,{field:"",unit:"",scale:"1",sign:1}]})}>添加目标</button>}</>}
    </section>}
    <div ref={stage}/>
    {(!project||edited)&&<section className="panel">
      <h2>实验计划</h2>
      <div className="study-form">
        {!cfg.theory_only&&<>
        <label>研究模式<select value={cfg.mode} onChange={e=>change({mode:e.target.value})}><option>探索</option><option>权威重跑</option></select></label>
        <label>拟合容差 · 逗号分隔<input value={cfg.errors.join(",")} onChange={e=>change({errors:e.target.value.split(/[,，]/)})}/></label></>}
        <label>任务预算<input type="number" value={cfg.budget} onChange={e=>change({budget:Number(e.target.value)})}/></label>
        <label>单项秒数<input type="number" value={cfg.seconds} onChange={e=>change({seconds:Number(e.target.value)})}/></label>
        {!cfg.theory_only&&<>{field("notes","研究备注（不执行）")}{field("blind","独立保管依据")}</>}
      </div>
      <div className="actions">{!cfg.theory_only&&Object.entries({lean:"Lean · AF01–05",stata:"Stata · 聚类 OLS",seen:"已查看验证资料"}).map(([k,t])=>
        <label key={k}><input type="checkbox" checked={cfg[k]} onChange={e=>change({[k]:e.target.checked})}/> {t}</label>)}
        <button className="primary" onClick={()=>act(async()=>{const r=await api("/studies/preview",cfg);setPreview(r);
          requestAnimationFrame(()=>stage.current?.scrollIntoView())})}>预演研究计划</button></div>
      <Experiments cfg={cfg} change={change}/>
      <small>{cfg.theory_only?"仅编译内置 AF01–05，理论文字用于登记，无需数据。":"Python 核验基准端点。Stata 按事件聚类，按所选字段原值计算，截距与斜率同族，仅用于描述。项目内冻结不证明数据独立。"}</small>
    </section>}
    {spec&&<>
      <section className="panel">
        <div className="study-title"><h2>{preview?"核对冻结范围":"已冻结计划"}</h2><span className="badge">{spec.limits.items} 项 · 最长约 {spec.limits.max_seconds} 秒</span></div>
        <p>{spec.data.constraints.length} 条有效比较　·　{spec.data.excluded.length} 条排除说明　·　{Object.keys(spec.data.menus).length} 个留出事件</p>
        <p className="muted">{spec.config.mode}　{spec.items.map(x=>({finite:"有限排序",python:"端点复核",ols:"Python 回归",stata:"Stata 回归",theory:"理论",lean:"证明"}[x]||x.replace("weights:","拟合容差 ").replace("scenario:","情景索引 "))).join("　")}　{spec.proof}</p>
        <Protocol spec={spec}/>
        {spec.registry?.reference&&<p>引用 R{spec.registry.reference.version} · {spec.registry.reference.revision} · {spec.registry.reference.digest}</p>}
        {!cfg.theory_only&&spec.registry?.checks&&<p>权限与预算 · {Object.values(spec.registry.checks).join("　")}</p>}
        <details><summary>核对假设、输入与计算环境</summary>
          {Object.entries(theory).map(([k,t])=><p key={k}>{t}　{spec.config.theory[k]}</p>)}
          <p>停止规则　{spec.config.stop}　留出　{spec.config.rule}　检验族　{spec.config.family}　{spec.tests?.join("、")}</p>
          <Grid records={spec.registry?.mapping||spec.config.goals}/><pre>{JSON.stringify({binding:spec.binding,environment:spec.environment},null,2)}</pre>
          <p>摘要　{preview?.expected||rev?.fingerprint}</p>
        </details>
        <details open={!!preview}><summary>选择菜单与来源</summary>
          <Grid records={spec.data.rows.map((r,i)=>({...r,行号:i+2}))} goals={spec.config.goals}/></details>
        {spec.data.excluded.length>0&&<details open><summary>排除与资料缺口</summary><Grid records={spec.data.excluded}/></details>}
        <div className="actions">
          {preview?<button className="primary" onClick={()=>send("freeze",{config:cfg,previous:project?.current,expected:preview.expected})}>冻结为新修订</button>:
            !task&&!stale&&<><button onClick={()=>send("approve",{expected:rev.fingerprint})}>负责人批准计划</button>
              {approved&&<button className="primary" onClick={()=>send("start",{items:spec.items})}>执行冻结计划</button>}</>}
          {active&&<button onClick={()=>send("cancel")}>取消计划</button>}
        </div>
        {!preview&&project&&!stale&&<details><summary>受托 Agent 与建议</summary>
          <p>项目 {project.project}　修订 {rev.id}</p>
          <label>已有会话的受托主体 ID<input value={person} onChange={e=>setPerson(e.target.value)}/></label>
          <div className="actions">{[true,false].map(enable=><button key={String(enable)} disabled={!person} onClick={()=>send("access",{principal:person,enable})}>{enable?"授权本修订":"撤销授权"}</button>)}</div>
          {rows.filter(r=>r.kind==="v1_proposal"&&r.body.revision===rev.id).map(r=><p key={r.id}>{r.body.note}</p>)}</details>}
      </section>
      {resultVisible&&<Result invalid={project.changed_proofs?.[rev.id]} stale={stale} key={rev.id} spec={spec} task={task} onTrace={edges=>{
        trace(edges.flatMap(r=>r.rows.map(n=>({...spec.data.rows[n-2],行号:n}))));requestAnimationFrame(()=>detail.current?.scrollIntoView({block:"center"}))}}
        validation={latest("validation")?.body} onReveal={labels=>send("validate",{labels})} onClaim={info=>send("claim",info)}/>}
      {!edited&&!preview&&rows.filter(r=>r.kind==="v1_claim"&&r.body.revision===rev.id).map(({id,version,body:c})=>
        <section key={id} className="panel"><h3>主张记录 {version} · {stale?"已过期":"当前修订"}</h3>
          <p>{c.statement}</p><p>范围　{c.scope}　反向证据　{c.against}</p><p>{c.acceptance}　{c.review}　{c.unverified}</p>
          <p>运行 {c.run}　{c.propositions?.join("、")}　{c.sample==="不适用"?"经验样本不适用":""}</p>
          <Grid records={(c.links||[]).map(l=>({支持项:l.item,子运行:l.run_id,回执:l.hash,样本:l.sample}))}/>
        </section>)}
      {!edited&&!preview&&project?.findings?.length>0&&<section className="panel"><h3>跨修订检索</h3>
        <div className="actions">{["全部","未完成","反向证据","未显著"].map(k=><button key={k} aria-pressed={filter===k} onClick={()=>filterBy(k)}>{k}</button>)}</div>
        <Grid records={project.findings.filter(f=>filter==="全部"||f.category===filter).map(f=>({修订:"R"+plans.find(p=>p.id===f.revision)?.version,类型:f.category,项目:f.item,记录:f.detail,运行:f.run}))}/>
      </section>}
      <div ref={detail}>{focus.length>0&&<section className="panel"><h2>原始决策与来源</h2><Grid records={focus}/></section>}</div>
    </>}
    </>}
    </fieldset>
  </div>
}
