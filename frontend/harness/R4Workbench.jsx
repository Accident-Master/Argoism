import React,{useState,useEffect,useMemo,useRef} from "react";
import "./r3.css";
import "./r4.css";
import {R5PilotPanel} from "./R5PilotPanel.jsx";

const AUX_LABELS={
  builtin:"内置规则",
  qwen_local:"本地 Qwen",
  managed:"托管进程",
  external_mcp:"外部 MCP",
  deepseek_sim:"DeepSeek（默认关闭）",
};
const PHASE_META={
  active:{label:"执行中",cls:"run"},
  complete:{label:"已完成",cls:"ok"},
  complete_with_warnings:{label:"含提醒完成",cls:"warn"},
  failed:{label:"失败",cls:"bad"},
  quarantined:{label:"已隔离",cls:"bad"},
  cancelled:{label:"已取消",cls:"warn"},
  revoked:{label:"已撤销",cls:"warn"},
  expired:{label:"已过期",cls:"bad"},
  needs_reconcile:{label:"待对账",cls:"warn"},
  stopped_drift:{label:"锁变化已停",cls:"bad"},
};
const NODE_STATE_LABEL={
  waiting:"待执行",running:"运行中",waiting_external:"等待外部",
  running_external:"外部审阅中",selected:"已选择",done:"完成",failed:"失败",
  skipped:"跳过",cancelled:"已取消",revoked:"已撤销",
};
const ROLE_LABELS={
  r4_agent:"协作核对",rule:"规则",r3_engine:"R3 主协调",r4_review:"协作审阅",
  archive:"比较与归档",model_assisted:"本地 Qwen",rule_fallback:"规则接管",
  managed_client:"托管客户端",external_mcp:"外部 MCP",
};
const MEM_LABELS={
  verified_fact:"已核验事实",researcher_decision:"研究者决定",
  failure_lesson:"失败经验",candidate_explanation:"候选解释",
};
const CMP_CLS={directly_comparable:"ok",limited_comparable:"warn",not_comparable:"bad"};
const SAMPLE_PROMPTS=[
  {label:"首轮 Sen",text:"只描述 invest 与 output_idx 的关系，使用 Sen 斜率。"},
  {label:"沿用改用 V2",text:"沿用上次口径，改用 V2，解释结果为什么变化。"},
  {label:"仅看原报告",text:"明确选择上轮 V1 仅查看原报告。"},
];

const fmt=(v,d=4)=>{
  if(v==null||!Number.isFinite(Number(v)))return "—";
  const n=Number(v);
  if(Math.abs(n)>=1000||(Math.abs(n)>0&&Math.abs(n)<1e-4))return n.toExponential(3);
  return Number(n.toFixed(d)).toString();
};
const fmtTime=iso=>{
  if(!iso)return "—";
  try{return new Date(iso).toLocaleTimeString("zh-CN",{hour12:false})}catch{return iso}
};

function layoutDag(dag){
  const keys=Object.keys(dag||{});
  if(!keys.length)return {nodes:[],edges:[],width:860,height:210};
  const depths={};
  const visit=(k,seen=new Set())=>{
    if(k in depths)return depths[k];
    if(seen.has(k))return 0;
    seen.add(k);
    const deps=(dag[k]?.deps||[]).filter(d=>d in dag);
    depths[k]=deps.length?Math.max(...deps.map(d=>visit(d,seen)))+1:0;
    return depths[k];
  };
  keys.forEach(k=>visit(k));
  const cols=new Map();
  keys.forEach(k=>{const d=depths[k];if(!cols.has(d))cols.set(d,[]);cols.get(d).push(k);});
  const colW=172,nodeW=148,nodeH=54,rowGap=74,padX=20,padY=26;
  const maxRows=Math.max(1,...[...cols.values()].map(a=>a.length));
  const height=Math.max(200,maxRows*rowGap+padY*2+18);
  const pos={},nodes=[];
  [...cols.keys()].sort((a,b)=>a-b).forEach(d=>{
    const list=cols.get(d);
    const y0=(height-((list.length-1)*rowGap+nodeH))/2;
    list.forEach((k,i)=>{const x=padX+d*colW,y=y0+i*rowGap;pos[k]={x,y};nodes.push({key:k,x,y,w:nodeW,h:nodeH,def:dag[k]});});
  });
  const edges=[];
  keys.forEach(k=>(dag[k]?.deps||[]).filter(d=>d in pos).forEach(d=>{
    const a=pos[d],b=pos[k],x1=a.x+nodeW,y1=a.y+nodeH/2,x2=b.x,y2=b.y+nodeH/2,mx=(x1+x2)/2;
    edges.push({id:`${d}->${k}`,from:d,to:k,d:`M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}`});
  }));
  return {nodes,edges,width:padX*2+Math.max(...cols.keys())*colW+nodeW+16,height};
}

