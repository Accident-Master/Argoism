import React,{useState,useEffect,useMemo,useRef} from "react";
import "./r3.css";

const MODEL_ROLES=["ln数字化转型","size","lage","cflow","qycs","dual","employ","bods","idr","MARKET"];
const AUX_LABELS={builtin:"内置规则",qwen_local:"本地 Qwen",managed:"托管进程",external_mcp:"外部 MCP"};
const TOOL_LABELS={
  reconcile_missing_and_singletons:"缺失与单例流失勾稽",
  verify_dual_engine_sample_summary:"双引擎样本与簇数核对",
  audit_sen_pair_coverage:"Sen 配对覆盖与同值 X 核对",
  summarize_sen_distribution:"Sen 变量分布摘要",
};
const ROLE_LABELS={
  rule:"规则",agent_check:"只读核对",human:"负责人批准",engine:"计量引擎",
  agent_aux:"辅助核对",model_assisted:"本地模型选择",rule_fallback:"规则接管",
  managed_client:"托管客户端",external_mcp:"外部 MCP",archive:"本地归档",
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
  waiting:"待执行",ready:"就绪",running:"运行中",waiting_external:"等待外部",
  running_external:"外部选择中",selected:"已选择",done:"完成",failed:"失败",skipped:"跳过",
  cancelled:"已取消",revoked:"已撤销",
};
const SAMPLE_GOALS=[
  {label:"TWFE + 留一诊断",text:"分析已授权面板中数字化转型对企业生产率 TFP_LP 的关系，使用双向固定效应并做逐企业留一敏感性检查。"},
  {label:"Sen 描述斜率",text:"仅描述 invest 与 output_idx 的关系，使用 Sen 斜率。"},
];
const fmt=(v,d=4)=>{
  if(v==null||!Number.isFinite(Number(v)))return "—";
  const n=Number(v);
  if(Math.abs(n)>=1000||(Math.abs(n)>0&&Math.abs(n)<1e-4))return n.toExponential(3);
  return Number(n.toFixed(d)).toString();
};
const fmtEx=v=>(v==null||!Number.isFinite(Number(v)))?"—":Number(v).toPrecision(7);
const fmtTime=iso=>{
  if(!iso)return "—";
  try{return new Date(iso).toLocaleTimeString("zh-CN",{hour12:false})}catch{return iso}
};
const fmtDateShort=iso=>{
  if(!iso)return "—";
  try{return new Date(iso).toLocaleString("zh-CN",{hour12:false,month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit"})}catch{return iso}
};
const fmtFilters=fs=>{
  if(!fs?.length)return "";
  return fs.map(f=>f.operator==="between"&&Array.isArray(f.value)&&f.value.length===2
    ?`${f.field} ${f.value[0]}–${f.value[1]}`
    :`${f.field} ${f.operator} ${JSON.stringify(f.value)}`).join("、");
};
const fmtRoleUnit=(detailList,sourceCol)=>{
  const meta=(detailList||[]).find(d=>(d.source_col||d.name)===sourceCol);
  if(!meta)return "";
  const typ=meta.physical_type||"";
  const unit=meta.unit||"未标注单位";
  return typ?`（${typ} · ${unit}）`:`（${unit}）`;
};

function readHashTask(){
  const m=/^#r3=([a-zA-Z0-9-]+)$/.exec(window.location.hash||"");
  return m?m[1]:"";
}
function writeHashTask(id){
  const target=id?`#r3=${id}`:"";
  if((window.location.hash||"")!==target){
    window.history.replaceState(null,"",window.location.pathname+window.location.search+target);
  }
}

function layoutDag(dag){
  const keys=Object.keys(dag||{});
  if(!keys.length)return {nodes:[],edges:[],width:900,height:240};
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
  keys.forEach(k=>{
    const d=depths[k];
    if(!cols.has(d))cols.set(d,[]);
    cols.get(d).push(k);
  });
  const colW=166,nodeW=142,nodeH=54,rowGap=72,padX=20,padY=26;
  const maxRows=Math.max(1,...[...cols.values()].map(a=>a.length));
  const height=Math.max(210,maxRows*rowGap+padY*2+20);
  const pos={};
  const nodes=[];
  [...cols.keys()].sort((a,b)=>a-b).forEach(d=>{
    const list=cols.get(d);
    const blockH=(list.length-1)*rowGap+nodeH;
    const y0=(height-blockH)/2;
    list.forEach((k,i)=>{
      const x=padX+d*colW;
      const y=y0+i*rowGap;
      pos[k]={x,y};
      nodes.push({key:k,x,y,w:nodeW,h:nodeH,def:dag[k]});
    });
  });
  const edges=[];
  keys.forEach(k=>{
    (dag[k]?.deps||[]).filter(d=>d in pos).forEach(d=>{
      const a=pos[d],b=pos[k];
      const x1=a.x+nodeW,y1=a.y+nodeH/2,x2=b.x,y2=b.y+nodeH/2;
      const mx=(x1+x2)/2;
      edges.push({id:`${d}->${k}`,from:d,to:k,d:`M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}`});
    });
  });
  const maxCol=Math.max(...cols.keys());
  const width=padX*2+maxCol*colW+nodeW+16;
  return {nodes,edges,width,height};
}

function R3Dag({dag,nodesState,selected,onSelect}){
  const [zoom,setZoom]=useState(1);
  const [pan,setPan]=useState({x:0,y:0});
  const drag=useRef(null);
  const layout=useMemo(()=>layoutDag(dag),[dag]);
  const selectedDef=selected?dag?.[selected]:null;
  const selectedSt=selected?nodesState?.[selected]:null;

  const onPointerDown=e=>{
    if(e.target.closest(".r3-node"))return;
    drag.current={x:e.clientX-pan.x,y:e.clientY-pan.y};
    e.currentTarget.setPointerCapture(e.pointerId);
  };
  const onPointerMove=e=>{
    if(!drag.current)return;
    setPan({x:e.clientX-drag.current.x,y:e.clientY-drag.current.y});
  };
  const onPointerUp=()=>{drag.current=null};
  const reset=()=>{setZoom(1);setPan({x:0,y:0})};

  return <div className="r3-dag-box">
    <div className="r3-dag-tools">
      <strong>执行进程树</strong>
      <span className="r3-push"/>
      <button type="button" aria-label="缩小进程树" onClick={()=>setZoom(z=>Math.max(0.65,Number((z-0.15).toFixed(2))))}>−</button>
      <span style={{minWidth:38,textAlign:"center"}}>{Math.round(zoom*100)}%</span>
      <button type="button" aria-label="放大进程树" onClick={()=>setZoom(z=>Math.min(1.6,Number((z+0.15).toFixed(2))))}>+</button>
      <button type="button" onClick={reset}>重置</button>
    </div>
    <div className="r3-dag-viewport" onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onPointerCancel={onPointerUp}>
      <svg className="r3-dag-svg" viewBox={`0 0 ${layout.width} ${layout.height}`} role="group" aria-label="研究任务并行进程图">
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
              aria-label={`${n.def?.label||n.key}，状态：${sub}，角色：${roleTxt}`}
              onClick={()=>onSelect(n.key)}
              onKeyDown={ev=>{if(ev.key==="Enter"||ev.key===" "){ev.preventDefault();onSelect(n.key)}}}>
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
    {selectedDef&&selectedSt&&<div className="r3-inspector" aria-live="polite">
      <strong>
        {selectedDef.label||selected}
        <span className={`r3-pill ${selectedSt.state==="done"?"ok":selectedSt.state==="failed"?"bad":["running","waiting_external","running_external","selected"].includes(selectedSt.state)?"run":""}`}>
          {NODE_STATE_LABEL[selectedSt.state]||selectedSt.state}
        </span>
      </strong>
      <div><small>执行角色</small><span>{ROLE_LABELS[selectedSt.decision_kind||selectedDef.role]||selectedDef.role}</span></div>
      <div><small>时间</small><span>{fmtTime(selectedSt.start)} → {fmtTime(selectedSt.end)}</span></div>
      <div><small>尝试次数{selectedSt.thread_id?" · 线程 ID":""}</small><span>{selectedSt.attempts??0}{selectedSt.thread_id?` · ${selectedSt.thread_id}`:""}</span></div>
      {selectedSt.safe_error&&<div style={{gridColumn:"1 / -1",color:"#b42318"}}><small style={{color:"#b42318"}}>异常说明</small><span>{selectedSt.safe_error}</span></div>}
      {selectedSt.output&&<div style={{gridColumn:"1 / -1"}}><small>输出摘要</small><div className="r3-kv">{Object.entries(selectedSt.output).map(([k,v])=><span key={k}><em>{k}</em> <code>{typeof v==="string"?v.slice(0,48):JSON.stringify(v)}</code></span>)}</div></div>}
    </div>}
  </div>;
}

function R3CoefChart({items,mapping}){
  const [showAll,setShowAll]=useState(false);
  const [active,setActive]=useState(null);
  const roles=showAll?MODEL_ROLES:[MODEL_ROLES[0]];
  const rows=[];
  for(const role of roles){
    const byM={};
    for(const it of (items||[])){
      if(it.variable===role)byM[it.metric]=it.stata;
    }
    if(byM.b==null||byM.lower==null||byM.upper==null)continue;
    rows.push({
      role,label:mapping?.[role]&&mapping[role]!==role?mapping[role]:role,
      b:Number(byM.b),se:Number(byM.se),p:Number(byM.p),lo:Number(byM.lower),hi:Number(byM.upper),
      core:role===MODEL_ROLES[0],
    });
  }
  if(!rows.length)return null;
  const xs=rows.flatMap(r=>[r.lo,r.hi,0]);
  const rawMin=Math.min(...xs),rawMax=Math.max(...xs);
  const pad=Math.max(1e-6,(rawMax-rawMin)*0.12);
  const minX=rawMin-pad,maxX=rawMax+pad;
  const W=520,left=136,right=20,top=16,rowH=32,bottom=30;
  const H=top+rows.length*rowH+bottom;
  const sx=v=>left+((v-minX)/(maxX-minX))*(W-left-right);
  const zeroX=sx(0);
  const focus=rows.find(r=>r.role===active)||rows[0];
  return <div className="r3-chart">
    <div className="r3-chart-head">
      <strong>系数与 95% 区间（Stata 主估计）</strong>
      <div className="r3-seg" role="group" aria-label="系数图范围">
        <button type="button" aria-pressed={!showAll} onClick={()=>setShowAll(false)}>核心项</button>
        <button type="button" aria-pressed={showAll} onClick={()=>setShowAll(true)}>含控制项</button>
      </div>
    </div>
    <svg className="r3-svg" viewBox={`0 0 ${W} ${H}`} role="img" aria-label="系数与95%置信区间图">
      <line x1={zeroX} y1={top-4} x2={zeroX} y2={H-bottom+4} stroke="#9aa1af" strokeDasharray="4 3" strokeWidth="1.2"/>
      {[minX,0,maxX].filter((v,i,a)=>i===0||Math.abs(v-a[i-1])>(maxX-minX)*0.08).map((t,i)=><g key={i}>
        <text x={sx(t)} y={H-bottom+20} textAnchor="middle" fontSize="10" fill="#646873">{fmt(t,3)}</text>
      </g>)}
      <line x1={left} y1={H-bottom+4} x2={W-right} y2={H-bottom+4} stroke="#e4e5e8"/>
      {rows.map((r,idx)=>{
        const y=top+idx*rowH+rowH/2;
        const c=r.core?"#48647c":"#4e5668";
        return <g key={r.role} tabIndex={0} role="button" style={{cursor:"pointer"}}
          aria-label={`${r.label}: β=${fmtEx(r.b)}, 95%[${fmtEx(r.lo)}, ${fmtEx(r.hi)}]`}
          onMouseEnter={()=>setActive(r.role)} onFocus={()=>setActive(r.role)}>
          {focus.role===r.role&&<rect x={4} y={y-12} width={W-8} height={24} rx={5} fill="#f2f5fe"/>}
          <text x={left-10} y={y+4} textAnchor="end" fontSize="11" fontWeight={r.core?600:450} fill={r.core?"#191b20":"#4a5160"}>{r.label}</text>
          <line x1={sx(r.lo)} y1={y} x2={sx(r.hi)} y2={y} stroke={c} strokeWidth={r.core?2.4:1.8}/>
          <line x1={sx(r.lo)} y1={y-4} x2={sx(r.lo)} y2={y+4} stroke={c} strokeWidth="1.5"/>
          <line x1={sx(r.hi)} y1={y-4} x2={sx(r.hi)} y2={y+4} stroke={c} strokeWidth="1.5"/>
          <circle cx={sx(r.b)} cy={y} r={r.core?5:3.8} fill={c} stroke="#fff" strokeWidth="1.4"/>
        </g>;
      })}
    </svg>
    <div className="r3-readout" aria-live="polite">
      <b>{focus.label}</b><span>β {fmtEx(focus.b)}</span><span>SE {fmtEx(focus.se)}</span><span>p {fmtEx(focus.p)}</span><span>95% [{fmt(focus.lo,4)}, {fmt(focus.hi,4)}]</span>
    </div>
  </div>;
}

function R3SampleBars({sample}){
  if(!sample)return null;
  const total=Math.max(1,Number(sample.raw_rows||sample.complete||sample.N||1));
  const rows=[{label:"授权投影",n:sample.raw_rows??sample.complete??sample.N,loss:0,cls:""}];
  if(sample.complete!=null){
    rows.push({label:"完整案例",n:sample.complete,loss:sample.missing_dropped||0,cls:"drop"});
  }
  let cur=sample.complete??sample.N??0;
  (sample.rounds||[]).forEach((d,i)=>{
    cur=Math.max(0,cur-d);
    rows.push({label:`单例第${i+1}轮`,n:cur,loss:d,cls:"drop"});
  });
  rows.push({label:`最终 (${sample.G??"—"} 簇)`,n:sample.N,loss:0,cls:"final"});
  return <div className="r3-chart">
    <div className="r3-chart-head"><strong>样本筛选路径</strong></div>
    <div className="r3-bars">
      {rows.map((r,i)=><div className="r3-bar-row" key={i}>
        <span>{r.label}</span>
        <div className="r3-bar-track"><div className={`r3-bar-fill ${r.cls}`} style={{width:`${Math.max(2,Math.min(100,((r.n||0)/total)*100))}%`}}/></div>
        <span className="r3-bar-num">{r.n??"—"}{r.loss>0?` (−${r.loss})`:""}</span>
      </div>)}
    </div>
  </div>;
}

function R3LooChart({loo}){
  const [active,setActive]=useState(null);
  if(!loo)return null;
  const allowed=Boolean(loo.disclosure_allowed)&&Number(loo.restricted_count||0)===0;
  const okItems=allowed?(loo.internal_runs||[]).filter(r=>r.diagnostic==="ok"&&Number.isFinite(Number(r.b))):[];
  const mainB=Number(loo.main_primary_b);
  const complete=loo.status==="complete";
  // STRICT UNIFIED DISCLOSURE: hide chart, range, delta, and sign counts whenever ANY subset < 30!
  if(!allowed||!okItems.length){
    return <div className="r3-chart">
      <div className="r3-chart-head">
        <strong>逐企业留一敏感性检查（{loo.succeeded}/{loo.planned_entities} · {loo.algorithm}）</strong>
        <div className="r3-env">
          <span className={`r3-pill ${allowed?"ok":"warn"}`}>{allowed?(complete?"全覆盖":"覆盖不完整"):"低簇披露受限"}</span>
          {loo.restricted_count>0&&<span className="r3-pill warn">受限 {loo.restricted_count} 家</span>}
          {loo.failed>0&&<span className="r3-pill bad">失败 {loo.failed} 家</span>}
        </div>
      </div>
      <p style={{margin:0,fontSize:".8rem",color:"var(--muted)"}}>
        {loo.disclosure_reason||loo.note} 主估计（Stata 18）已独立核验保留。
      </p>
    </div>;
  }
  const vals=okItems.map(r=>Number(r.b)).concat([mainB]);
  const rawMin=Math.min(...vals),rawMax=Math.max(...vals);
  const pad=Math.max(1e-6,(rawMax-rawMin)*0.18);
  const minX=rawMin-pad,maxX=rawMax+pad;
  const W=760,H=124,left=36,right=24,cy=58;
  const sx=v=>left+((v-minX)/(maxX-minX))*(W-left-right);
  const focus=active!=null?okItems[active]:null;
  return <div className="r3-chart">
    <div className="r3-chart-head">
      <strong>逐企业留一敏感性分布（{loo.succeeded}/{loo.planned_entities} · {loo.algorithm}）</strong>
      <div className="r3-env">
        <span className={`r3-pill ${complete?"ok":"warn"}`}>{complete?"全覆盖":"覆盖不完整"}</span>
        <span className="r3-pill">最大变化 {fmt(loo.max_abs_delta,4)}</span>
        <span className="r3-pill">符号变化 {loo.sign_changes??0}</span>
      </div>
    </div>
    <svg className="r3-svg" viewBox={`0 0 ${W} ${H}`} role="img" aria-label="逐企业留一系数分布图">
      <line x1={left} y1={cy} x2={W-right} y2={cy} stroke="#dce1eb" strokeWidth="2"/>
      <line x1={sx(mainB)} y1={16} x2={sx(mainB)} y2={92} stroke="#48647c" strokeWidth="2" strokeDasharray="4 3"/>
      <text x={sx(mainB)} y={12} textAnchor="middle" fontSize="10" fill="#48647c" fontWeight="600">主估计 {fmt(mainB,4)}</text>
      {okItems.map((it,idx)=>{
        const x=sx(Number(it.b));
        const jitter=((idx%5)-2)*7;
        const on=active===idx;
        return <circle key={it.entity_key_hash||idx} cx={x} cy={cy+jitter} r={on?6:4.2}
          fill={on?"#166553":"#5b7399"} fillOpacity={on?1:0.78} stroke="#fff" strokeWidth="1.2"
          tabIndex={0} role="button" style={{cursor:"pointer"}}
          aria-label={`留一 #${it.entity_key_hash}: β=${fmtEx(it.b)}, 变化=${fmtEx(it.delta_from_main)}, N=${it.N}, G=${it.G}`}
          onMouseEnter={()=>setActive(idx)} onFocus={()=>setActive(idx)}/>;
      })}
      <text x={left} y={110} textAnchor="start" fontSize="10" fill="#646873">{fmt(minX,4)}</text>
      <text x={W-right} y={110} textAnchor="end" fontSize="10" fill="#646873">{fmt(maxX,4)}</text>
    </svg>
    <div className="r3-readout" aria-live="polite">
      {focus
        ?<><b>企业键 #{focus.entity_key_hash}</b><span>β {fmtEx(focus.b)}</span><span>Δ {fmtEx(focus.delta_from_main)}</span><span>N={focus.N} / G={focus.G}</span><span>额外剔除 {focus.extra_dropped??0}</span></>
        :<><span>范围 [{fmt(loo.min_b,4)}, {fmt(loo.max_b,4)}]</span><span>失败 {loo.failed??0}</span><span>悬停或聚焦圆点查看单次留一详情</span></>}
    </div>
  </div>;
}

export function R3Workbench({api,r3Bundle,go,onSwitchTab}){
  const [home,setHome]=useState(null);
  const [goal,setGoal]=useState("");
  const [auxMode,setAuxMode]=useState("builtin");
  const [parentPlanId,setParentPlanId]=useState(null);
  const [preview,setPreview]=useState(null);
  const [taskId,setTaskId]=useState(()=>readHashTask());
  const [detail,setDetail]=useState(null);
  const [selectedNode,setSelectedNode]=useState("goal_parse");
  const [offline,setOffline]=useState(false);
  const [retryTick,setRetryTick]=useState(0);
  const [busy,setBusy]=useState(false);
  const [err,setErr]=useState("");
  const [dlgToken,setDlgToken]=useState(null);
  const [dlgLabel,setDlgLabel]=useState("MCP Client");
  const goalRef=useRef();

  async function refreshHome(){
    try{
      const h=await api("/r3");
      setHome(h);
    }catch(e){setErr(e.message)}
  }
  useEffect(()=>{refreshHome()},[]);

  useEffect(()=>{
    writeHashTask(taskId);
    setDetail(null);setOffline(false);setDlgToken(null);
    if(!taskId)return;
    let alive=true,timer,seq=0;
    async function poll(){
      try{
        const next=await api(`/r3/tasks/${taskId}?after=${seq}`);
        if(!alive)return;
        setOffline(false);
        setDetail(prev=>{
          if(!prev||prev.id!==next.id){
            return next;
          }
          if(prev.task?.phase&&prev.task.phase!=="active"&&next.task?.phase==="active"){
            return prev;
          }
          if((next.last_seq??0)<(prev.last_seq??0)){
            return prev;
          }
          const mergedEvents=next.events?.length?[...(prev.events||[]),...next.events]:prev.events||[];
          return {...next,events:mergedEvents};
        });
        seq=next.last_seq??seq;
        const phase=next.task?.phase;
        if(phase&&phase!=="active"){
          refreshHome();
          return;
        }
      }catch{
        if(alive)setOffline(true);
      }
      if(alive)timer=setTimeout(poll,650);
    }
    poll();
    return ()=>{alive=false;clearTimeout(timer)};
  },[taskId,retryTick]);

  async function runPreview(overrides={}){
    const text=(overrides.goal??goal).trim();
    if(!text)return;
    setErr("");setBusy(true);
    try{
      const body={goal:text,aux_mode:overrides.aux_mode??auxMode};
      if(overrides.grant_id)body.grant_id=overrides.grant_id;
      const revFrom=overrides.previous_plan_id!==undefined?overrides.previous_plan_id:parentPlanId;
      if(revFrom)body.previous_plan_id=revFrom;
      const res=await api("/r3/preview",body,"POST");
      setPreview({...res,request:body,key:crypto.randomUUID(),request_goal:text,request_aux:body.aux_mode});
    }catch(e){setErr(e.message)}finally{setBusy(false)}
  }

  async function runApprove(){
    if(!preview?.request||!preview?.expected)return;
    setErr("");setBusy(true);
    try{
      const body={
        request:preview.request,
        expected:preview.expected,
      };
      const res=await api("/r3/approve",body,"POST",preview.key);
      setPreview(null);
      setParentPlanId(null);
      setTaskId(res.task_id);
      setSelectedNode("data_check");
      await refreshHome();
    }catch(e){setErr(e.message)}finally{setBusy(false)}
  }

  async function runControl(action){
    if(!taskId)return;
    if(action==="revoke"&&!window.confirm("撤销授权后将停止剩余分支并保留现有诊断记录，确认继续？"))return;
    setErr("");setBusy(true);
    try{
      const res=await api(`/r3/tasks/${taskId}/control`,{action},"POST");
      if(action==="reconcile"&&res?.status==="unresolved"){
        setErr(res.message||"未找到已核验回执，任务保持待对账状态（未重发）。");
      }
      setRetryTick(v=>v+1);
      await refreshHome();
    }catch(e){setErr(e.message)}finally{setBusy(false)}
  }

  async function issueDelegate(){
    if(!taskId)return;
    setErr("");setBusy(true);
    try{
      const r=await api(`/r3/tasks/${taskId}/delegations`,{
        label:dlgLabel||"MCP Client",
        allowed_nodes:["aux_route"],
        allowed_actions:["read","claim","submit","report"],
        expires_in_seconds:600,
        disclosure_scope:"summary",
      },"POST");
      setDlgToken(r);
      setRetryTick(v=>v+1);
    }catch(e){setErr(e.message)}finally{setBusy(false)}
  }

  async function revokeDelegate(id){
    if(!taskId)return;
    setErr("");setBusy(true);
    try{
      await api(`/r3/tasks/${taskId}/delegations/${id}/revoke`,{},"POST");
      setRetryTick(v=>v+1);
    }catch(e){setErr(e.message)}finally{setBusy(false)}
  }

  function resetToGoal(seedText="",fromPlanId=null){
    setTaskId("");setDetail(null);setPreview(null);setDlgToken(null);setErr("");
    setParentPlanId(fromPlanId);
    if(seedText)setGoal(seedText);
    setTimeout(()=>goalRef.current?.focus(),40);
  }

  const stage=taskId
    ?(!detail||detail.task?.phase==="active"?"running":"outcome")
    :(preview?"plan":"goal");
  const pm=detail?.task?.phase?(PHASE_META[detail.task.phase]||{label:detail.task.phase,cls:""}):null;
  const pauseLabel=detail?.task?.paused?(detail.task.pause_requested?"暂停请求中":"已暂停"):null;
  const qwenReady=Boolean(home?.environment?.qwen_local?.available);
  const summary=detail?.task?.summary||{};
  const card=detail?.plan?.summary_card||{};
  const reportable=Boolean(summary.reportable&&!summary.quarantined);
  const isTwfe=detail?.plan?.method_kind==="twfe";
  const isSen=detail?.plan?.method_kind==="sen";
  const auxDec=summary.aux_decision||detail?.task?.aux_decision;
  const auxExec=summary.aux_execution||detail?.task?.aux_execution;

  return <section className="r3" aria-label="自主实证研究工作台">
    <div className="r3-top">
      <div>
        <h1>{stage==="goal"?(parentPlanId?"修订研究计划":"自主研究"):stage==="plan"?"核对研究计划":detail?.plan?.goal?.raw_goal||"研究任务"}</h1>
        <div className="r3-steps" aria-label="研究阶段">
          {[["goal","目标"],["plan","计划"],["running","执行"],["outcome","成果"]].map(([k,lbl],i)=><React.Fragment key={k}>
            {i>0&&<span className="r3-step-sep">/</span>}
            <span className={`r3-step ${stage===k?"active":((["goal","plan","running","outcome"].indexOf(stage)>i)?"done":"")}`}>{lbl}</span>
          </React.Fragment>)}
        </div>
      </div>
      <div className="r3-env">
        {taskId&&<button type="button" onClick={()=>resetToGoal("",null)}>新研究</button>}
        <span className={`r3-pill ${qwenReady?"ok":"warn"}`}>{qwenReady?"Qwen 本地已锁":"Qwen 未就绪"}</span>
        {pm&&<span className={`r3-pill ${pauseLabel?"warn":pm.cls}`} aria-live="polite">{pauseLabel||pm.label}</span>}
      </div>
    </div>

    {err&&<div role="alert" className="r3-alert bad"><span>{err}</span><button type="button" onClick={()=>setErr("")}>关闭</button></div>}
    {offline&&<div role="alert" className="r3-alert warn"><span>连接中断，正在尝试补齐事件。</span><button type="button" onClick={()=>setRetryTick(v=>v+1)}>重新连接</button></div>}

    {/* STATE 1: GOAL */}
    {stage==="goal"&&<>
      {parentPlanId&&<div className="r3-alert info">
        <span>正在基于计划 <code>{parentPlanId.slice(0,8)}</code> 创建新修订（不继承旧授权）。</span>
        <button type="button" onClick={()=>setParentPlanId(null)}>取消关联</button>
      </div>}
      <div className="r3-compose">
        <textarea ref={goalRef} aria-label="研究目标" maxLength={500}
          placeholder="例如，用双向固定效应分析数字化转型与 TFP_LP 的关系，逐企业留一核验。"
          value={goal} onChange={e=>setGoal(e.target.value)}/>
        <div className="r3-bar">
          <select aria-label="辅助运行入口" value={auxMode} onChange={e=>setAuxMode(e.target.value)}>
            <option value="builtin">辅助入口：内置规则</option>
            <option value="qwen_local">辅助入口：本地 Qwen</option>
            <option value="managed">辅助入口：托管进程</option>
            <option value="external_mcp">辅助入口：外部 MCP</option>
          </select>
          <span className="r3-push"/>
          <button type="button" className="primary" disabled={busy||!goal.trim()} onClick={()=>runPreview()}>生成计划</button>
        </div>
      </div>
      <div className="r3-chips">
        <span style={{fontSize:".74rem",color:"var(--muted)"}}>快速示例：</span>
        {SAMPLE_GOALS.map(s=><button key={s.label} type="button" onClick={()=>{setGoal(s.text);goalRef.current?.focus()}}>{s.label}</button>)}
      </div>

      <div className="r3-card">
        <h2 style={{margin:"0 0 8px",fontSize:".96rem"}}>最近研究</h2>
        {!home?.tasks?.length
          ?<p className="r3-empty">输入研究目标，批准计划后自动执行。</p>
          :<div className="r3-list">
            {home.tasks.map(t=>{
              const tm=PHASE_META[t.phase]||{label:t.phase,cls:""};
              const pl=t.paused?(t.pause_requested?"暂停请求中":"已暂停"):tm.label;
              return <button key={t.id} type="button" className="r3-row" onClick={()=>{setTaskId(t.id);setSelectedNode("verify_join")}}>
                <span className="r3-row-title">
                  <b>{t.goal}</b>
                  <small>{t.dataset_name||"—"}{t.snapshot_version?` V${t.snapshot_version}`:""} · R{t.revision||1} · {t.method_kind==="sen"?"Sen 斜率":"TWFE"}</small>
                </span>
                <span className="r3-pill r3-row-hide-sm">{AUX_LABELS[t.aux_mode]||t.aux_mode}</span>
                <span className={`r3-pill ${t.paused?"warn":tm.cls}`}>{pl}</span>
                <span className="r3-row-hide-sm" style={{fontSize:".74rem",color:"var(--muted)"}}>{fmtTime(t.created_at)}</span>
              </button>;
            })}
          </div>}
      </div>
    </>}

    {/* STATE 2: PLAN */}
    {stage==="plan"&&preview&&(preview.status==="preview"?(()=>{
      const p=preview.plan;
      const c=p.summary_card||{};
      const est=c.sample_estimate||{};
      const flt=fmtFilters(c.key_filters);
      const yUnit=fmtRoleUnit(c.mapping_detail,c.outcome_source);
      const xUnit=fmtRoleUnit(c.mapping_detail,c.exposure_source);
      return <div className="r3-card">
        <div className="r3-plan-head">
          <div>
            <h2>{c.method_name} · {c.dataset_name} V{c.snapshot_version} <span className="r3-pill" style={{marginLeft:6}}>R{p.revision||1}</span></h2>
            <div className="r3-plan-sub">{p.selection_reason}</div>
          </div>
          <div className="r3-bar">
            <button type="button" onClick={()=>setPreview(null)}>修改目标</button>
            <button type="button" className="primary" disabled={busy} onClick={runApprove}>批准并运行</button>
          </div>
        </div>
        <div className="r3-spec-grid">
          <div className="r3-spec-item"><small>因变量 Y / 解释变量 X</small><span>{c.outcome_source}{yUnit} ← {c.exposure_source}{xUnit}{c.custom_aliases?.length?` · 别名 ${c.custom_aliases.join("、")}`:""}</span></div>
          <div className="r3-spec-item"><small>授权切片与额外筛选</small><span>{flt||`授权 ${est.raw_rows??"—"} 行`}{c.sample_filter?` · 筛选 ${c.sample_filter}`:" · 无附加行筛选"}</span></div>
          <div className="r3-spec-item"><small>固定效应与聚类</small><span>{c.fixed_effects_label} · {c.cluster_label}</span></div>
          <div className="r3-spec-item"><small>预计样本与敏感性</small><span>{p.method_kind==="twfe"
            ?`N=${est.final_n??"—"} / G=${est.final_g??"—"} · 留一 ${c.sensitivity_enabled?`${c.sensitivity_entities} 家`:"未启用"}${c.loo_precheck&&!c.loo_precheck.disclosure_allowed?`（受限 ${c.loo_precheck.restricted_count}）`:""}`
            :`有效 ${est.valid_obs??"—"} 行（原始 ${est.raw_rows??"—"}）· 配对 ${est.pairs??"—"}（剔除同值 X ${est.tied_x_pairs_excluded??0}）`}</span></div>
          <div className="r3-spec-item"><small>辅助核对与预算</small><span>{AUX_LABELS[p.aux_mode]||p.aux_mode} · {c.budget_label}</span></div>
          <div className="r3-spec-item"><small>授权截止与单位提示</small><span>截止 {fmtDateShort(c.expires_at)} · {c.missing_units?.length?`缺单位：${c.missing_units.join("、")}`:"核心列已标单位"}</span></div>
        </div>
        {p.goal?.notes?.length>0&&<div className="r3-alert warn" style={{margin:"10px 0 6px"}}><span>{p.goal.notes.join(" ")}</span></div>}
        <p className="r3-boundary">识别边界：{c.identification_boundary} 零远端费用不代表本机超时、尝试次数或企业上限无限。</p>
        <div className="r3-details" style={{marginTop:12}}>
          <details>
            <summary>冻结计划详情（字段映射、并行 DAG 与 R2 摘要）</summary>
            <pre>{JSON.stringify({revision:p.revision,parent_plan_id:p.parent_plan_id,r2_expected:p.r2_expected,limits:p.limits,aux_menu:p.aux_menu,diagnostics_plan:p.diagnostics_plan,mapping_detail:c.mapping_detail,dag:p.dag},null,2)}</pre>
          </details>
        </div>
      </div>;
    })():preview.status==="clarify"?<div className="r3-card">
      <div className="r3-plan-head">
        <h2>需要进一步明确</h2>
        <button type="button" onClick={()=>setPreview(null)}>修订目标</button>
      </div>
      <div className="r3-alert warn"><span>{preview.question}</span></div>
      {preview.options?.length>0&&<div className="r3-options">
        {preview.options.map(opt=><button key={opt.grant_id} type="button" className="r3-opt-btn" disabled={busy}
          onClick={()=>runPreview({grant_id:opt.grant_id})}>
          <b>{opt.dataset_name} V{opt.version}</b>
          <span>{fmtFilters(opt.key_filters)||`${opt.rows} 行`} · 列 {opt.allowed_columns.slice(0,5).join("、")}{opt.allowed_columns.length>5?"…":""}</span>
          <span className="r3-push">选择此版本 →</span>
        </button>)}
      </div>}
    </div>:<div className="r3-card">
      <div className="r3-plan-head">
        <h2>{preview.status==="legacy"?"属于 V2 模板任务":"当前目标暂无法执行"}</h2>
        <div className="r3-bar">
          {preview.status==="legacy"&&onSwitchTab&&<button type="button" className="primary" onClick={()=>onSwitchTab("v2")}>前往研究路径 (V2)</button>}
          <button type="button" onClick={()=>setPreview(null)}>修订目标</button>
        </div>
      </div>
      <div className="r3-alert bad"><span>{preview.reason}</span></div>
      {preview.suggestions?.length>0&&<ul className="r3-suggest">
        {preview.suggestions.map((sg,i)=><li key={i}>{sg}</li>)}
      </ul>}
    </div>)}

    {/* STATE 3: RUNNING */}
    {stage==="running"&&!detail&&<div className="r3-card"><p className="r3-empty" role="status">正在加载任务状态…</p></div>}
    {stage==="running"&&detail&&<>
      {detail.r3_code_drift&&<div role="alert" className="r3-alert bad">
        <span>检测到冻结程序或依赖锁变化，系统将在安全点停止推进。</span>
        <button type="button" onClick={()=>resetToGoal(detail.plan?.goal?.raw_goal||"",detail.plan?.id)}>基于此计划修订</button>
      </div>}
      <div className="r3-bar">
        <span className="r3-pill">{card.dataset_name} V{card.snapshot_version} · R{detail.plan.revision||1}</span>
        <span className="r3-pill">{AUX_LABELS[detail.plan.aux_mode]||detail.plan.aux_mode}</span>
        <span className="r3-pill">模型调用 {detail.task.budget?.model_calls_used??0}/{detail.task.budget?.model_calls_limit??0}</span>
        <span className="r3-push"/>
        {detail.task.paused
          ?<button type="button" className="primary" disabled={busy} onClick={()=>runControl("resume")}>继续</button>
          :<button type="button" disabled={busy} onClick={()=>runControl("pause")}>暂停</button>}
        <button type="button" disabled={busy} onClick={()=>runControl("cancel")}>取消</button>
        <button type="button" disabled={busy} onClick={()=>runControl("revoke")}>撤销授权</button>
      </div>
      <R3Dag dag={detail.plan.dag} nodesState={detail.task.nodes} selected={selectedNode} onSelect={setSelectedNode}/>
      {(detail.plan.aux_mode==="external_mcp"||detail.delegates?.length>0)&&<div className="r3-card" style={{padding:14}}>
        <div className="r3-bar">
          <strong style={{fontSize:".84rem"}}>外部委托（R3 专属作用域）</strong>
          <input aria-label="委托标签" value={dlgLabel} onChange={e=>setDlgLabel(e.target.value)} style={{width:140,minHeight:"1.95rem"}}/>
          <button type="button" disabled={busy} onClick={issueDelegate}>签发委托</button>
        </div>
        {dlgToken&&<div className="r3-alert info" style={{marginTop:10,flexDirection:"column",alignItems:"flex-start"}}>
          <strong>一次性令牌（仅显示一次，请立即交给本机 MCP/SDK 客户端）</strong>
          <code style={{fontSize:".75rem"}}>{dlgToken.delegate_token}</code>
        </div>}
        {detail.delegates?.length>0&&<div style={{marginTop:8,display:"flex",flexDirection:"column",gap:6}}>
          {detail.delegates.map(d=><div key={d.id} className="r3-bar" style={{fontSize:".76rem"}}>
            <span>{d.label} · <code>{d.id.slice(0,8)}</code> · 动作 {d.allowed_actions.join("/")}</span>
            <span className="r3-push"/>
            {d.revoked_at?<span className="r3-pill warn">已撤销</span>:<button type="button" onClick={()=>revokeDelegate(d.id)}>撤销</button>}
          </div>)}
        </div>}
      </div>}
    </>}

    {/* STATE 4: OUTCOME */}
    {stage==="outcome"&&detail&&<>
      {(!reportable||detail.task.phase==="needs_reconcile")&&<div role="alert" className={`r3-alert ${reportable?"warn":"bad"}`}>
        <span>{summary.headline_reason||detail.task.terminal_reason||"任务未通过核验，结果已隔离（不包含可报告估计）"}</span>
        <div className="r3-bar">
          {detail.task.phase==="needs_reconcile"&&<button type="button" onClick={()=>runControl("reconcile")}>触发对账</button>}
          {detail.task.phase==="needs_reconcile"&&<button type="button" onClick={()=>runControl("cancel")}>取消</button>}
          {detail.report&&<button type="button" onClick={()=>r3Bundle(detail.id)}>下载诊断包</button>}
          <button type="button" className="primary" onClick={()=>resetToGoal(detail.plan?.goal?.raw_goal||"",detail.plan?.id)}>基于此计划修订</button>
        </div>
      </div>}

      {reportable&&isTwfe&&<>
        <div className="r3-kpis">
          <div className="r3-kpi"><small>核心系数 β（Stata 主估计）</small><strong>{fmtEx(summary.core?.b)}</strong><span>{card.exposure_source} → {card.outcome_source}</span></div>
          <div className="r3-kpi"><small>95% 置信区间</small><strong>[{fmt(summary.core?.lower,4)}, {fmt(summary.core?.upper,4)}]</strong><span>企业聚类 CR1 · df = G−1</span></div>
          <div className="r3-kpi"><small>聚类 SE / 双侧 p</small><strong>{fmt(summary.core?.se,4)} · p={fmt(summary.core?.p,4)}</strong><span>{summary.direction} · {summary.significance}</span></div>
          <div className="r3-kpi"><small>有效样本 / 双引擎差</small><strong>N={summary.sample?.N} / G={summary.sample?.G}</strong><span>最大绝对差 {summary.max_abs_diff!=null?summary.max_abs_diff.toExponential(2):"—"}</span></div>
        </div>
        {summary.warnings?.filter(w=>w!==summary.headline_reason).length>0&&<div className="r3-alert warn"><span>{summary.warnings.filter(w=>w!==summary.headline_reason).join("；")}</span></div>}
        <div className="r3-charts-2">
          <R3CoefChart items={summary.items} mapping={card.mapping_detail?Object.fromEntries(card.mapping_detail.map(d=>[d.role,d.source_col])):{}}/>
          <R3SampleBars sample={summary.sample}/>
        </div>
        {summary.loo&&<R3LooChart loo={summary.loo}/>}
        <p className="r3-boundary">条件关联解读：{card.identification_boundary} 保留全部正、负与不显著结果，未经人工正式接纳。</p>
      </>}

      {reportable&&isSen&&<>
        <div className="r3-kpis">
          <div className="r3-kpi"><small>Sen 斜率（中位数配对斜率）</small><strong>{fmtEx(summary.sen_slope)}</strong><span>{card.exposure_source} → {card.outcome_source}</span></div>
          <div className="r3-kpi"><small>有效观测行数</small><strong>{summary.sample?.valid_obs??"—"}</strong><span>{card.sample_filter||"无附加筛选"}</span></div>
          <div className="r3-kpi"><small>配对总数</small><strong>{summary.sample?.pairs??"—"}</strong><span>描述性指标 · 不构建置信区间</span></div>
        </div>
        {summary.warnings?.filter(w=>w!==summary.headline_reason).length>0&&<div className="r3-alert warn"><span>{summary.warnings.filter(w=>w!==summary.headline_reason).join("；")}</span></div>}
        <p className="r3-boundary">{card.identification_boundary}</p>
      </>}

      {(auxDec||auxExec||summary.aux_verification_error)&&<div className="r3-aux-strip" aria-label="辅助核对选择与执行闭环">
        <div>
          <strong>已选择（{auxDec?`${ROLE_LABELS[auxDec.decision_kind]||auxDec.decision_kind} · ${auxDec.source}`:"—"}）</strong>
          <span>{auxDec?(TOOL_LABELS[auxDec.selected_tool]||auxDec.selected_tool):"—"}{auxDec?.receipt_hash?` · #${auxDec.receipt_hash.slice(0,10)}`:""}</span>
        </div>
        <div>
          <strong>实际执行（{summary.aux_verification_error?"回执核验失败":auxExec?`v${auxExec.tool_version} · ${auxExec.elapsed_ms}ms · ${auxExec.verdict}`:"未执行"}）</strong>
          <span>{summary.aux_verification_error||auxExec?.safe_summary||"仅记录选择，尚未形成执行回执"}</span>
        </div>
      </div>}

      <div className="r3-bar">
        <div className="r3-roles">
          <span className="r3-pill">{card.dataset_name} V{card.snapshot_version} · R{detail.plan.revision||1}</span>
          {summary.main_status&&<span className={`r3-pill ${summary.main_status==="verified"?"ok":"bad"}`}>主结果：{summary.main_status==="verified"?"已核验":summary.main_status==="quarantined"?"已隔离":summary.main_status}</span>}
          {summary.aux_status&&summary.aux_status!=="skipped"&&<span className={`r3-pill ${summary.aux_status==="succeeded"?"ok":"warn"}`}>辅助：{summary.aux_status==="succeeded"?"已核对":summary.aux_status==="failed"?"失败":summary.aux_status==="unknown"?"未知待对账":summary.aux_status}</span>}
          {reportable&&isTwfe&&<span className="r3-pill">Lean 未运行</span>}
        </div>
        <span className="r3-push"/>
        {detail.report&&<button type="button" className="primary" onClick={()=>r3Bundle(detail.id)}>下载报告包 (ZIP)</button>}
        {reportable&&detail.task.phase!=="needs_reconcile"&&<button type="button" onClick={()=>resetToGoal(detail.plan?.goal?.raw_goal||"",detail.plan?.id)}>基于此计划修订</button>}
        <button type="button" onClick={()=>resetToGoal("",null)}>新研究</button>
      </div>

      <R3Dag dag={detail.plan.dag} nodesState={detail.task.nodes} selected={selectedNode} onSelect={setSelectedNode}/>

      <div className="r3-details">
        {detail.report?.report_md&&<details>
          <summary>研究报告（report.md）</summary>
          <pre>{detail.report.report_md}</pre>
        </details>}
        {detail.report?.evidence_index&&<details>
          <summary>证据索引（evidence-index.json · {detail.report.evidence_index.entries?.length||0} 项）</summary>
          <pre>{JSON.stringify(detail.report.evidence_index,null,2)}</pre>
        </details>}
        <details>
          <summary>执行尝试账本（{detail.attempts?.length||0} 次）</summary>
          <pre>{(detail.attempts||[]).map(a=>`${fmtTime(a.start)} → ${fmtTime(a.end)} [${a.node}/${a.tool}] ${a.state}${a.elapsed_ms!=null?` ${a.elapsed_ms}ms`:""}${a.receipt_hash?` #${a.receipt_hash.slice(0,10)}`:""}${a.error?` · ${a.error}`:""}`).join("\n")||"暂无记录"}</pre>
        </details>
        <details>
          <summary>事件日志（{detail.events?.length||0} 条）</summary>
          <pre>{(detail.events||[]).map(e=>`#${e.seq} ${fmtTime(e.at)} [${e.node}] ${e.verb} · ${e.note}`).join("\n")||"暂无事件"}</pre>
        </details>
      </div>
    </>}
  </section>;
}