function R4Dag({dag,nodesState,selected,onSelect}){
  const [zoom,setZoom]=useState(1);
  const [pan,setPan]=useState({x:0,y:0});
  const drag=useRef(null);
  const layout=useMemo(()=>layoutDag(dag),[dag]);
  const sDef=selected?dag?.[selected]:null;
  const sSt=selected?nodesState?.[selected]:null;
  return <div className="r3-dag-box">
    <div className="r3-dag-tools">
      <strong>协作执行树</strong>
      <span className="r3-push"/>
      <button type="button" aria-label="缩小进程树" onClick={()=>setZoom(z=>Math.max(0.65,Number((z-0.15).toFixed(2))))}>−</button>
      <span style={{minWidth:38,textAlign:"center"}}>{Math.round(zoom*100)}%</span>
      <button type="button" aria-label="放大进程树" onClick={()=>setZoom(z=>Math.min(1.6,Number((z+0.15).toFixed(2))))}>+</button>
      <button type="button" onClick={()=>{setZoom(1);setPan({x:0,y:0});}}>重置</button>
    </div>
    <div className="r3-dag-viewport" style={{height:224}}
      onPointerDown={e=>{if(e.target.closest(".r3-node"))return;drag.current={x:e.clientX-pan.x,y:e.clientY-pan.y};e.currentTarget.setPointerCapture(e.pointerId);}}
      onPointerMove={e=>{if(!drag.current)return;setPan({x:e.clientX-drag.current.x,y:e.clientY-drag.current.y});}}
      onPointerUp={()=>{drag.current=null;}} onPointerCancel={()=>{drag.current=null;}}>
      <svg className="r3-dag-svg" viewBox={`0 0 ${layout.width} ${layout.height}`} role="group" aria-label="R4 协作并行进程图">
        <g transform={`translate(${pan.x},${pan.y}) scale(${zoom})`}>
          {layout.edges.map(e=>{
            const active=nodesState?.[e.from]?.state==="done"&&["running","waiting_external","running_external","selected","done"].includes(nodesState?.[e.to]?.state);
            return <path key={e.id} d={e.d} fill="none" stroke={active?"#48647c":"#b7c3d9"} strokeWidth={active?2:1.35}/>;
          })}
          {layout.nodes.map(n=>{
            const st=nodesState?.[n.key]||{};
            const state=st.state||"waiting";
            const isSel=selected===n.key;
            const live=["running","waiting_external","running_external","selected"].includes(state);
            const sub=NODE_STATE_LABEL[state]||state;
            const roleTxt=ROLE_LABELS[st.decision_kind||n.def?.role]||"";
            return <g key={n.key} className="r3-node" data-node={n.key} data-state={state}
              tabIndex={0} role="button" aria-selected={isSel}
              aria-label={`${n.def?.label||n.key}，${sub}，${roleTxt}`}
              onClick={()=>onSelect(n.key)}
              onKeyDown={ev=>{if(ev.key==="Enter"||ev.key===" "){ev.preventDefault();onSelect(n.key);}}}>
              <rect className="bg" x={n.x} y={n.y} width={n.w} height={n.h} rx={10}/>
              {live&&<circle className="r3-live-dot" cx={n.x+n.w-12} cy={n.y+12} r={4} fill="#48647c"/>}
              {state==="done"&&<circle cx={n.x+n.w-12} cy={n.y+12} r={3.5} fill="#166553"/>}
              {state==="failed"&&<circle cx={n.x+n.w-12} cy={n.y+12} r={3.5} fill="#b42318"/>}
              <text className="title" x={n.x+11} y={n.y+23}>{n.def?.label||n.key}</text>
              <text className="sub" x={n.x+11} y={n.y+40}>{sub}{roleTxt?` · ${roleTxt}`:""}</text>
            </g>;
          })}
        </g>
      </svg>
    </div>
    {sDef&&sSt&&<div className="r3-inspector" aria-live="polite">
      <strong>{sDef.label||selected}<span className={`r3-pill ${sSt.state==="done"?"ok":sSt.state==="failed"?"bad":["running","waiting_external","running_external","selected"].includes(sSt.state)?"run":""}`}>{NODE_STATE_LABEL[sSt.state]||sSt.state}</span></strong>
      <div><small>角色</small><span>{ROLE_LABELS[sSt.decision_kind||sDef.role]||sDef.role}</span></div>
      <div><small>时间</small><span>{fmtTime(sSt.start)} → {fmtTime(sSt.end)}</span></div>
      <div><small>工具白名单</small><span>{(sDef.tools||[]).join("、")||"—"}</span></div>
      {sSt.safe_error&&<div style={{gridColumn:"1 / -1",color:"#b42318"}}><small style={{color:"#b42318"}}>异常说明</small><span>{sSt.safe_error}</span></div>}
      {sSt.output&&<div style={{gridColumn:"1 / -1"}}><small>回执与摘要</small><div className="r3-kv">{Object.entries(sSt.output).map(([k,v])=><span key={k}><em>{k}</em> <code>{typeof v==="string"?v.slice(0,48):JSON.stringify(v)}</code></span>)}</div></div>}
    </div>}
  </div>;
}

export function R4Workbench({api,r4Bundle,r5Bundle,go}){
  const [projects,setProjects]=useState([]);
  const [env,setEnv]=useState(null);
  const [searchQ,setSearchQ]=useState("");
  const [showNew,setShowNew]=useState(false);
  const [newTitle,setNewTitle]=useState("");
  const [newQuestion,setNewQuestion]=useState("");
  const [projectId,setProjectId]=useState("");
  const [projDetail,setProjDetail]=useState(null);
  const [subTab,setSubTab]=useState("work");
  const [goal,setGoal]=useState("");
  const [auxMode,setAuxMode]=useState("builtin");
  const [parentRoundId,setParentRoundId]=useState("");
  const [preview,setPreview]=useState(null);
  const [roundId,setRoundId]=useState("");
  const [roundDetail,setRoundDetail]=useState(null);
  const [selectedNode,setSelectedNode]=useState("r4_data_sample_check");
  const [offline,setOffline]=useState(false);
  const [retryTick,setRetryTick]=useState(0);
  const [drawer,setDrawer]=useState(null);
  const [busy,setBusy]=useState(false);
  const [err,setErr]=useState("");
  const [note,setNote]=useState("");
  const [dlgToken,setDlgToken]=useState(null);
  // Sources tab state
  const [srcTitle,setSrcTitle]=useState("");
  const [srcRole,setSrcRole]=useState("literature");
  const [srcText,setSrcText]=useState("");
  const [srcFile,setSrcFile]=useState(null);
  const [srcSearchQ,setSrcSearchQ]=useState({});
  const [srcHits,setSrcHits]=useState({});
  const [authSnaps,setAuthSnaps]=useState([]);
  const [pickSnap,setPickSnap]=useState("");
  // Memory & Method state
  const [memType,setMemType]=useState("candidate_explanation");
  const [memProp,setMemProp]=useState("");
  const [memSrc,setMemSrc]=useState("");
  // History import & compare state
  const [importR3Id,setImportR3Id]=useState("");
  const [cmpLeft,setCmpLeft]=useState("");
  const [cmpRight,setCmpRight]=useState("");
  const [cmpResult,setCmpResult]=useState(null);
  const goalRef=useRef();

  async function loadProjects(q=""){
    try{
      const r=await api("/r4/projects"+(q?`?q=${encodeURIComponent(q)}`:""));
      setProjects(r.projects||[]);
      setEnv(r.environment||null);
    }catch(e){setErr(e.message);}
  }
  async function loadProject(pid){
    if(!pid)return;
    try{
      const d=await api(`/r4/projects/${pid}`);
      setProjDetail(d);
      const srcs=await api("/research-v3/authorized-sources").catch(()=>({sources:[]}));
      setAuthSnaps((srcs.sources||[]).filter(x=>x.eligible));
    }catch(e){setErr(e.message);}
  }

  useEffect(()=>{loadProjects();},[]);
  useEffect(()=>{
    setPreview(null);setRoundId("");setRoundDetail(null);setSubTab("work");setDlgToken(null);setCmpResult(null);
    if(projectId)loadProject(projectId);else setProjDetail(null);
  },[projectId]);

  useEffect(()=>{
    setRoundDetail(null);setOffline(false);setDlgToken(null);
    if(!roundId)return;
    let alive=true,timer,seq=0;
    async function poll(){
      try{
        const next=await api(`/r4/rounds/${roundId}?after=${seq}`);
        if(!alive)return;
        setOffline(false);
        setRoundDetail(prev=>{
          if(!prev||prev.id!==next.id)return next;
          if(prev.round?.phase&&prev.round.phase!=="active"&&next.round?.phase==="active")return prev;
          if((next.last_seq??0)<(prev.last_seq??0))return prev;
          return {...next,events:next.events?.length?[...(prev.events||[]),...next.events]:prev.events||[]};
        });
        seq=next.last_seq??seq;
        const ph=next.round?.phase;
        if(ph&&ph!=="active"){
          if(projectId)loadProject(projectId);
          return;
        }
      }catch{if(alive)setOffline(true);}
      if(alive)timer=setTimeout(poll,650);
    }
    poll();
    return ()=>{alive=false;clearTimeout(timer);};
  },[roundId,retryTick]);

  async function doCreateProject(e){
    e.preventDefault();
    if(!newTitle.trim()||!newQuestion.trim())return;
    setBusy(true);setErr("");
    try{
      const r=await api("/r4/projects",{title:newTitle.trim(),question:newQuestion.trim()},"POST");
      setNewTitle("");setNewQuestion("");setShowNew(false);
      await loadProjects();
      setProjectId(r.id);
    }catch(e2){setErr(e2.message);}finally{setBusy(false);}
  }

  async function runPreview(overrides={}){
    const text=(overrides.goal??goal).trim();
    if(!text||!projectId)return;
    setErr("");setNote("");setBusy(true);
    try{
      const body={goal:text,aux_mode:overrides.aux_mode??auxMode};
      const pr=overrides.parent_round_id!==undefined?overrides.parent_round_id:parentRoundId;
      if(pr)body.parent_round_id=pr;
      if(overrides.grant_id)body.grant_id=overrides.grant_id;
      const res=await api(`/r4/projects/${projectId}/preview`,body,"POST");
      setPreview({...res,request:body,key:crypto.randomUUID()});
    }catch(e){setErr(e.message);}finally{setBusy(false);}
  }

  async function runApprove(){
    if(!preview?.request||!preview?.expected||!projectId)return;
    setErr("");setBusy(true);
    try{
      const r=await api(`/r4/projects/${projectId}/approve`,{request:preview.request,expected:preview.expected},"POST",preview.key);
      setPreview(null);
      setRoundId(r.round_id);
      setSelectedNode("r4_data_sample_check");
      await loadProject(projectId);
    }catch(e){setErr(e.message);}finally{setBusy(false);}
  }

  async function runControl(action){
    if(!roundId)return;
    setErr("");setBusy(true);
    try{
      const r=await api(`/r4/rounds/${roundId}/control`,{action},"POST");
      if(action==="reconcile"&&r?.status==="unresolved")setErr(r.message||"未找到已核验回执，保持待对账。");
      setRetryTick(v=>v+1);
      if(projectId)await loadProject(projectId);
    }catch(e){setErr(e.message);}finally{setBusy(false);}
  }

  async function runBackup(){
    setErr("");setNote("");setBusy(true);
    try{
      const r=await api("/r4/backup",{},"POST");
      setNote(`一致备份已创建：${r.backup_path}（${r.size_bytes} 字节）`);
    }catch(e){setErr(e.message);}finally{setBusy(false);}
  }

  async function uploadSource(e){
    e.preventDefault();
    if(!srcTitle.trim()||(!srcText.trim()&&!srcFile))return;
    setBusy(true);setErr("");
    try{
      const payload={role:srcRole,title:srcTitle.trim()};
      if(srcFile){
        const buf=await srcFile.arrayBuffer();
        const bytes=new Uint8Array(buf);
        let bin="";for(let i=0;i<bytes.length;i++)bin+=String.fromCharCode(bytes[i]);
        payload.mime=srcFile.name.toLowerCase().endsWith(".pdf")?"application/pdf":"text/plain";
        payload.content_b64=btoa(bin);
      }else{
        payload.mime="text/plain";payload.text=srcText;
      }
      await api(`/r4/projects/${projectId}/sources`,payload,"POST");
      setSrcTitle("");setSrcText("");setSrcFile(null);
      await loadProject(projectId);
      setNote("资料已登记并提取索引");
    }catch(e2){setErr(e2.message);}finally{setBusy(false);}
  }

  async function openReverse(type,id,label){
    try{
      const r=await api(`/r4/projects/${projectId}/reverse?type=${encodeURIComponent(type)}&id=${encodeURIComponent(id)}`);
      setDrawer({title:`反向引用 · ${label}`,kind:"reverse",data:r});
    }catch(e){setErr(e.message);}
  }

  async function addMemory(e){
    e.preventDefault();
    if(!memProp.trim()||!memSrc.trim())return;
    setBusy(true);setErr("");
    try{
      await api(`/r4/projects/${projectId}/memories`,{memory_type:memType,proposition:memProp.trim(),source_ref_id:memSrc.trim()},"POST");
      setMemProp("");await loadProject(projectId);
    }catch(e2){setErr(e2.message);}finally{setBusy(false);}
  }

  async function doImportR3(){
    if(!importR3Id.trim())return;
    setBusy(true);setErr("");
    try{
      const r=await api(`/r4/projects/${projectId}/imports/r3`,{r3_task_id:importR3Id.trim()},"POST");
      setImportR3Id("");await loadProject(projectId);
      setNote(r.replay?"已幂等复用现有 R3 关联（零重算）":"已只读关联历史 R3 成果（零重算）");
    }catch(e){setErr(e.message);}finally{setBusy(false);}
  }

  async function doCompare(){
    if(!cmpLeft||!cmpRight)return;
    setBusy(true);setErr("");
    try{
      setCmpResult(await api(`/r4/rounds/${cmpRight}/compare/${cmpLeft}`));
    }catch(e){setErr(e.message);}finally{setBusy(false);}
  }

  // ---- VIEW 1: PROJECT LIST ----
  if(!projectId){
    return <section className="r4" aria-label="持续研究项目">
      <div className="r4-head">
        <div className="r4-head-title">
          <h1>研究项目</h1>
          <div className="r4-sub">按轮次管理口径、文献与成果。</div>
        </div>
        <div className="r4-actions">
          <span className={`r3-pill ${env?.qwen_local?.available?"ok":"warn"}`}>{env?.qwen_local?.available?"Qwen 本地已锁":"Qwen 未就绪"}</span>
          <span className="r3-pill">远程 DeepSeek 默认关闭</span>
          <button type="button" className="primary" onClick={()=>setShowNew(v=>!v)}>{showNew?"收起":"新建项目"}</button>
        </div>
      </div>
      {err&&<div role="alert" className="r3-alert bad"><span>{err}</span><button type="button" onClick={()=>setErr("")}>关闭</button></div>}
      {showNew&&<form className="r3-card" onSubmit={doCreateProject} style={{display:"flex",flexDirection:"column",gap:10}}>
        <div className="r4-form-grid">
          <label>项目名称<input required maxLength={120} value={newTitle} onChange={e=>setNewTitle(e.target.value)} placeholder="例如：投资与产出描述性研究"/></label>
          <label>研究问题<input required maxLength={600} value={newQuestion} onChange={e=>setNewQuestion(e.target.value)} placeholder="简述课题目标与待验证范围"/></label>
        </div>
        <div className="r4-actions"><button type="submit" className="primary" disabled={busy}>创建项目</button></div>
      </form>}
      <div className="r3-card">
        <div className="r3-bar" style={{marginBottom:10}}>
          <input aria-label="搜索研究项目" placeholder="按项目名称或研究问题搜索…" value={searchQ}
            onChange={e=>{setSearchQ(e.target.value);loadProjects(e.target.value);}} style={{maxWidth:300}}/>
        </div>
        {!projects.length
          ?<p className="r3-empty">暂无研究项目。点击「新建项目」创建长期课题，或先在数据资产导入面板。</p>
          :<div className="r3-list">
            {projects.map(p=><button key={p.id} type="button" className="r3-row" onClick={()=>setProjectId(p.id)}>
              <span className="r3-row-title"><b>{p.title}</b><small>{p.question}</small></span>
              <span className="r3-pill r3-row-hide-sm">{p.round_count} 轮 · {p.reference_count} 资料</span>
              <span className={`r3-pill ${p.latest_round?(PHASE_META[p.latest_round.phase]?.cls||""):""}`}>{p.latest_round?(PHASE_META[p.latest_round.phase]?.label||p.latest_round.phase):"未运行"}</span>
              <span className="r3-row-hide-sm" style={{fontSize:".74rem",color:"var(--muted)"}}>{p.memory_count} 记忆</span>
            </button>)}
          </div>}
      </div>
    </section>;
  }

  // ---- VIEW 2: INSIDE PROJECT ----
  const proj=projDetail?.project;
  const rd=roundDetail?.round;
  const rSumm=rd?.summary||{};
  const rPlan=roundDetail?.plan||{};
  const cmp=rd?.comparison;
  const pm=rd?.phase?(PHASE_META[rd.phase]||{label:rd.phase,cls:""}):null;
  const workStage=roundId?(!rd||rd.phase==="active"?"running":"outcome"):(preview?"plan":"goal");

  return <section className="r4" aria-label="研究项目工作台">
    <div className="r4-head">
      <div className="r4-head-title">
        <div className="r3-bar" style={{marginBottom:4}}>
          <button type="button" onClick={()=>setProjectId("")}>← 全部项目</button>
          {pm&&roundId&&<span className={`r3-pill ${rd?.paused?"warn":pm.cls}`}>{rd?.paused?"已暂停":pm.label}</span>}
          {projDetail?.restored_marker&&<span className="r3-pill warn">备份恢复实例 · 新执行需重授权</span>}
        </div>
        <h1>{proj?.title||"加载项目…"}</h1>
        {proj?.question&&<div className="r4-sub">{proj.question}</div>}
      </div>
      <div className="r4-actions">
        {roundId&&subTab==="work"&&<button type="button" onClick={()=>{setRoundId("");setPreview(null);}}>新轮次</button>}
        <button type="button" disabled={busy} onClick={runBackup}>创建备份</button>
      </div>
    </div>

    <div className="r4-subtabs" role="tablist" aria-label="项目视图">
      {[["work","工作台"],["pilot","面板研究试验"],["sources","资料与文献"],["memory","记忆与方法"],["history","历史轮次"]].map(([k,lbl])=><button key={k} type="button" role="tab" aria-pressed={subTab===k} aria-selected={subTab===k} onClick={()=>setSubTab(k)}>{lbl}</button>)}
    </div>

    {err&&<div role="alert" className="r3-alert bad"><span>{err}</span><button type="button" onClick={()=>setErr("")}>关闭</button></div>}
    {note&&<div role="status" className="r3-alert info"><span>{note}</span><button type="button" onClick={()=>setNote("")}>关闭</button></div>}
    {offline&&<div role="alert" className="r3-alert warn"><span>连接中断，正在尝试补齐事件。</span><button type="button" onClick={()=>setRetryTick(v=>v+1)}>重新连接</button></div>}

    {/* TAB 1: WORKBENCH */}
    {subTab==="work"&&workStage==="goal"&&<>
      <div className="r3-compose">
        <textarea ref={goalRef} aria-label="本轮研究目标" maxLength={600}
          placeholder="例如：沿用上次口径，改用 V2，解释结果为什么变化。"
          value={goal} onChange={e=>setGoal(e.target.value)}/>
        <div className="r3-bar">
          <select aria-label="协作审阅入口" value={auxMode} onChange={e=>setAuxMode(e.target.value)}>
            {Object.entries(AUX_LABELS).map(([k,v])=><option key={k} value={k}>审阅入口：{v}</option>)}
          </select>
          {projDetail?.rounds?.length>0&&<select aria-label="显式父轮次" value={parentRoundId} onChange={e=>setParentRoundId(e.target.value)}>
            <option value="">自动识别父轮次</option>
            {projDetail.rounds.filter(x=>!x.detached).map(x=><option key={x.id} value={x.id}>R{x.round_no} · {x.dataset_name||""} V{x.snapshot_version||"?"}</option>)}
          </select>}
          <span className="r3-push"/>
          <button type="button" className="primary" disabled={busy||!goal.trim()} onClick={()=>runPreview()}>生成差异计划</button>
        </div>
      </div>
      <div className="r3-chips">
        {SAMPLE_PROMPTS.map(s=><button key={s.label} type="button" onClick={()=>{setGoal(s.text);goalRef.current?.focus();}}>{s.label}</button>)}
      </div>
      <div className="r3-card">
        <h2 style={{margin:"0 0 8px",fontSize:".94rem"}}>最近轮次</h2>
        {!projDetail?.rounds?.length
          ?<p className="r3-empty">尚无研究轮次。输入目标生成差异计划，一次批准后自动并行核对、执行并比较。</p>
          :<div className="r3-list">
            {projDetail.rounds.filter(x=>!x.detached).slice(0,8).map(r=><button key={r.id} type="button" className="r3-row" onClick={()=>{setRoundId(r.id);setSelectedNode("r4_compare_archive");}}>
              <span className="r3-row-title"><b>R{r.round_no} · {r.goal}</b><small>{r.dataset_name||"—"} V{r.snapshot_version??"—"} · {r.method_kind||"—"}{r.origin==="imported_r3"?" · 只读关联":""}</small></span>
              <span className="r3-pill r3-row-hide-sm">{r.estimate!=null?`结果 ${fmt(r.estimate,4)}`:"—"}</span>
              <span className={`r3-pill ${PHASE_META[r.phase]?.cls||""}`}>{PHASE_META[r.phase]?.label||r.phase}</span>
              <span className="r3-row-hide-sm" style={{fontSize:".73rem",color:"var(--muted)"}}>{r.comparison_status||""}</span>
            </button>)}
          </div>}
      </div>
    </>}

    {subTab==="work"&&workStage==="plan"&&preview&&(preview.status==="preview"?(()=>{
      const p=preview.plan;
      return <div className="r3-card">
        <div className="r3-plan-head">
          <div>
            <h2>差异计划卡 · {p.r3_summary_card?.dataset_name} V{p.r3_summary_card?.snapshot_version}</h2>
            <div className="r3-plan-sub">{p.raw_goal}</div>
          </div>
          <div className="r3-bar">
            <button type="button" onClick={()=>setPreview(null)}>修改目标</button>
            <button type="button" className="primary" disabled={busy} onClick={runApprove}>批准并运行</button>
          </div>
        </div>
        <div className="r4-grid-3">
          <div className="r4-diff-col"><h3>沿用项</h3><ul>{(p.reused||[]).length?p.reused.map((x,i)=><li key={i}>{x}</li>):<li>新建首轮（无父轮次）</li>}</ul></div>
          <div className="r4-diff-col chg"><h3>变化项</h3><ul>{(p.changed||[]).length?p.changed.map((x,i)=><li key={i}>{x}</li>):<li>无口径变化</li>}</ul></div>
          <div className="r4-diff-col risk"><h3>风险与边界</h3><ul>{(p.risks||[]).length?p.risks.map((x,i)=><li key={i}>{x}</li>):<li>{p.identification_boundary||"仅限本机隔离虚构 A0。"}</li>}</ul></div>
        </div>
        <div className="r3-details" style={{marginTop:12}}>
          <details>
            <summary>冻结计划摘要（文献 {p.frozen_refs?.length||0} · 记忆 {p.frozen_memories?.length||0} · R3 预演 {p.r3_expected?.slice(0,10)}…）</summary>
            <pre>{JSON.stringify({method_note:p.frozen_method_note,refs:p.frozen_refs?.map(r=>({title:r.title,version:r.version,page:r.page,inert:r.inert_source_only})),limits:p.limits,r3_expected:p.r3_expected},null,2)}</pre>
          </details>
        </div>
      </div>;
    })():preview.status==="clarify"?<div className="r3-card">
      <div className="r3-plan-head"><h2>需要明确口径</h2><button type="button" onClick={()=>setPreview(null)}>修订目标</button></div>
      <div className="r3-alert warn"><span>{preview.question}</span></div>
      {preview.options?.length>0&&<div className="r3-options">
        {preview.options.map((opt,i)=>{
          const isViewOpt=Boolean(opt.target_round_id||opt.left_round_id||opt.right_round_id);
          const lbl=opt.round_no!=null?`R${opt.round_no} · ${opt.dataset_name||""} V${opt.snapshot_version??"?"}${opt.exposure?` (${opt.exposure}→${opt.outcome})`:""}`:`${opt.dataset_name} V${opt.version}`;
          return <button key={opt.target_round_id||opt.parent_round_id||opt.left_round_id||opt.right_round_id||opt.grant_id||i} type="button" className="r3-opt-btn" disabled={busy}
            onClick={()=>{
              if(opt.target_round_id){setPreview(null);setRoundId(opt.target_round_id);}
              else if(opt.parent_round_id){runPreview({parent_round_id:opt.parent_round_id});}
              else if(opt.grant_id){runPreview({grant_id:opt.grant_id});}
            }}>
            <b>{lbl}</b>
            <span>{opt.goal||""}</span>
            <span className="r3-push">{isViewOpt?"查看 →":"选择 →"}</span>
          </button>;
        })}
      </div>}
    </div>:preview.status==="compare_only"?(()=>{
      const c=preview.comparison;
      return <div className="r3-card">
        <div className="r3-plan-head">
          <div>
            <h2>只读跨轮次对比 · R{preview.left_round_no} → R{preview.right_round_no}</h2>
            <div className="r3-plan-sub">{preview.reason}</div>
          </div>
          <div className="r3-bar">
            <button type="button" onClick={()=>setPreview(null)}>返回</button>
            <button type="button" onClick={()=>{setPreview(null);setRoundId(preview.left_round_id);}}>查看 R{preview.left_round_no}</button>
            <button type="button" className="primary" onClick={()=>{setPreview(null);setRoundId(preview.right_round_id);}}>查看 R{preview.right_round_no}</button>
          </div>
        </div>
        {c&&<>
          <div className="r4-cmp-grid" style={{marginBottom:12}}>
            <button type="button" className="r4-cmp-kpi" onClick={()=>setDrawer({title:`R${preview.left_round_no} 基线证据`,kind:"compare",data:c})}>
              <small>左侧 R{preview.left_round_no}（V{c.left?.snapshot_version??"—"} · {c.left?.sample_filter||"无筛选"}）</small>
              <strong>{fmt(c.left?.estimate_value,6)}</strong>
              <span>{c.left?.method_kind==="sen"?`有效 ${c.left?.sample?.valid_obs??"—"} 行 / ${c.left?.sample?.pairs??"—"} 对`:`N=${c.left?.sample?.N??"—"} / G=${c.left?.sample?.G??"—"}`}</span>
            </button>
            <button type="button" className="r4-cmp-kpi" onClick={()=>setDrawer({title:`R${preview.right_round_no} 目标证据`,kind:"compare",data:c})}>
              <small>右侧 R{preview.right_round_no}（V{c.right?.snapshot_version??"—"} · {c.right?.sample_filter||"无筛选"}）</small>
              <strong>{fmt(c.right?.estimate_value,6)}</strong>
              <span>{c.right?.method_kind==="sen"?`有效 ${c.right?.sample?.valid_obs??"—"} 行 / ${c.right?.sample?.pairs??"—"} 对`:`N=${c.right?.sample?.N??"—"} / G=${c.right?.sample?.G??"—"}`}</span>
            </button>
            <button type="button" className="r4-cmp-kpi" onClick={()=>setDrawer({title:"跨轮次差异与样本核对",kind:"compare",data:c})}>
              <small>差值方向 Δ（R{preview.right_round_no} − R{preview.left_round_no}）</small>
              <strong>{c.delta!=null?`${c.delta>=0?"+":""}${fmt(c.delta,6)}`:"不可比"}</strong>
              <span>{c.estimation_sample_diff?.same_sample_keys===true?"最终样本一致":c.estimation_sample_diff?.available?"最终样本变化":"样本证据不足"}</span>
            </button>
          </div>
          <div className={`r3-alert ${CMP_CLS[c.status]==="ok"?"info":CMP_CLS[c.status]==="warn"?"warn":"bad"}`}>
            <span>{c.explanation}</span>
            <span className={`r3-pill ${CMP_CLS[c.status]||""}`}>{c.status_label}</span>
          </div>
        </>}
      </div>;
    })():preview.status==="view_only"?<div className="r3-card">
      <div className="r3-plan-head"><h2>只读回看既有报告</h2><button type="button" onClick={()=>setPreview(null)}>返回</button></div>
      <div className="r3-alert info"><span>{preview.reason}</span><button type="button" className="primary" onClick={()=>{setPreview(null);setRoundId(preview.target_round_id);}}>打开原报告</button></div>
    </div>:<div className="r3-card">
      <div className="r3-plan-head"><h2>无法生成可执行计划</h2><button type="button" onClick={()=>setPreview(null)}>修订目标</button></div>
      <div className="r3-alert bad"><span>{preview.reason}</span></div>
      {preview.suggestions?.length>0&&<ul className="r3-suggest">{preview.suggestions.map((sg,i)=><li key={i}>{sg}</li>)}</ul>}
    </div>)}

    {subTab==="work"&&workStage==="running"&&(!rd?<div className="r3-card"><p className="r3-empty" role="status">正在加载轮次状态…</p></div>:<>
      <div className="r3-bar">
        <span className="r3-pill">R{rd.round_no} · {rPlan.r3_summary_card?.dataset_name} V{rPlan.r3_summary_card?.snapshot_version}</span>
        <span className="r3-pill">{AUX_LABELS[rPlan.aux_mode]||rPlan.aux_mode}</span>
        <span className="r3-push"/>
        {rd.paused?<button type="button" className="primary" onClick={()=>runControl("resume")}>继续</button>:<button type="button" onClick={()=>runControl("pause")}>暂停</button>}
        <button type="button" onClick={()=>runControl("cancel")}>取消</button>
        <button type="button" onClick={()=>runControl("revoke")}>撤销授权</button>
      </div>
      <R4Dag dag={rPlan.dag||{}} nodesState={rd.nodes||{}} selected={selectedNode} onSelect={setSelectedNode}/>
      {rPlan.aux_mode==="external_mcp"&&<div className="r3-card" style={{padding:14}}>
        <div className="r3-bar">
          <strong style={{fontSize:".84rem"}}>外部委托（R4 专属作用域）</strong>
          <button type="button" disabled={busy} onClick={async()=>{
            try{const r=await api(`/r4/rounds/${roundId}/delegations`,{label:"R4 MCP"},"POST");setDlgToken(r);setRetryTick(v=>v+1);}catch(e){setErr(e.message);}
          }}>签发委托</button>
        </div>
        {dlgToken&&<div className="r3-alert info" style={{marginTop:10,flexDirection:"column",alignItems:"flex-start"}}>
          <strong>一次性令牌（仅显示一次）</strong>
          <code style={{fontSize:".74rem"}}>{dlgToken.delegate_token}</code>
        </div>}
      </div>}
    </>)}

    {subTab==="work"&&workStage==="outcome"&&rd&&<>
      {(!rSumm.reportable||rd.phase==="needs_reconcile")&&<div role="alert" className={`r3-alert ${rSumm.reportable?"warn":"bad"}`}>
        <span>{rSumm.headline_reason||rd.terminal_reason||"轮次未通过核验"}</span>
        <div className="r3-bar">
          {rd.phase==="needs_reconcile"&&<button type="button" onClick={()=>runControl("reconcile")}>触发对账</button>}
          {rd.phase==="needs_reconcile"&&<button type="button" onClick={()=>runControl("cancel")}>取消</button>}
          <button type="button" className="primary" onClick={()=>{setRoundId("");setParentRoundId(rd.id);setGoal(rd.goal);}}>基于此轮修订</button>
        </div>
      </div>}

      <div className="r4-cmp-grid">
        <button type="button" className="r4-cmp-kpi" onClick={()=>setDrawer({title:"本轮主结果证据",kind:"claim",data:{round_id:rd.id,summary:rSumm,r3_report_sha256:rd.r3_report_sha256}})}>
          <small>本轮结果（{rSumm.method_kind==="sen"?"Sen 斜率":"Stata β"} · V{rSumm.snapshot_version??"—"}）</small>
          <strong>{fmt(rSumm.method_kind==="sen"?rSumm.sen_slope:rSumm.core?.b,6)}</strong>
          <span>点击查看不可变证据字段 →</span>
        </button>
        {cmp&&<>
          <button type="button" className="r4-cmp-kpi" onClick={()=>setDrawer({title:"上轮基线结果",kind:"compare",data:cmp})}>
            <small>上轮结果（V{cmp.left?.snapshot_version??"—"}）</small>
            <strong>{fmt(cmp.left?.estimate_value,6)}</strong>
            <span>{cmp.status_label}</span>
          </button>
          <button type="button" className="r4-cmp-kpi" onClick={()=>setDrawer({title:"跨轮次差异与公式",kind:"compare",data:cmp})}>
            <small>变化量 Δ（点击看公式）</small>
            <strong>{cmp.delta!=null?`${cmp.delta>=0?"+":""}${fmt(cmp.delta,6)}`:"不可比"}</strong>
            <span>{cmp.estimation_sample_diff?.same_sample_keys===true?"最终样本一致":cmp.estimation_sample_diff?.available?"最终样本变化":"样本证据不足"}</span>
          </button>
        </>}
      </div>

      {cmp&&<div className={`r3-alert ${CMP_CLS[cmp.status]==="ok"?"info":CMP_CLS[cmp.status]==="warn"?"warn":"bad"}`}>
        <span>{cmp.explanation}</span>
        <span className={`r3-pill ${CMP_CLS[cmp.status]||""}`}>{cmp.status_label}</span>
      </div>}

      {(rPlan.frozen_refs||[]).length>0&&<div className="r3-card" style={{padding:14}}>
        <strong style={{fontSize:".84rem"}}>关联文献与理论依据（点击打开原页摘录）</strong>
        <div className="r3-chips" style={{marginTop:8}}>
          {rPlan.frozen_refs.map(ref=><button key={ref.id} type="button" onClick={()=>setDrawer({title:`${ref.title} · 第 ${ref.page} 页`,kind:"ref",data:ref})}>
            {ref.role==="literature"?"文献":"理论"}：{ref.title} V{ref.version} (p.{ref.page}){ref.inert_source_only?" · 惰性指令已隔离":""}
          </button>)}
        </div>
      </div>}

      <div className="r3-bar">
        <span className="r3-pill">R{rd.round_no}</span>
        {rSumm.main_status&&<span className={`r3-pill ${rSumm.main_status==="verified"?"ok":"bad"}`}>主结果：{rSumm.main_status==="verified"?"已核验":rSumm.main_status}</span>}
        {rSumm.review_status&&rSumm.review_status!=="skipped"&&<span className={`r3-pill ${rSumm.review_status==="succeeded"?"ok":"warn"}`}>协作审阅：{rSumm.review_status==="succeeded"?"已完成":rSumm.review_status}</span>}
        <span className="r3-pill">形式证明：未证明</span>
        <span className="r3-push"/>
        {rd.report&&r4Bundle&&<button type="button" className="primary" onClick={()=>r4Bundle(rd.id)}>下载报告包 (ZIP)</button>}
        {rSumm.reportable&&rd.phase!=="needs_reconcile"&&<button type="button" onClick={()=>{setRoundId("");setParentRoundId(rd.id);}}>基于此轮继续</button>}
      </div>

      {Object.keys(rPlan.dag||{}).length>0&&<R4Dag dag={rPlan.dag} nodesState={rd.nodes||{}} selected={selectedNode} onSelect={setSelectedNode}/>}

      <div className="r3-details">
        {rd.report?.report_md&&<details><summary>研究报告（report.md）</summary><pre>{rd.report.report_md}</pre></details>}
        {rd.report?.evidence_index&&<details><summary>证据索引（{rd.report.evidence_index.entries?.length||0} 项）</summary><pre>{JSON.stringify(rd.report.evidence_index,null,2)}</pre></details>}
        <details><summary>执行尝试与事件（{(roundDetail?.events||[]).length} 条事件）</summary><pre>{(roundDetail?.events||[]).map(e=>`#${e.seq} ${fmtTime(e.at)} [${e.node}] ${e.verb} · ${e.note}`).join("\n")||"暂无事件"}</pre></details>
      </div>
    </>}

    {/* TAB 2: SOURCES & PDF */}
    {subTab==="sources"&&<div className="r3-card" style={{display:"flex",flexDirection:"column",gap:16}}>
      <form onSubmit={uploadSource} style={{display:"flex",flexDirection:"column",gap:10}}>
        <strong style={{fontSize:".9rem"}}>上传虚构文献 PDF 或理论文本</strong>
        <div className="r4-form-grid">
          <label>标题<input required value={srcTitle} onChange={e=>setSrcTitle(e.target.value)} placeholder="如：Fictional Training Note F-01"/></label>
          <label>类型<select value={srcRole} onChange={e=>setSrcRole(e.target.value)}><option value="literature">文献（PDF/文本）</option><option value="theory">理论假说</option></select></label>
          <label>文件（可选 PDF/TXT）<input type="file" accept=".pdf,.txt" onChange={e=>setSrcFile(e.target.files?.[0]||null)}/></label>
        </div>
        {!srcFile&&<textarea rows={3} placeholder="或直接粘贴纯文本内容…" value={srcText} onChange={e=>setSrcText(e.target.value)}/>}
        <div><button type="submit" className="primary" disabled={busy}>绑定来源</button></div>
      </form>
      <div className="r3-bar">
        <select aria-label="绑定已授权数据快照" value={pickSnap} onChange={e=>setPickSnap(e.target.value)}>
          <option value="">选择已获 compute 授权的数据快照…</option>
          {authSnaps.map(s=><option key={s.snapshot_id} value={s.snapshot_id}>{s.dataset_name} V{s.version}</option>)}
        </select>
        <button type="button" disabled={busy||!pickSnap} onClick={async()=>{
          try{await api(`/r4/projects/${projectId}/sources/snapshot`,{snapshot_id:pickSnap},"POST");setPickSnap("");await loadProject(projectId);}catch(e){setErr(e.message);}
        }}>绑定快照</button>
      </div>
      <div>
        {(projDetail?.references||[]).map(ref=><div className="r4-item" key={ref.id}>
          <div className="r4-item-head">
            <b>{ref.title} <span className="r3-pill">V{ref.version}</span></b>
            <div className="r4-actions">
              <span className="r3-pill">{ref.role}</span>
              {ref.inert_source_only&&<span className="r3-pill warn">惰性指令已隔离</span>}
              <button type="button" onClick={()=>openReverse(ref.role==="data_snapshot"?"dataset_snapshot":"reference",ref.role==="data_snapshot"?ref.snapshot_id:ref.id,ref.title)}>反查使用</button>
            </div>
          </div>
          <div className="r4-meta"><span>摘要 {String(ref.content_sha256||"").slice(0,12)}…</span><span>页数 {ref.page_count??1}</span><span>提取 {ref.extractor}</span>{ref.limitations?.length>0&&<span>限制：{ref.limitations.join("、")}</span>}</div>
          {ref.excerpt&&<div className="r4-quote">{ref.excerpt.slice(0,220)}</div>}
          {(ref.role==="literature"||ref.role==="theory")&&<div className="r3-bar">
            <input placeholder="按关键词检索原页…" value={srcSearchQ[ref.id]||""} onChange={e=>setSrcSearchQ(p=>({...p,[ref.id]:e.target.value}))} style={{maxWidth:240}}/>
            <button type="button" onClick={async()=>{
              const q=srcSearchQ[ref.id]||"";if(!q.trim())return;
              const r=await api(`/r4/projects/${projectId}/sources/${ref.id}/search?q=${encodeURIComponent(q)}`);
              setSrcHits(p=>({...p,[ref.id]:r.hits||[]}));
            }}>检索定位</button>
          </div>}
          {(srcHits[ref.id]||[]).map((h,i)=><div className="r4-quote" key={i}><b>第 {h.page} 页 · 第 {h.paragraph} 段</b>：{h.excerpt}</div>)}
        </div>)}
      </div>
    </div>}

    {/* TAB 3: MEMORY & METHODS */}
    {subTab==="memory"&&<div style={{display:"flex",flexDirection:"column",gap:16}}>
      <div className="r3-card">
        <h2 style={{margin:"0 0 10px",fontSize:".94rem"}}>长期研究记忆</h2>
        <form onSubmit={addMemory} className="r3-bar" style={{marginBottom:12}}>
          <select value={memType} onChange={e=>setMemType(e.target.value)}>{Object.entries(MEM_LABELS).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select>
          <input placeholder="命题或经验…" value={memProp} onChange={e=>setMemProp(e.target.value)} style={{flex:1,minWidth:180}}/>
          <input placeholder="来源 ID" value={memSrc} onChange={e=>setMemSrc(e.target.value)} style={{width:150}}/>
          <button type="submit" className="primary" disabled={busy}>保存</button>
        </form>
        {(projDetail?.memories||[]).map(m=><div className="r4-item" key={m.id}>
          <div className="r4-item-head">
            <b>{m.proposition}</b>
            <div className="r4-actions">
              <span className={`r3-pill ${m.status==="active"?(m.memory_type==="verified_fact"?"ok":"warn"):""}`}>{MEM_LABELS[m.memory_type]||m.memory_type} · V{m.version} · {m.status==="active"?"有效":"已停用"}</span>
              {m.status==="active"&&<button type="button" onClick={async()=>{
                await api(`/r4/projects/${projectId}/memories/${m.id}/deactivate`,{reason:"研究者停用"},"POST");
                await loadProject(projectId);
              }}>停用</button>}
            </div>
          </div>
          <div className="r4-meta"><span>来源 {String(m.source_ref_id||"").slice(0,12)}…</span><span>字段 {m.evidence_field}</span><span>等级 {m.verification_level}</span></div>
        </div>)}
      </div>
      <div className="r3-card">
        <h2 style={{margin:"0 0 10px",fontSize:".94rem"}}>结构化方法说明卡</h2>
        {(projDetail?.method_notes||[]).map(mn=><div className="r4-item" key={mn.id}>
          <div className="r4-item-head">
            <b>{mn.name} <span className="r3-pill">V{mn.version}</span></b>
            <div className="r4-actions">
              <span className="r3-pill">{mn.method_kind} · {mn.lean_status}</span>
              <button type="button" onClick={()=>openReverse("method_note",mn.id,mn.name)}>反查研究</button>
            </div>
          </div>
          <div className="r4-sub" style={{marginTop:0}}>{mn.purpose}</div>
          <div className="r4-meta"><span>停止条件：{(mn.stop_conditions||[]).join("、")}</span><span>不支持：{(mn.unsupported_inferences||[]).join("、")}</span></div>
        </div>)}
      </div>
    </div>}

    {/* TAB 5: R5 PANEL PILOT (SPEC-01/TFP_LP-PILOT) */}
    {subTab==="pilot"&&<R5PilotPanel api={api} projectId={projectId} r5Bundle={r5Bundle}/>}

    {/* TAB 4: HISTORY, R3 IMPORT & COMPARE */}
    {subTab==="history"&&<div style={{display:"flex",flexDirection:"column",gap:16}}>
      <div className="r3-card">
        <h2 style={{margin:"0 0 8px",fontSize:".94rem"}}>只读关联历史 R3 成果（零重算）</h2>
        <div className="r3-bar">
          <input placeholder="输入 R3 任务 ID…" value={importR3Id} onChange={e=>setImportR3Id(e.target.value)} style={{flex:1,maxWidth:360}}/>
          <button type="button" className="primary" disabled={busy||!importR3Id.trim()} onClick={doImportR3}>只读关联</button>
        </div>
      </div>
      <div className="r3-card">
        <h2 style={{margin:"0 0 8px",fontSize:".94rem"}}>跨轮次只读对比</h2>
        <div className="r3-bar">
          <select value={cmpLeft} onChange={e=>setCmpLeft(e.target.value)}><option value="">基线轮次…</option>{(projDetail?.rounds||[]).filter(x=>!x.detached).map(r=><option key={r.id} value={r.id}>R{r.round_no} · V{r.snapshot_version??"?"}</option>)}</select>
          <span>→</span>
          <select value={cmpRight} onChange={e=>setCmpRight(e.target.value)}><option value="">目标轮次…</option>{(projDetail?.rounds||[]).filter(x=>!x.detached).map(r=><option key={r.id} value={r.id}>R{r.round_no} · V{r.snapshot_version??"?"}</option>)}</select>
          <button type="button" disabled={busy||!cmpLeft||!cmpRight} onClick={doCompare}>对比</button>
        </div>
        {cmpResult&&<>
          <div className="r4-cmp-grid" style={{marginTop:10}}>
            <button type="button" className="r4-cmp-kpi" onClick={()=>setDrawer({title:"基线轮次证据",kind:"compare",data:cmpResult})}>
              <small>左侧（V{cmpResult.left?.snapshot_version??"—"} · {cmpResult.left?.sample_filter||"无筛选"}）</small>
              <strong>{fmt(cmpResult.left?.estimate_value,6)}</strong>
              <span>{cmpResult.left?.method_kind==="sen"?`有效 ${cmpResult.left?.sample?.valid_obs??"—"} 行 / ${cmpResult.left?.sample?.pairs??"—"} 对`:`N=${cmpResult.left?.sample?.N??"—"} / G=${cmpResult.left?.sample?.G??"—"}`}</span>
            </button>
            <button type="button" className="r4-cmp-kpi" onClick={()=>setDrawer({title:"目标轮次证据",kind:"compare",data:cmpResult})}>
              <small>右侧（V{cmpResult.right?.snapshot_version??"—"} · {cmpResult.right?.sample_filter||"无筛选"}）</small>
              <strong>{fmt(cmpResult.right?.estimate_value,6)}</strong>
              <span>{cmpResult.right?.method_kind==="sen"?`有效 ${cmpResult.right?.sample?.valid_obs??"—"} 行 / ${cmpResult.right?.sample?.pairs??"—"} 对`:`N=${cmpResult.right?.sample?.N??"—"} / G=${cmpResult.right?.sample?.G??"—"}`}</span>
            </button>
            <button type="button" className="r4-cmp-kpi" onClick={()=>setDrawer({title:"跨轮次差异与样本核对",kind:"compare",data:cmpResult})}>
              <small>差值 Δ（右 − 左）</small>
              <strong>{cmpResult.delta!=null?`${cmpResult.delta>=0?"+":""}${fmt(cmpResult.delta,6)}`:"不可比"}</strong>
              <span>{cmpResult.estimation_sample_diff?.same_sample_keys===true?"最终样本一致":cmpResult.estimation_sample_diff?.available?"最终样本变化":"样本证据不足"}</span>
            </button>
          </div>
          <div className={`r3-alert ${CMP_CLS[cmpResult.status]==="ok"?"info":CMP_CLS[cmpResult.status]==="warn"?"warn":"bad"}`} style={{marginTop:10}}>
            <span>{cmpResult.explanation}</span><span className={`r3-pill ${CMP_CLS[cmpResult.status]||""}`}>{cmpResult.status_label}</span>
          </div>
        </>}
      </div>
      <div className="r3-card">
        <h2 style={{margin:"0 0 8px",fontSize:".94rem"}}>全部轮次</h2>
        {(projDetail?.rounds||[]).map(r=><div className="r4-item" key={r.id}>
          <div className="r4-item-head">
            <b>R{r.round_no} · {r.goal}</b>
            <div className="r4-actions">
              <span className={`r3-pill ${PHASE_META[r.phase]?.cls||""}`}>{r.detached?"已撤回":(PHASE_META[r.phase]?.label||r.phase)}</span>
              <button type="button" onClick={()=>{setRoundId(r.id);setSubTab("work");}}>查看</button>
              {r.origin==="imported_r3"&&!r.detached&&<button type="button" onClick={async()=>{
                await api(`/r4/projects/${projectId}/imports/r3/${r.id}/unbind`,{},"POST");
                await loadProject(projectId);
              }}>撤回关联</button>}
            </div>
          </div>
          <div className="r4-meta"><span>来源 {r.origin}</span><span>数据集 {r.dataset_name||"—"} V{r.snapshot_version??"—"}</span><span>结果 {fmt(r.estimate,6)}</span></div>
        </div>)}
      </div>
    </div>}

    {/* EVIDENCE SLIDE-OVER DRAWER */}
    {drawer&&<div className="r4-drawer-backdrop" onClick={()=>setDrawer(null)}>
      <aside className="r4-drawer" role="dialog" aria-modal="true" aria-label={drawer.title} onClick={e=>e.stopPropagation()}>
        <div className="r4-item-head"><h2>{drawer.title}</h2><button type="button" onClick={()=>setDrawer(null)}>关闭</button></div>
        {drawer.kind==="ref"&&<>
          <div className="r4-meta"><span>{drawer.data.role==="literature"?"文献原话":"理论假说（待证）"}</span><span>V{drawer.data.version}</span><span>第 {drawer.data.page} 页第 {drawer.data.paragraph} 段</span></div>
          {drawer.data.inert_source_only&&<div className="r3-alert warn"><span>含惰性测试指令文本，仅作原文引用，无权变更计划或授权。</span></div>}
          <div className="r4-quote">{drawer.data.excerpt}</div>
          <pre>{JSON.stringify({id:drawer.data.id,content_sha256:drawer.data.content_sha256,extractor:drawer.data.extractor},null,2)}</pre>
        </>}
        {drawer.kind!=="ref"&&<pre>{JSON.stringify(drawer.data,null,2)}</pre>}
      </aside>
    </div>}
  </section>;
}
