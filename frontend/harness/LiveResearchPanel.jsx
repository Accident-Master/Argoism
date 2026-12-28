import React,{useEffect,useMemo,useRef,useState} from "react";
import "./live.css";
import {LiveMap,useLiveMap,Junction} from "./LiveMap.jsx";

/* ------------------------------------------------------------------ *
 * Argoism Live · research workspace (UI redesign, Operate mode)
 * Design brief: DESIGN.md tokens (paper #FCFCFD, ink #191B20, cobalt #48647c).
 * All process states come from the server snapshot; nothing here fakes progress.
 * ------------------------------------------------------------------ */

const RESULT_KEY="__result__";
const RECONCILE_KEY="__reconcile__";
const REQUEST_GROUP_KEY="__request__";
const RECEIPT_UNKNOWN_KEY="__receipt_unknown__";

const PHASE_ZH={
  awaiting_delegate:"等待执行",active:"执行中",complete:"已完成",
  complete_with_warnings:"含提醒完成",failed:"未完成",quarantined:"已隔离",
  cancelled:"已取消",revoked:"已撤销",expired:"已过期",
  needs_reconcile:"回执待核对",stopped_drift:"已停止",
};
const STATE_ZH={
  unknown:"待确认",waiting:"待开始",ready:"已就绪",waiting_approval:"等待批准",
  pending:"待确认",running:"进行中",paused:"已暂停",done:"已完成",failed:"未完成",
  skipped:"已跳过",revoked:"已撤销",expired:"已过期",cancelled:"已取消",quarantined:"已隔离",
  observing:"监看中",history:"历史记录",completed:"已完成",triggering:"执行交接中",
  triggered:"后台跟随中",awaiting_owner_confirm:"等待你确认",ambiguous:"等待你选择",
  awaiting_window:"等待窗口确认",reused_receipt:"已复用回执",terminal_history:"历史记录",
  invalidated:"已失效",superseded:"已作废",no_task:"未找到任务",rejected:"未接受",
};
const ACTOR_ZH={
  local_client:"本机客户端",antigravity:"本机客户端（旧记录）",mcp_delegate:"本机受托客户端",
  mcp_status_watch:"后台状态跟踪",receipt_reconciler:"服务器对账",owner:"研究者",
  argoism_scheduler:"Argoism 调度",stata_main:"Stata 主估计",python_check:"Python 核验",
  stata_ref:"独立参考",rule:"规则核验",
};
const ACTOR_DISPLAY={
  "R5 MCP（内存令牌）":"本机受托客户端","R5 → R3 协调器":"Argoism 调度",
  "AppContainer 沙箱":"本机隔离沙箱","R2 受控执行":"本机计算",
  "规则核验器":"自动核验","本地账本封存":"证据归档","本机受托客户端":"本机受托客户端",
};
const NODE_DESC={
  antigravity_request:"本机客户端递交了一次研究请求。",
  mcp_delegate:"本机受托客户端核对受托范围与冻结规格，并请求 Argoism 执行一次。",
  argoism_scheduler:"复核数据准入与冻结规格，然后放行 Stata 与 Python 两条计算分支。",
  stata_main:"使用企业与年份双向固定效应做主估计，并按企业聚类计算标准误。",
  python_check:"用独立实现复算同一模型，核对系数与标准误。",
  stata_ref:"在隔离环境中，从授权的原始投影独立重估一次。",
  three_way_verify:"逐项比对主估计、Python 核验与独立参考的数值和样本。",
  archive:"把核验结果、研究备忘录与回执封存为可追溯的证据。",
};
const NODE_SHORT={
  request:"接收研究请求",argoism_scheduler:"Argoism 调度",stata_main:"Stata 主估计",
  python_check:"Python 核验",stata_ref:"独立 Stata 参考",three_way_verify:"三路比对",archive:"证据归档",
};
const ORIGIN_ZH={
  synthetic:"虚构练习 · 非真实研究",
  synthetic_policy_test:"策略测试替身 · 非真实研究",
  real_public_a0:"真实公开 A0",
};
const EVENT_STATUS_ZH={
  pending:"待确认",running:"处理中",done:"已完成",failed:"未完成",revoked:"已撤销",
  expired:"已过期",superseded:"已作废",invalidated:"已失效",cancelled:"已取消",aborted:"已中止",
  accepted:"已接受",reused:"已复用",observing:"仅查看",history:"历史",
};
const VERB_ZH={
  approved:"试验已批准",delegate_triggered:"受托执行已受理",r3_released:"已放行双引擎估计",
  r3_done:"双引擎估计完成",ref_done:"独立参考完成",verified:"三路核验一致",
  quarantined:"三路核验未通过",pause:"已请求暂停",resume:"已请求恢复",
  revoked:"执行已撤销",expired:"许可已过期",failed:"执行失败",needs_reconcile:"等待回执核对",
  reconcile_collected:"已收集既有回执",reconcile_unresolved:"仍有未决回执",stopped_drift:"冻结内容变化",
  r3_failed:"双引擎阶段失败",ref_failed:"独立参考失败",pair_live_client:"已配对本机客户端",
  revoke_live_pairing:"配对已撤销",confirm_execution_request:"已确认执行请求",
};
const DISCLOSURE_ZH={
  authorized:"已授权展示",owner_display_disabled:"未授权展示数值",run_revoked:"试验已撤销",
  admission_revoked:"数据许可已撤销",admission_expired:"数据许可已过期",
  restore_regrant_required:"恢复后需要重新授权",test_admission_forbidden:"测试策略不可展示",
  admission_blocked:"展示许可待确认",permission_unconfirmed:"读取权限待确认",
};
const TOOL_ZH={
  "tools/list":"核对受托工具清单",r5_discover:"核对受托范围",r5_get_plan:"读取冻结规格",
  r5_request_execute:"请求单次执行",mcp_error:"受托链异常",abort:"停止触发",
};
const PAIRING_ZH={active:"有效",expired:"已过期",revoked:"已撤销",re_pair_required:"需要重新配对",missing:"未配对"};

const GLYPH={
  check:"M5 12.5l4.4 4.4L19 6.6",
  pause:"M8.5 5.5v13M15.5 5.5v13",
  play:"M8 5.5l10.5 6.5L8 18.5z",
  more:"M6.2 12h.01M12 12h.01M17.8 12h.01",
  close:"M6 6l12 12M18 6L6 18",
  refresh:"M20 11a8 8 0 0 0-14-4.5L4 9M4 4v5h5M4 13a8 8 0 0 0 14 4.5l2-2.5M20 20v-5h-5",
  lock:"M6 10.5h12V20H6zM8.5 10.5V8a3.5 3.5 0 0 1 7 0v2.5",
  alert:"M12 3.8l9.2 16.4H2.8zM12 10v4.5M12 17.4h.01",
  zoom:"M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5",
  shrink:"M9 3.5v5H4M15 3.5v5h5M9 20.5v-5H4M15 20.5v-5h5",
  receipt:"M6 3.5h12v17l-3-2-3 2-3-2-3 2zM9 8h6M9 12h6M9 16h4",
  shield:"M12 3l8 3v6c0 4.4-3 7.8-8 9-5-1.2-8-4.6-8-9V6z",
  chevron:"M6 9l6 6 6-6",
  right:"M9 6l6 6-6 6",
  undo:"M9 7L4 12l5 5M4 12h10a5.5 5.5 0 0 1 0 11h-2",
  dot:"M12 12h.01",
};
function Glyph({name,size=18,strokeWidth=1.7}){
  return <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth={strokeWidth} strokeLinecap="round" strokeLinejoin="round"><path d={GLYPH[name]||GLYPH.dot}/></svg>;
}

const parseTime=iso=>{const v=iso?Date.parse(iso):NaN;return Number.isFinite(v)?v:null;};
const fmtClock=iso=>{
  if(!iso)return "—";
  const d=new Date(iso);
  if(!Number.isFinite(d.getTime()))return "—";
  try{return d.toLocaleTimeString("zh-CN",{hour12:false});}catch{return "—";}
};
const fmtDur=(startIso,endIso,nowMs)=>{
  const a=parseTime(startIso);
  const b=endIso?parseTime(endIso):nowMs;
  if(a===null||b===null||b<a)return "—";
  const sec=Math.floor((b-a)/1000);
  const m=String(Math.floor(sec/60)).padStart(2,"0");
  const s=String(sec%60).padStart(2,"0");
  return `${m}:${s}`;
};
const isNum=v=>v!==null&&v!==undefined&&v!==""&&Number.isFinite(Number(v));
const fmtFixed=(v,d=5)=>{
  if(!isNum(v))return "—";
  const n=Number(v);
  if(Math.abs(n)>=1e5||(Math.abs(n)>0&&Math.abs(n)<1e-4))return n.toExponential(3);
  return n.toFixed(d);
};
const fmtNum=(v,d=5)=>{
  if(!isNum(v))return "—";
  const n=Number(v);
  if(Math.abs(n)>=1000||(Math.abs(n)>0&&Math.abs(n)<1e-4))return n.toExponential(3);
  return Number(n.toFixed(d)).toString();
};
const fmtExpiry=iso=>{
  const t=parseTime(iso); if(t===null)return "—";
  const d=new Date(t), n=new Date();
  const clock=d.toLocaleTimeString("zh-CN",{hour12:false,hour:"2-digit",minute:"2-digit"});
  return d.toDateString()===n.toDateString()?`今天 ${clock}`:`${d.getMonth()+1} 月 ${d.getDate()} 日 ${clock}`;
};
const stateLabel=s=>STATE_ZH[s]||PHASE_ZH[s]||"待更新";
const statusLabel=s=>EVENT_STATUS_ZH[s]||STATE_ZH[s]||VERB_ZH[s]||"状态更新";
const shortId=v=>v?String(v).slice(0,8):"";
const humanError=e=>{
  const s=String(e?.message||e||"操作未完成");
  return s.replace(/^[A-Z_]+ \d+ ·\s*/,"").slice(0,240);
};
const toneOfState=s=>{
  if(s==="done")return "done";
  if(s==="running"||s==="ready")return "active";
  if(s==="paused"||s==="waiting_approval")return "warn";
  if(["failed","revoked","expired","cancelled","quarantined"].includes(s))return "bad";
  return "idle";
};
const elapsedText=(node,nowMs)=>{
  if(node.elapsed!=null&&isNum(node.elapsed))return `${Number(node.elapsed).toFixed(1)} 秒`;
  const a=parseTime(node.start), b=parseTime(node.end);
  if(a!==null&&b!==null&&b>=a){
    const s=(b-a)/1000;
    return s<1?`${Math.round(s*1000)} 毫秒`:`${s.toFixed(1)} 秒`;
  }
  if(a!==null&&node.state==="running"){
    return `已运行 ${Math.max(0,(nowMs-a)/1000).toFixed(0)} 秒`;
  }
  return "—";
};

/* ---------- axis helpers for the coefficient / CI plot ---------- */
function niceStep(raw){
  if(!(raw>0))return 1;
  const p=Math.pow(10,Math.floor(Math.log10(raw)));
  const n=raw/p;
  const k=n<=1?1:n<=2?2:n<=2.5?2.5:n<=5?5:10;
  return k*p;
}
function decimalsForStep(step){
  if(!(step>0)||!Number.isFinite(step))return 0;
  const e=Math.floor(Math.log10(step));
  const mant=step/Math.pow(10,e);
  let d=Math.max(0,-e);
  if(Math.abs(mant-2.5)<1e-9)d+=1;
  return Math.min(12,d);
}
function tickPlan(lo,hi,target=5){
  const step=niceStep((hi-lo)/target);
  const out=[];
  const start=Math.ceil(lo/step-1e-9)*step;
  for(let v=start;v<=hi+step*1e-9;v+=step){
    const r=Number(v.toFixed(10));
    out.push(Math.abs(r)<1e-12?0:r);
    if(out.length>12)break;
  }
  return {values:out,step,digits:decimalsForStep(step)};
}
function fmtTick(v,step){
  if(v===0)return "0";
  const a=Math.abs(v);
  const digits=decimalsForStep(step||1);
  if(a>=1e5||a<1e-3){
    const sig=Math.max(1,Math.min(6,digits+Math.floor(Math.log10(a))+1));
    return v.toExponential(sig-1).replace(/\.?0+e/,"e");
  }
  let s=v.toFixed(Math.min(12,digits));
  if(s.includes("."))s=s.replace(/0+$/,"").replace(/\.$/,"");
  return s==="-0"?"0":s;
}
function ciDomain(lower,upper,zoom){
  const span=Math.max(0,upper-lower);
  if(zoom){
    // Padding follows the interval's own width, never the coefficient's magnitude.
    // A non-degenerate interval therefore always spans ~48% of the track.
    const pad=span>0?Math.max(span*0.55,Math.abs(lower)*1e-9,1e-12):Math.max(Math.abs(lower)*0.002,1e-12);
    return {lo:lower-pad,hi:upper+pad};
  }
  const m=Math.max(Math.abs(lower),Math.abs(upper),span);
  const pad=Math.max(m*0.2,span*0.12,1e-12);
  return {lo:-m-pad,hi:m+pad};
}
function fmtCiValue(v,vals){
  if(!isNum(v))return "—";
  const n=Number(v);
  const diffs=[];
  for(const o of vals){
    if(!isNum(o))continue;
    const d=Math.abs(n-Number(o));
    if(d>0)diffs.push(d);
  }
  const minDiff=diffs.length?Math.min(...diffs):0;
  let digits=minDiff>0?Math.min(12,Math.max(5,Math.ceil(-Math.log10(minDiff))+1)):Math.min(12,Math.max(5,String(n).split(".")[1]?.length||5));
  if(Math.abs(n)>=1e7||(Math.abs(n)>0&&Math.abs(n)<1e-4)){
    const sig=Math.max(1,Math.min(8,digits+Math.floor(Math.log10(Math.abs(n)))+1));
    return n.toExponential(sig-1);
  }
  return n.toFixed(digits);
}

/* ---------- default focus ---------- */
function defaultFocusNode(tree,phase){
  if(!tree?.length)return "";
  if(phase==="needs_reconcile")return RECONCILE_KEY;
  const bad=tree.find(n=>n.state==="failed"||n.state==="revoked");
  if(bad)return bad.key;
  if(phase==="awaiting_delegate")return REQUEST_GROUP_KEY;
  if(phase==="active"){
    const st=tree.find(n=>n.key==="stata_main");
    const py=tree.find(n=>n.key==="python_check");
    const branches=[st,py].filter(n=>n?.has_real_record);
    const running=branches.find(n=>n.state==="running");
    if(running)return running.key;
    const paused=branches.find(n=>n.state==="paused");
    if(paused)return paused.key;
    for(const k of ["stata_ref","three_way_verify","archive","argoism_scheduler"]){
      const n=tree.find(x=>x.key===k);
      if(n&&(n.state==="running"||n.state==="paused"))return k;
    }
  }
  const paused=tree.find(n=>n.state==="paused");
  if(paused)return paused.key;
  if(phase==="complete"||phase==="complete_with_warnings")return RESULT_KEY;
  const wait=tree.find(n=>n.state==="waiting_approval"||n.state==="ready");
  if(wait)return wait.key;
  // A held pilot without running children has no evidence of reaching archive.
  if(phase==="active"&&tree.some(n=>n.key==="argoism_scheduler"))return "argoism_scheduler";
  return tree[tree.length-1]?.key||"";
}

/* ---------- small presentational pieces ---------- */
function StateTag({state,tone,children}){
  const t=tone||toneOfState(state);
  return <span className={`lv-tag ${t}`}>{children||stateLabel(state)}</span>;
}

function FlowStep({node,selected,focused,onSelect,dataKey,title,stateTone,stateText,variant=""}){
  if(!node)return null;
  const tone=stateTone||toneOfState(node.state);
  const cls=["lv-step",`is-${tone}`,variant,selected?"is-selected":"",focused?"is-current":""].filter(Boolean).join(" ");
  return <button type="button" className={cls} data-node-key={dataKey} data-node-state={node.state}
    aria-pressed={!!selected} onClick={()=>onSelect(dataKey)}>
    <span className={`lv-mark ${tone}`} aria-hidden="true">
      {tone==="done"?<Glyph name="check" size={13} strokeWidth={2.2}/>:
        tone==="bad"?<Glyph name="alert" size={12} strokeWidth={1.9}/>:
        tone==="active"||tone==="warn"?<i className="lv-mark-core"/>:null}
    </span>
    <span className="lv-step-title">{title||node.label}</span>
    <span key={stateText||node.state} className="lv-step-state">{stateText||stateLabel(node.state)}</span>
  </button>;
}

/* ---------- research authorization gate ---------- */
function RequestGate({requestDetail,onAuthorize,onCancel,onProject,busy,err}){
  const cands=requestDetail.candidates||[];
  const [selectedId,setSelectedId]=useState(()=>cands.length===1?cands[0].id:"");
  const [alias,setAlias]=useState(()=>requestDetail.requested_alias||requestDetail.alias||"demo-pilot");
  const [ack,setAck]=useState("");
  const ambiguous=requestDetail.state==="ambiguous"||cands.length>1;
  useEffect(()=>{if(cands.length===1&&!selectedId)setSelectedId(cands[0].id);},[cands.length]);
  const sel=cands.find(c=>c.id===selectedId)||null;
  const aliasNorm=alias.trim().toLowerCase();
  const aliasOk=/^[a-z0-9][a-z0-9_-]{0,31}$/.test(aliasNorm);
  // The acknowledgement is bound to this request, the selected candidate, the normalized
  // alias and the visible authorization scope. Unrelated polls produce the same key and keep it.
  const ackScope=[requestDetail.request_id,requestDetail.action||"",requestDetail.instance_id||"",requestDetail.expires_at||"",
    sel?sel.id:"",sel?sel.title:"",sel?sel.child_id:"",sel?sel.evidence_origin:"",sel?sel.phase:"",aliasNorm].join("|");
  const confirmed=!!sel&&aliasOk&&!!ack&&ack===ackScope;
  useEffect(()=>{setAck("");},[ackScope]);
  const choose=id=>{setSelectedId(id);setAck("");};
  const changeAlias=v=>{setAlias(v);setAck("");};
  const toggleAck=e=>{
    if(e.target.checked&&sel&&aliasOk)setAck(ackScope);
    else setAck("");
  };
  const canGo=confirmed&&!busy;
  const origin=sel?ORIGIN_ZH[sel.evidence_origin]||"虚构练习 · 非真实研究":"虚构练习 · 非真实研究";
  return <div className="lv lv-gate-wrap">
    <section className="lv-gate" aria-label="本次执行请求确认">
      <h1 className="lv-gate-title">{ambiguous?"选择并授权本次研究":"授权本次研究"}</h1>
      <p className="lv-gate-lead">
        {ambiguous
          ?"这次请求对应多个候选试验。请先明确选择一项；系统不会默认运行最近的一条。"
          :"本机客户端请求执行一项已批准的研究。请核对以下内容并授权；现在还没有开始计算。"}
      </p>
      {ambiguous&&<div className="lv-choices" role="radiogroup" aria-label="选择本次研究任务">
        {cands.map(c=><button key={c.id} type="button" role="radio" aria-checked={sel?.id===c.id}
          className={`lv-choice ${sel?.id===c.id?"is-selected":""}`} onClick={()=>choose(c.id)}>
          <span className="lv-choice-dot" aria-hidden="true"/>
          <span className="lv-choice-copy">
            <strong>{c.title||c.child_id||"研究试验"}</strong>
            <small>{c.child_id||"SPEC-01/TFP_LP-PILOT"} · {ORIGIN_ZH[c.evidence_origin]||"虚构练习 · 非真实研究"} · 试验 {shortId(c.id)}</small>
          </span>
        </button>)}
        {!cands.length&&<div className="lv-muted">当前没有可确认的候选任务。</div>}
      </div>}
      {!ambiguous&&sel&&<div className="lv-gate-task">
        <h2>{sel.title}</h2>
        <p>{sel.child_id} · {origin}</p>
      </div>}
      {ambiguous&&!sel&&<span className="lv-sr-only" role="status">尚未选择有效任务，勾选与授权已停用。</span>}
      <dl className="lv-gate-kv">
        <div><dt>数据身份</dt><dd>{origin}</dd></div>
        <div><dt>授权对象</dt><dd>本机受托客户端</dd></div>
        <div><dt>授权范围</dt><dd>仅本次已批准试验 · 至多触发 1 次</dd></div>
        <div><dt>结果可见范围</dt><dd>仅本人本机可见 · 不向受托客户端发送汇总</dd></div>
        <div><dt>等待确认至</dt><dd>{fmtExpiry(requestDetail.expires_at)}</dd></div>
        <div className="lv-gate-aliasrow">
          <dt><label htmlFor="lv-gate-alias">任务别名</label></dt>
          <dd>
            <input id="lv-gate-alias" aria-label="本次任务别名" aria-invalid={!aliasOk}
              value={alias} onChange={e=>changeAlias(e.target.value.toLowerCase())} placeholder="demo-pilot" autoComplete="off" spellCheck="false"/>
            {!aliasOk&&<span className="lv-field-error" role="alert">别名仅允许 1–32 位小写字母、数字、下划线或连字符。</span>}
          </dd>
        </div>
      </dl>
      <details className="lv-details lv-gate-tech">
        <summary>授权边界与技术说明</summary>
        <ul>
          <li>只触发所选这一条已批准试验，最多一次；请求超过等待时间会自动失效。</li>
          <li>执行通过受限的本机受托链完成，需要取得服务端的唯一回执；错误别名不会映射到其他任务。</li>
          <li>受托令牌只保存在服务内存，不开放受托汇总；撤销或替换配对会使尚未触发的请求失效。</li>
          <li>此授权不改变你查看研究结果的权限；结果是否展示由你单独的结果展示授权决定。</li>
        </ul>
      </details>
      <label className="lv-confirm-check">
        <input type="checkbox" checked={confirmed} disabled={!sel||!aliasOk||busy} onChange={toggleAck}/>
        <span>我已核对所选任务、别名与授权范围，确认授权本人本机执行这一次研究。</span>
      </label>
      {err&&<div role="alert" className="lv-err-box">{err}</div>}
      <div className="lv-gate-actions">
        <button type="button" className="lv-btn primary lv-btn-lg" disabled={!canGo} aria-busy={busy||undefined}
          onClick={()=>{if(busy||!confirmed||!sel||!aliasOk||ack!==ackScope)return;onAuthorize(sel.id,aliasNorm);}}>
          {busy?"正在授权…":"授权并继续"}
        </button>
        <button type="button" className="lv-btn lv-btn-lg" disabled={busy} onClick={()=>onCancel()}>取消</button>
        <button type="button" className="lv-link lv-gate-project" onClick={()=>onProject?.()}>先查看研究项目</button>
      </div>
      <p className="lv-gate-foot">授权后，服务端会等这条任务在可见的监看窗口中确认就绪，再自动继续原请求；不需要回到对话重新下令。</p>
    </section>
  </div>;
}

function GateNotice({title,children,actions}){
  return <div className="lv lv-gate-wrap">
    <section className="lv-gate lv-gate-notice">
      <h1 className="lv-gate-title">{title}</h1>
      <div className="lv-gate-lead">{children}</div>
      <div className="lv-gate-actions">{actions}</div>
    </section>
  </div>;
}

const COLLAB_STATE_ZH={
  queued:"已受理 · 排队中",
  claim_waiting:"等待客户端连接",
  claimed:"已领取",
  executing:"执行中",
  completed:"已完成",
  rejected:"未受理",
  failed:"未完成",
  pause_requested:"已请求暂停",
  handed_off:"已接手",
  awaiting_decision:"等待你决定",
  recorded:"已记录（仅本地）",
  superseded:"已作废",
};
const COLLAB_INTENTS=[
  {value:"verify_sample_keys",label:"先核对样本键，再继续",scope:"只读核验 · 不改变冻结口径"},
  {value:"check_spec_boundary",label:"核对冻结口径边界",scope:"只读核验 · 不改变冻结口径"},
  {value:"pause_and_handoff",label:"请求暂停并接手",scope:"到安全点暂停 · 接手期间禁止推进"},
  {value:"request_revision",label:"申请修订口径（保留原版）",scope:"将创建待批修订 · 不改旧冻结记录"},
  {value:"annotate_node",label:"仅添加节点批注",scope:"仅本机可见 · 不发往受托客户端"},
];
const HANDOFF_ZH={
  agent_active:"Agent 协同中",
  pause_requested:"已请求暂停（等待安全点）",
  handed_off:"已由人工接手（禁止 Agent 推进）",
};
const VERIFY_ZH={
  verified:{text:"样本键已核验",tone:"done"},
  metadata_only:{text:"仅有计划摘要（未核验）",tone:"warn"},
  unverifiable:{text:"无法核验",tone:"bad"},
};
const GATE_ZH={
  REVISION_PENDING:{text:"已锁定待修订",tone:"bad",short:"旧版已锁定，须另建修订并重新批准"},
  HANDOFF_ACTIVE:{text:"已由人工接手",tone:"warn",short:"人工接手中，等待你交回 Agent 继续"},
  PAUSE_REQUESTED:{text:"等待安全点暂停",tone:"warn",short:"正在等待当前步骤安全结束"},
  DECISION_PENDING:{text:"等待决策答复",tone:"warn",short:"请答复右侧待决策问题后继续"},
  PRECHECK_PENDING:{text:"核验排队中",tone:"warn",short:"正在等待双层样本键核验完成"},
  PRECHECK_FAILED:{text:"核验失败已阻断",tone:"bad",short:"样本键核验未通过，已阻断推进"},
  PRECHECK_UNVERIFIED:{text:"缺少双层核验证据",tone:"bad",short:"缺少匹配当前版本的核验证据"},
};
const NEED_ME_ZH={
  decision:{text:"需要你决策",tone:"warn"},
  handed_off:{text:"你已接手 · 可交回继续",tone:"warn"},
  pause_requested:{text:"等待安全点暂停",tone:"warn"},
  revision_pending:{text:"旧版已锁定 · 待修订",tone:"bad"},
  precheck_failed:{text:"核验未通过 · 已阻断",tone:"bad"},
  none:{text:"无需你操作",tone:"idle"},
};

/* ---------- context: compact collaboration components ---------- */
function executionState(snap){
  const c=snap?.collab, state=c?.state, gate=c?.gate_blocker;
  const compute=state?.compute_state;
  const grant=compute==="current"?"":compute==="revoked"?"计算授权已撤销":compute==="expired"?"计算授权已过期":"计算授权待核实";
  const human=state?.handoff_state==="handed_off";
  const paired=snap?.pairing?.state==="active";
  const pending=c?.pending_question;
  const precheck=["failed","unverifiable","metadata_only","rejected","queued","running"].includes(state?.precheck_status);
  const lock=state?.revision_locked?"原版本已锁定，待修订":grant||
    (pending?"等待研究员答复":state?.handoff_state==="pause_requested"?"等待安全点暂停":
    precheck?(GATE_ZH[gate?.code]?.text||"等待样本核验"):human?(paired?"研究员已接手":"重新配对后可交回"):gate?(GATE_ZH[gate.code]?.text||gate.message||"执行受阻"):"");
  return {grant,human,pending,lock,canReturn:human&&paired&&!grant&&!pending&&!precheck&&!state.revision_locked&&(!gate||gate.code==="HANDOFF_ACTIVE")};
}

function ExpandText({text,limit=90}){
  const [open,toggle]=useState(false);
  if(!text||text.length<=limit)return text;
  return <>{open?text:text.slice(0,limit)+"…"} <button type="button" className="lv-link" aria-expanded={open} onClick={()=>toggle(!open)}>{open?"收起":"展开全文"}</button></>;
}

function DecisionCard({question,nodeLabel,busy,onReply,onDefer,deferred,onExpand}){
  if(!question)return null;
  if(deferred){
    return <div className="lv-decision-chip" role="status">
      <span>待处理决策已暂缓（{nodeLabel}）· 执行已保持等待</span>
      <button type="button" className="lv-link" onClick={onExpand}>展开决策</button>
    </div>;
  }
  const q=question.question||{};
  const opts=Array.isArray(q.options)?q.options:[
    {choice:"retain",label:"保留原定口径继续"},
    {choice:"revise",label:"停止本版并申请修订"},
  ];
  const rec=q.recommended||"retain";
  const primaryOpt=opts.find(o=>o.choice===rec)||opts[0];
  const altOpts=opts.filter(o=>o!==primaryOpt);
  return <section className="lv-decision-card" aria-label="Agent 待决策问题" data-decision-id={question.id}>
    <div className="lv-decision-head">
      <h3>需要你确认 · {nodeLabel}</h3>

    </div>
    <p className="lv-decision-fact"><ExpandText text={q.fact_summary||question.summary}/></p>
    <p className="lv-decision-impact"><strong>影响：</strong><ExpandText text={q.impact||"请确认按原定口径继续，或停止本版并另建修订。"}/></p>
    <div className="lv-decision-actions">
      {primaryOpt&&<button type="button" className="lv-btn primary" disabled={busy} onClick={()=>onReply(question,primaryOpt.choice)}>
        {primaryOpt.label}
      </button>}
      {altOpts.map(o=><button key={o.choice} type="button" className="lv-btn" disabled={busy} onClick={()=>onReply(question,o.choice)}>
        {o.label}
      </button>)}
      <button type="button" className="lv-link" disabled={busy} onClick={()=>onDefer(question.id)}>稍后处理</button>
    </div>
    <details className="lv-decision-meta">
      <summary>决策锁与核验细节</summary>
      <span>决策锁 <code className="lv-num">{shortId(question.decision_lock)}</code> · 暂缓期间不会放行后续计算</span>
    </details>
  </section>;
}

function CollabInlinePanel({run,nodeKey,nodeLabel,collab,isTerminal,busy,onSend,restricted}){
  const [open,setOpen]=useState(false);
  const revLocked=!!collab?.state?.revision_locked;
  const policy=revLocked?"locked":restricted?"limited":isTerminal?"history":"active";
  const [intent,setIntent]=useState(()=>policy==="active"?"verify_sample_keys":"");
  const [note,setNote]=useState("");
  const previous=useRef(policy);
  const changed=previous.current!==policy;
  useEffect(()=>{
    if(previous.current!==policy){
      previous.current=policy;
      setIntent("");setNote("");
    }
  },[policy]);
  const options=COLLAB_INTENTS.filter(o=>policy==="active"||o.value==="annotate_node"||(!revLocked&&o.value==="request_revision"));
  const activeOpt=!changed&&options.find(o=>o.value===intent);
  const msgs=(collab?.messages||[]).filter(m=>m.node_key===nodeKey||!m.node_key).slice().reverse().slice(0,4);
  const presState=collab?.presence?.state||"waiting_client";

  const revCount=(collab?.revisions||[]).length;
  const hasPendingQ=!!collab?.pending_question;
  const sendNow=async()=>{
    if(!activeOpt)return;
    const ok=await onSend({intent:activeOpt.value,node_key:nodeKey||"argoism_scheduler",note:note.trim()});
    if(ok)setNote("");
  };
  return <div className="lv-collab-box" data-collab-panel="true">
    <div className="lv-collab-bar">
      <button type="button" className="lv-btn lv-btn-sm" aria-expanded={open} onClick={()=>setOpen(v=>!v)}>
        {isTerminal?"节点批注 / 申请修订":"给 Agent 指令"}
      </button>
      <span className="lv-collab-target">{nodeLabel||"当前任务"}</span>
      {revCount>0&&<span className="lv-collab-rev">{revLocked?"旧版已锁定 · ":""}待批修订 {revCount} 项</span>}
    </div>
    {open&&<div className="lv-collab-form">
      <div className="lv-collab-row">
        <label htmlFor="lv-collab-intent">协作意图</label>
        <select id="lv-collab-intent" disabled={busy} value={activeOpt?.value||""} onChange={e=>{setNote("");setIntent(e.target.value)}}>
          <option disabled value="">请选择操作</option>
          {options.map(o=><option key={o.value} value={o.value}>{o.label}</option>)}
        </select>
        <span className={`lv-collab-scope${activeOpt?.value==="request_revision"?" is-change":""}`}>{activeOpt?.scope}</span>
      </div>
      <div className="lv-collab-row">
        <label htmlFor="lv-collab-note">本机备注</label>
        <textarea id="lv-collab-note" rows={2} maxLength={400} disabled={!activeOpt||busy} value={activeOpt?note:""} onChange={e=>setNote(e.target.value)}
          autoComplete="off"
          placeholder={activeOpt?.value==="annotate_node"?"记录对该历史节点的核对意见…":"可选，仅供本机留痕（不会发往外部模型）…"}/>
      </div>
      <div className="lv-collab-submit">
        <button type="button" className="lv-btn primary lv-btn-sm" disabled={busy||!activeOpt||(activeOpt?.value==="annotate_node"&&!note.trim())} onClick={sendNow}>
          {activeOpt?.value==="annotate_node"?"保存批注":activeOpt?.value==="request_revision"?"提交待批修订":"发送指令"}
        </button>
        <span className="lv-muted">
          {activeOpt?.value==="annotate_node"?"仅本地账本":presState==="connected"?"客户端在线，可实时领取":"等待客户端连接"}
        </span>
      </div>
    </div>}
    {msgs.length>0&&(!hasPendingQ||open?<ul className="lv-collab-list" aria-label="近期协作指令记录">
      {msgs.map(m=>{
        const stLabel=m.state==="queued"&&presState!=="connected"?"等待客户端连接":(COLLAB_STATE_ZH[m.state]||m.state);
        const stTone=m.state==="completed"||m.state==="handed_off"||m.state==="recorded"?"done":m.state==="rejected"||m.state==="failed"?"bad":m.state==="executing"||m.state==="claimed"?"active":"warn";
        return <li key={m.id} data-collab-msg-state={m.state} data-collab-intent={m.intent}>
          <div className="lv-collab-msg-top">
            <span className="lv-collab-msg-title">{m.intent_label||m.intent}</span>
            <span className={`lv-tag ${stTone}`}>{stLabel}</span>
          </div>
          <p className="lv-collab-msg-sum">{m.summary}</p>
          {(m.evidence_digest||m.local_note)&&<div className="lv-collab-msg-meta">
            {m.evidence_digest&&<span>摘要 <code className="lv-num">{String(m.evidence_digest).slice(0,12)}</code></span>}
            {m.local_note&&<span>备注：{m.local_note}</span>}
          </div>}
        </li>;
      })}
    </ul>:<details className="lv-details lv-collab-history-fold">
      <summary>已记录协作消息（{collab.messages.length} 条）</summary>
      <ul className="lv-collab-list" aria-label="近期协作指令记录">
        {msgs.map(m=>{
          const stLabel=m.state==="queued"&&presState!=="connected"?"等待客户端连接":(COLLAB_STATE_ZH[m.state]||m.state);
          const stTone=m.state==="completed"||m.state==="handed_off"||m.state==="recorded"?"done":m.state==="rejected"||m.state==="failed"?"bad":m.state==="executing"||m.state==="claimed"?"active":"warn";
          return <li key={m.id} data-collab-msg-state={m.state} data-collab-intent={m.intent}>
            <div className="lv-collab-msg-top">
              <span className="lv-collab-msg-title">{m.intent_label||m.intent}</span>
              <span className={`lv-tag ${stTone}`}>{stLabel}</span>
            </div>
            <p className="lv-collab-msg-sum">{m.summary}</p>
          </li>;
        })}
      </ul>
    </details>)}
  </div>;
}

/* ---------- context: completed result with interval plot ---------- */
function ResultView({snap,run,onRecordReview,busy}){
  const [zoom,setZoom]=useState(false);
  const [revStatus,setRevStatus]=useState("reviewed_not_accepted");
  const [revNote,setRevNote]=useState("");
  const result=snap?.result;
  const review=snap?.review_record||snap?.collab?.review_record||null;
  const core=result?.core||{};
  const sample=result?.sample||{};
  const verified=result?.three_way_match===true;
  const hasNumbers=isNum(core.b)&&isNum(core.lower)&&isNum(core.upper);
  const b=Number(core.b),lower=Number(core.lower),upper=Number(core.upper);
  const canPlot=verified&&hasNumbers&&lower<=upper;
  const dom=canPlot?ciDomain(lower,upper,zoom):null;
  const plan=dom?tickPlan(dom.lo,dom.hi,5):{values:[],step:1,digits:0};
  const ticks=plan.values;
  const pct=v=>dom?((v-dom.lo)/(dom.hi-dom.lo))*100:0;
  const zeroIn=dom?dom.lo<=0&&dom.hi>=0:false;
  const variable=core.variable||"核心系数";
  const axisLabel=zoom?(zeroIn?"局部放大 · 含零线":"局部放大 · 不含零线"):"全局 · 含零线";
  const degenerate=canPlot&&upper===lower;
  return <section className="lv-result-strip" aria-label="核心结果" data-result-view="true">
    <div className="lv-context-head">
      <h2 tabIndex={-1}>核心结果</h2>
      {!result?<span className="lv-tag warn">尚无核验结果</span>:!verified?<span className="lv-tag bad">未通过核验</span>:null}
    </div>
    {!result
      ?<div className="lv-quarantine" role="status">
        <p>尚无核验结果，暂不展示估计值。原始记录仍保存在证据归档中，可前往研究项目查看。</p>
      </div>
      :!verified
      ?<div className="lv-quarantine" role="status">
        <p>三路核验没有通过，估计值不会在这里展示。原始记录仍保存在证据归档中，可前往研究项目查看。</p>
      </div>
      :!canPlot
        ?<div className="lv-quarantine" role="status"><p>结果数据不完整，暂不绘制区间。</p></div>
        :<>
          <div className="lv-result-lead">
            <span className="lv-result-label">{variable} 的系数</span>
            <div className="lv-result-value" data-testid="core-coefficient">{fmtFixed(b,5)}</div>
            <span className="lv-result-dir">{(result.direction||"方向未报")+(result.significance?` · ${result.significance}`:"")}</span>
          </div>
          <div className="lv-plot" data-axis={zoom?"zoom":"global"}>
            <div className="lv-plot-top">
              <span className="lv-axis-tag">{axisLabel}</span>
              <button type="button" className="lv-link lv-plot-zoom" onClick={()=>setZoom(v=>!v)} aria-pressed={zoom}>
                <Glyph name={zoom?"shrink":"zoom"} size={15}/>{zoom?"恢复全局":"放大区间"}
              </button>
            </div>
            <div className="lv-track" role="img" aria-label={`${variable} 系数 ${fmtCiValue(b,[lower,b,upper])}，95% 置信区间从 ${fmtCiValue(lower,[lower,b,upper])} 到 ${fmtCiValue(upper,[lower,b,upper])}。${axisLabel}。`}>
              <span className="lv-track-rule" aria-hidden="true"/>
              {zeroIn&&<span className="lv-zero" style={{left:`${pct(0)}%`}} aria-hidden="true"/>}
              {ticks.map(t=><span key={t} className={`lv-tick ${t===0?"is-zero":""}`} style={{left:`${pct(t)}%`}} aria-hidden="true"/>)}
              <span className="lv-ci" style={{left:`${pct(lower)}%`,width:`${Math.max(pct(upper)-pct(lower),0)}%`}} aria-hidden="true">
                <span className="lv-ci-point" style={{left:`${upper>lower?Math.max(0,Math.min(100,((b-lower)/(upper-lower))*100)):50}%`}}/>
              </span>
            </div>
            <div className="lv-ticks" aria-hidden="true">
              {ticks.map(t=><span key={t} className={t===0?"is-zero":""} style={{left:`${pct(t)}%`}}>{fmtTick(t,plan.step)}</span>)}
            </div>
          </div>
          <p className="lv-ci-numeric">95% 置信区间 <span className="lv-num">[{fmtCiValue(lower,[lower,b,upper])}, {fmtCiValue(upper,[lower,b,upper])}]</span>{degenerate&&<span className="lv-degenerate"> · 上下界相同</span>}</p>
          <div className="lv-stats">
            <div><span>有效样本</span><strong>{isNum(sample.N)?Number(sample.N).toLocaleString("en-US"):"—"}</strong></div>
            <div><span>企业聚类</span><strong>{isNum(sample.G)?Number(sample.G).toLocaleString("en-US"):"—"}</strong></div>
            <div><span>自由度</span><strong>{isNum(sample.df)?Number(sample.df).toLocaleString("en-US"):"—"}</strong></div>
          </div>
          <div className="lv-verify-line">
            <span>最大绝对差 <span className="lv-num">{isNum(result.max_abs_diff)?Number(result.max_abs_diff).toExponential(2):"—"}</span></span>
            <span className="lv-accept">人工复核：<strong>{review?review.label:"尚无人工复核记录"}</strong></span>
          </div>
          {onRecordReview&&<details className="lv-details lv-review-form">
            <summary>{review?"更新人工复核记录":"记录人工复核意见（不等于自动正式接纳）"}</summary>
            <div className="lv-collab-form">
              <div className="lv-collab-row">
                <label htmlFor="lv-review-status">复核状态</label>
                <select id="lv-review-status" value={revStatus} onChange={e=>setRevStatus(e.target.value)}>
                  <option value="reviewed_not_accepted">已复核（未正式接纳）</option>
                  <option value="revision_requested">已要求修订</option>
                  <option value="accepted_record">已记录人工复核意见（非自动正式接纳）</option>
                </select>
              </div>
              <div className="lv-collab-row">
                <label htmlFor="lv-review-note">复核备注</label>
                <textarea id="lv-review-note" rows={2} maxLength={500} value={revNote} onChange={e=>setRevNote(e.target.value)} autoComplete="off" placeholder="记录核对发现或待补证据…"/>
              </div>
              <div className="lv-collab-submit">
                <button type="button" className="lv-btn lv-btn-sm" disabled={busy} onClick={async()=>{await onRecordReview(revStatus,revNote.trim());setRevNote("");}}>保存复核记录</button>
              </div>
            </div>
          </details>}
          <details className="lv-details lv-evidence-details">
            <summary>审阅数值与样本证据</summary>
            <dl className="lv-kv lv-evidence-kv">
              <dt>估计值（原始精度）</dt><dd className="lv-num">{String(core.b)}</dd>
              <dt>标准误</dt><dd className="lv-num">{String(core.se)}</dd>
              <dt>置信下界</dt><dd className="lv-num">{String(core.lower)}</dd>
              <dt>置信上界</dt><dd className="lv-num">{String(core.upper)}</dd>
              <dt>p 值</dt><dd className="lv-num">{core.p!=null?String(core.p):"未提供"}</dd>
              {core.engine&&<><dt>主估计引擎</dt><dd>{core.engine}</dd></>}
              {isNum(sample.base)&&<><dt>原始观测</dt><dd className="lv-num">{Number(sample.base).toLocaleString("en-US")}</dd></>}
              {isNum(sample.complete)&&<><dt>完整观测</dt><dd className="lv-num">{Number(sample.complete).toLocaleString("en-US")}</dd></>}
              {Array.isArray(sample.fe)&&<><dt>固定效应</dt><dd>{sample.fe.join("、")}</dd></>}
              {sample.cluster&&<><dt>聚类变量</dt><dd>{sample.cluster}</dd></>}
              <dt>最大绝对差</dt><dd className="lv-num">{String(result.max_abs_diff)}</dd>
            </dl>
          </details>
          <p className="lv-hint">三种计算吻合不代表因果关系成立；是否接纳由研究者复核决定。</p>
        </>}
  </section>;
}

/* ---------- context: receipt reconciliation ---------- */
function ReconcileView({busy,onReconcile,onProject}){
  return <div className="lv-state-panel" data-state-panel="reconcile">
    <div className="lv-context-head">
      <h2 tabIndex={-1}>回执待核对</h2>
      <span className="lv-tag warn">暂未收到确认</span>
    </div>
    <p className="lv-context-lead">最近一步计算可能已经发出，但目前没有收到可核验的回执。为了不重复计算，这项试验已暂停后续步骤。</p>
    <dl className="lv-kv">
      <dt>已确认</dt><dd>前序计算与触发回执已保存</dd>
      <dt>待确认</dt><dd>独立参考计算是否已经完成</dd>
      <dt>自动重新计算</dt><dd>已关闭</dd>
    </dl>
    <p className="lv-hint">核对只读取服务端已有的回执，不会重新提交计算。若仍无法确认，请到研究项目查看原任务。</p>
    <div className="lv-state-actions">
      <button type="button" className="lv-btn primary lv-btn-lg" disabled={busy} onClick={()=>onReconcile()}>
        <Glyph name="refresh" size={17}/>{busy?"正在核对执行状态…":"核对执行状态"}
      </button>
      <button type="button" className="lv-btn lv-btn-lg" onClick={()=>onProject?.()}>查看原任务</button>
    </div>
  </div>;
}

function ReceiptUnknownView({onProject}){
  return <div className="lv-state-panel" data-state-panel="receipt-unknown">
    <div className="lv-context-head">
      <h2 tabIndex={-1}>正在核对执行状态</h2>
      <span className="lv-tag warn">回执未确认</span>
    </div>
    <p className="lv-context-lead">本次请求可能已经提交执行，但尚未收到可核验的执行回执。为避免重复计算，Argoism 不会自动重试，也不会用同一请求重复授权。</p>
    <dl className="lv-kv">
      <dt>已确认</dt><dd>本机请求与授权记录已保存</dd>
      <dt>待确认</dt><dd>服务端执行回执，以及研究是否已经启动</dd>
      <dt>自动重试</dt><dd>已关闭</dd>
    </dl>
    <p className="lv-hint">核对只读取服务端已有状态，不会重新提交计算。若仍无法确认，请核对原任务。</p>
    <div className="lv-state-actions">
      <button type="button" className="lv-btn lv-btn-lg" onClick={()=>onProject?.()}>核对原任务</button>
    </div>
  </div>;
}

/* ---------- context: request / trigger records ---------- */
function RequestGroupDetail({locked,clientNode,mcpNode,groupState,groupTone}){
  const substeps=mcpNode?.substeps||[];
  return <div className="lv-request-detail" data-node-detail="request">
    <div className="lv-context-head"><h2 tabIndex={-1}>{locked?"此前请求":"接收研究请求"}</h2><StateTag tone={locked?"idle":groupTone} state={groupState}>{locked?"已锁定":groupLabel(groupState)}</StateTag></div>
    <p className="lv-context-lead">{locked?"旧版不再执行。以下为锁定前记录。":"本机提交与受托执行均获准后开始研究。"}</p>
    <details className="lv-details" key={locked?"history":"active"} open={!locked}>
      <summary>{locked?"查看锁定前的请求记录":"请求与放行记录"}</summary>
    <div className="lv-subrecord">
      <div className="lv-subrecord-head"><h3>本机客户端请求</h3><StateTag state={clientNode?.state}/></div>
      <p className="lv-subrecord-note">{clientNode?.error||clientNode?.action||"尚未收到请求记录"}</p>
      <dl className="lv-kv lv-kv-compact">
        <dt>提交时间</dt><dd>{fmtClock(clientNode?.start)}</dd>
        <dt>完成时间</dt><dd>{clientNode?.end?fmtClock(clientNode.end):"—"}</dd>
        <dt>结果</dt><dd>{clientNode?.output_status||"—"}</dd>
      </dl>
    </div>
    <div className="lv-subrecord">
      <div className="lv-subrecord-head"><h3>本机受托客户端触发</h3><StateTag state={mcpNode?.state}/></div>
      <p className="lv-subrecord-note">{mcpNode?.error||"核对受托范围与冻结规格，并请求单次执行。"}</p>
      {substeps.length>0
        ?<ol className="lv-steps" aria-label="受托调用步骤">
          {substeps.map((st,i)=><li key={i}>
            <span className="lv-step-time">{fmtClock(st.at)}</span>
            <span className="lv-step-call">{TOOL_ZH[st.tool]||"受托步骤"}</span>
            <span className={`lv-step-result ${toneOfState(st.status)}`}>{statusLabel(st.status)}{st.receipt_id?` · ${shortId(st.receipt_id)}`:""}</span>
          </li>)}
        </ol>
        :<p className="lv-muted lv-subrecord-empty">尚未发起受托调用。</p>}
    </div>
    </details>
    <details className="lv-details lv-tech">
      <summary>技术记录</summary>
      <dl className="lv-kv lv-tech-kv">
        <dt>客户端</dt><dd>{ACTOR_DISPLAY[clientNode?.actor]||clientNode?.actor||"—"}</dd>
        <dt>请求编号</dt><dd className="lv-num">{clientNode?.input_ref||"—"}</dd>
        <dt>执行者</dt><dd>{mcpNode?.actor||"—"}</dd>
        <dt>受托别名</dt><dd>{mcpNode?.input_ref||"—"}</dd>
        <dt>触发回执</dt><dd className="lv-num">{mcpNode?.receipt||"—"}</dd>
        <dt>输出</dt><dd>{mcpNode?.output_status||"—"}</dd>
      </dl>
    </details>
  </div>;
}
function groupLabel(s){
  if(s==="done")return "已完成";
  if(s==="running")return "进行中";
  if(s==="ready")return "等待确认";
  if(s==="waiting_approval")return "等待你授权";
  if(s==="failed")return "未完成";
  if(s==="receipt_unknown")return "待核对";
  return "待开始";
}

/* ---------- context: a single real node ---------- */
function NodeDetail({node,nowMs,locked}){
  if(!node)return null;
  const actor=ACTOR_DISPLAY[node.actor]||node.actor||"Argoism";
  const subs=node.substeps||[];
  return <div className="lv-detail" data-node-detail={node.key}>
    <div className="lv-context-head"><h2 tabIndex={-1}>{node.label}</h2>{locked?<span>此前记录 · 已锁定</span>:<StateTag state={node.state}/>}</div>
    <p className="lv-context-lead">{node.error?null:node.action||NODE_DESC[node.key]||"—"}</p>
    {node.error&&<div className="lv-err-box" role="note">{node.error}</div>}
    <details className="lv-details"><summary>执行信息</summary><dl className="lv-kv">
      <dt>开始</dt><dd>{fmtClock(node.start)}</dd>
      <dt>结束</dt><dd>{node.end?fmtClock(node.end):(node.state==="running"?"进行中":"—")}</dd>
      <dt>耗时</dt><dd className="lv-num">{elapsedText(node,nowMs)}</dd>
      <dt>结果</dt><dd>{node.output_status||"—"}</dd>
      <dt>执行者</dt><dd>{actor}</dd>
    </dl></details>
    <details className="lv-details lv-tech">
      <summary>技术记录</summary>
      <dl className="lv-kv lv-tech-kv">
        <dt>实际动作</dt><dd>{node.action||"—"}</dd>
        <dt>原始执行者</dt><dd>{node.actor||"—"}</dd>
        <dt>输入版本</dt><dd className="lv-num">{node.input_ref||"—"}</dd>
        {node.receipt&&<><dt>回执</dt><dd className="lv-num lv-wrap">{String(node.receipt)}</dd></>}
        {node.version&&<><dt>版本</dt><dd>{node.version}</dd></>}
      </dl>
      {subs.length>0&&<ul className="lv-substeps">
        {subs.map((st,i)=><li key={i}><span>{fmtClock(st.at)} · {TOOL_ZH[st.tool]||"受托步骤"}</span><span>{statusLabel(st.status)}{st.receipt_id?` · ${shortId(st.receipt_id)}`:""}</span></li>)}
      </ul>}
    </details>
  </div>;
}

/* ---------- shared technical details ---------- */
function TechnicalDetails({snap,run,latencyMs,lastSyncAt,waitingMs}){
  if(!run)return null;
  return <details className="lv-details lv-tech lv-tech-global">
    <summary>运行标识与同步</summary>
    <dl className="lv-kv lv-tech-kv">
      <dt>任务别名</dt><dd>{snap?.alias||"—"}</dd>
      <dt>运行编号</dt><dd className="lv-num lv-wrap">{run.id}</dd>
      <dt>研究试验</dt><dd>{run.child_id}</dd>
      <dt>冻结规格</dt><dd className="lv-num">{snap?.plan_summary?.frozen_spec_digest?String(snap.plan_summary.frozen_spec_digest).slice(0,16):"—"}</dd>
      <dt>数据快照</dt><dd className="lv-num">{snap?.plan_summary?.snapshot_id?`${String(snap.plan_summary.snapshot_id).slice(0,12)} · V${snap.plan_summary.snapshot_version??"—"}`:"—"}</dd>
      <dt>配对状态</dt><dd>{PAIRING_ZH[snap?.pairing?.state]||"未配对"}</dd>
      <dt>允许列数</dt><dd>{snap?.plan_summary?.allowed_columns_count??"—"} 列</dd>
      <dt>最近同步</dt><dd>{fmtClock(lastSyncAt)}{latencyMs!=null?` · 同步延迟 ${Math.round(latencyMs)} 毫秒`:""}</dd>
      {waitingMs>0&&<><dt>批准前等待</dt><dd>{fmtDur(run.created_at,run.execution_started_at||run.delegate_trigger?.at,waitingMs+parseTime(run.created_at))}</dd></>}
      <dt>实例标识</dt><dd className="lv-num">{snap?.instance_id||"—"}</dd>
    </dl>
  </details>;
}

/* ================================================================== */
export function LiveResearchPanel({obscured,api,liveParams,onSwitchTab}){
  const [overview,setOverview]=useState(null);
  const [targetRunId,setTargetRunId]=useState("");
  const [targetAlias,setTargetAlias]=useState(()=>liveParams?.alias||"");
  const [activeReqId,setActiveReqId]=useState(()=>liveParams?.req||"");
  const [reqDetail,setReqDetail]=useState(null);
  const [snap,setSnap]=useState(null);
  const [liveEvents,setLiveEvents]=useState([]);
  const [pilotEvents,setPilotEvents]=useState([]);
  const [selectedKey,setSelectedKey]=useState("");
  const [privacy,setPrivacy]=useState({state:"unknown"});
  const [offline,setOffline]=useState(false);
  const [lastSyncAt,setLastSyncAt]=useState(null);
  const [latencyMs,setLatencyMs]=useState(null);
  const [pausePending,setPausePending]=useState(false);
  const [busy,setBusy]=useState(false);
  const [err,setErr]=useState("");
  const [pairAlias,setPairAlias]=useState(()=>liveParams?.alias||"demo-pilot");
  const [pairAllowExec,setPairAllowExec]=useState(true);
  const [autoFollow,setAutoFollow]=useState(true);
  const [feedOpen,setFeedOpen]=useState(false);
  const [replayIdx,setReplayIdx]=useState(null);
  const [nowMs,setNowMs]=useState(()=>Date.now());
  const [pickerOpen,setPickerOpen]=useState(false);
  const [probeTick,setProbeTick]=useState(0);
  const [viewFocused,setViewFocused]=useState(()=>typeof document!=="undefined"&&document.visibilityState==="visible"&&document.hasFocus());
  const [handshake,setHandshake]=useState(null);
  const [menuOpen,setMenuOpen]=useState(false);
  const [confirmAction,setConfirmAction]=useState(null);
  const [expandedQuestion,expandQuestion]=useState("");
  const scopeRef=useRef(0),sending=useRef(null),retryRef=useRef(null);
  const [delivery,setDelivery]=useState("");

  const liveSeqRef=useRef(0);
  const pilotSeqRef=useRef(0);
  const expectedSeqRef=useRef({live:0,pilot:0});
  const missedRef=useRef(0);
  const liveMapRef=useRef(new Map());
  const pilotMapRef=useRef(new Map());
  const baselineArmedRef=useRef(false);
  const pendingLatencyRef=useRef(new Map());
  const epochRef=useRef(0);
  const identityRef=useRef("");
  const lastFocusReqRef=useRef("");
  const targetRunIdRef=useRef(targetRunId);
  const targetAliasRef=useRef(targetAlias);
  const activeReqIdRef=useRef(activeReqId);
  const reqDetailRef=useRef(reqDetail);
  const privacyRef=useRef(privacy.state);
  const autoFollowRef=useRef(autoFollow);
  const apiRef=useRef(api);
  const panelRef=useRef(null);
  const contextRef=useRef(null);
  const sentHandshakeKeyRef=useRef("");
  const revokeRef=useRef(null);
  const lastRestoreProbeRef=useRef(0);
  const mountedRef=useRef(true);
  const overviewEventRef=useRef(null);
  const menuBtnRef=useRef(null);
  const sendingRef=useRef(false);
  const menuRef=useRef(null);
  const cancelConfirmRef=useRef(null);
  targetRunIdRef.current=targetRunId;
  targetAliasRef.current=targetAlias;
  activeReqIdRef.current=activeReqId;
  reqDetailRef.current=reqDetail;
  privacyRef.current=privacy.state;
  autoFollowRef.current=autoFollow;
  apiRef.current=api;

  useEffect(()=>{
    mountedRef.current=true;
    return ()=>{mountedRef.current=false;};
  },[]);

  useEffect(()=>{
    const onOverview=e=>overviewEventRef.current?.(e.detail);
    window.addEventListener("argo-live-overview",onOverview);
    return ()=>window.removeEventListener("argo-live-overview",onOverview);
  },[]);

  useEffect(()=>{
    window.__argoLiveLatencyRecords=window.__argoLiveLatencyRecords||[];
    window.__argoLiveLatency=window.__argoLiveLatency||[];
    window.__argoLiveMissedEvents=window.__argoLiveMissedEvents||0;
  },[]);

  function resetCaches(){
    liveSeqRef.current=0;
    pilotSeqRef.current=0;
    expectedSeqRef.current={live:0,pilot:0};
    liveMapRef.current=new Map();
    pilotMapRef.current=new Map();
    pendingLatencyRef.current=new Map();
    baselineArmedRef.current=false;
    setLiveEvents([]);
    setPilotEvents([]);
    setSelectedKey("");
    setReplayIdx(null);
    setHandshake(null);
    setMenuOpen(false);
    setConfirmAction(null);
    sentHandshakeKeyRef.current="";
  }

  function redactSnap(prev,info={}){
    if(!prev)return prev;
    const rn=prev.run?{...prev.run,
      results_readable:false,
      disclosure_state:info.disclosure_state||prev.run.disclosure_state,
      disclosure_reason:info.disclosure_reason||prev.run.disclosure_reason,
      evidence_retained:info.evidence_retained??prev.run.evidence_retained,
    }:null;
    return {...prev,result:null,tree:[],live_events:[],pilot_events:[],collab:null,review_record:null,run:rn};
  }

  function clearProtected(nextState,info={}){
    epochRef.current+=1;
    resetCaches();
    privacyRef.current=nextState;
    setPrivacy({state:nextState,...info});
    setSnap(prev=>redactSnap(prev,info));
  }

  function markDenied(info={}){
    const payload={disclosure_state:info.disclosure_state||"permission_unconfirmed",
      disclosure_reason:info.disclosure_reason||"当前任务不再允许展示数值结果，已隐藏全部结果与敏感详情。",
      evidence_retained:info.evidence_retained??privacy.evidence_retained};
    if(privacyRef.current!=="denied")clearProtected("denied",payload);
    else setSnap(prev=>redactSnap(prev,payload));
  }

  function markUnconfirmed(reason){
    const payload={disclosure_reason:reason||"当前无法确认读取权，已隐藏数值；恢复后将从新的授权响应重新加载。"};
    if(privacyRef.current==="denied")return;
    if(privacyRef.current!=="unconfirmed")clearProtected("unconfirmed",payload);
    else setSnap(prev=>redactSnap(prev,payload));
  }

  // The App-level focus watcher also polls overview. Share its permission facts so
  // the very first denied response clears protected UI, even when that response
  // belongs to the watcher rather than this panel's own polling loop.
  function acceptSharedOverview(ov){
    if(!ov||typeof ov!=="object")return;
    const ident=`${ov.instance_id||""}|${ov.viewer_ref||""}`;
    if(!identityRef.current||identityRef.current!==ident)return;
    const viewed=targetRunIdRef.current;
    if(!viewed)return;
    const item=(ov.runs||[]).find(r=>r.id===viewed);
    if(!item||item.results_readable!==true){
      markDenied({
        disclosure_state:item?.disclosure_state||"permission_unconfirmed",
        disclosure_reason:item?.disclosure_reason||"当前账号对此任务没有结果读取权，数值与详情已清空。",
        evidence_retained:item?.evidence_retained,
      });
    }else if(privacyRef.current!=="allowed"){
      const stamp=Date.now();
      if(stamp-lastRestoreProbeRef.current>1200){
        lastRestoreProbeRef.current=stamp;
        setProbeTick(v=>v+1);
      }
    }
  }
  overviewEventRef.current=acceptSharedOverview;

  function resetForTarget(runId,alias,requestId){
    scopeRef.current++;
    sending.current=null;retryRef.current=null;expandQuestion("");setDelivery("");setBusy(false);setErr("");
    epochRef.current+=1;
    resetCaches();
    setSnap(null);
    setErr("");
    setAutoFollow(true);
    privacyRef.current="unknown";
    setPrivacy({state:"unknown"});
    const nextReq=requestId===undefined?"":requestId;
    targetRunIdRef.current=runId||"";
    targetAliasRef.current=alias||"";
    activeReqIdRef.current=nextReq;
    setTargetRunId(runId||"");
    setTargetAlias(alias||"");
    setActiveReqId(nextReq);
    setProbeTick(v=>v+1);
  }

  // One local clock tick only while an execution or waiting window is active.
  useEffect(()=>{
    if(!snap?.run||snap.is_terminal)return;
    const t=setInterval(()=>setNowMs(Date.now()),1000);
    return ()=>clearInterval(t);
  },[snap?.run?.id,snap?.is_terminal]);

  useEffect(()=>{
    if(pausePending&&(snap?.run?.paused||snap?.is_terminal))setPausePending(false);
  },[snap?.run?.paused,snap?.is_terminal,pausePending]);

  // Low-frequency overview: identity switch, focus routing and permission revalidation.
  useEffect(()=>{
    let alive=true,timer;
    async function checkOverview(){
      let ov;
      try{
        ov=await apiRef.current("/live/overview");
      }catch{
        if(!mountedRef.current)return;
        setOffline(true);
        markUnconfirmed("连接中断，当前读取权无法确认；数值已隐藏，恢复后重新加载。");
        if(alive)timer=setTimeout(checkOverview,3000);
        return;
      }
      if(!mountedRef.current)return;
      const ident=`${ov.instance_id||""}|${ov.viewer_ref||""}`;
      const changed=!!identityRef.current&&identityRef.current!==ident;
      if(changed){
        // Clear everything first; only then accept data belonging to the new account / instance.
        identityRef.current="";
        lastFocusReqRef.current="";
        lastRestoreProbeRef.current=0;
        setOverview(null);
        setReqDetail(null);
        setOffline(false);
        setLastSyncAt(null);
        resetForTarget("","", "");
        identityRef.current=ident;
      }else{
        identityRef.current=ident;
      }
      setOverview(ov);
      setOffline(false);
      const foc=ov.latest_focus;
      if(foc?.request_id&&foc.request_id!==lastFocusReqRef.current){
        lastFocusReqRef.current=foc.request_id;
        activeReqIdRef.current=foc.request_id;
        setActiveReqId(foc.request_id);
        const changedTarget=(foc.pilot_run_id||"")!==targetRunIdRef.current;
        if(changedTarget){
          resetForTarget(foc.pilot_run_id||"",foc.alias||"",foc.request_id);
        }else{
          setTargetAlias(foc.alias||"");
          targetAliasRef.current=foc.alias||"";
        }
        setPickerOpen(false);
        setAutoFollow(true);
      }
      if(!changed){
        const viewed=targetRunIdRef.current;
        if(viewed){
          const item=(ov.runs||[]).find(r=>r.id===viewed);
          if(!item||item.results_readable!==true){
            markDenied({
              disclosure_state:item?.disclosure_state||"permission_unconfirmed",
              disclosure_reason:item?.disclosure_reason||"当前账号对此任务没有结果读取权，数值与详情已清空。",
              evidence_retained:item?.evidence_retained,
            });
          }else if(privacyRef.current!=="allowed"){
            // An overview is a permission probe only. Restoration always waits for a fresh authorized snapshot.
            const stamp=Date.now();
            if(stamp-lastRestoreProbeRef.current>1200){
              lastRestoreProbeRef.current=stamp;
              setProbeTick(v=>v+1);
            }
          }
        }
      }
      if(alive)timer=setTimeout(checkOverview,3000);
    }
    checkOverview();
    return ()=>{alive=false;clearTimeout(timer);};
  },[probeTick]);

  // Request-bound detail. Poll only while a request is still able to change state.
  useEffect(()=>{
    if(!activeReqId){setReqDetail(null);return;}
    let alive=true;
    apiRef.current(`/live/intents/${activeReqId}`).then(d=>{
      if(alive&&activeReqIdRef.current===activeReqId)setReqDetail(d);
    }).catch(e=>{
      if(alive&&/404/.test(String(e?.message||"")))setReqDetail(null);
    });
    return ()=>{alive=false;};
  },[activeReqId,probeTick]);

  useEffect(()=>{
    if(!activeReqId||!reqDetail)return;
    if(!["awaiting_owner_confirm","ambiguous","awaiting_window","triggering","triggered","receipt_unknown"].includes(reqDetail.state))return;
    let alive=true;
    const id=activeReqId;
    const timer=setInterval(async()=>{
      try{
        const d=await apiRef.current(`/live/intents/${id}`);
        if(alive&&activeReqIdRef.current===id)setReqDetail(prev=>prev?{...prev,...d}:d);
      }catch{}
    },1000);
    return ()=>{alive=false;clearInterval(timer);};
  },[activeReqId,reqDetail?.state]);

  // Adaptive snapshot polling. Initial load and catch-up are excluded from live latency samples.
  useEffect(()=>{
    let alive=true,timer;
    async function pull(){
      const startEpoch=epochRef.current;
      const capturedRun=targetRunIdRef.current;
      const capturedAlias=targetAliasRef.current;
      const qs=new URLSearchParams();
      if(capturedRun)qs.set("pilot_run_id",capturedRun);
      else if(capturedAlias)qs.set("alias",capturedAlias);
      qs.set("after_live",String(liveSeqRef.current));
      qs.set("after_pilot",String(pilotSeqRef.current));
      let res;
      try{
        res=await apiRef.current(`/live/snapshot?${qs.toString()}`);
      }catch(e){
        if(!alive)return;
        if(startEpoch===epochRef.current){
          setOffline(true);
          markUnconfirmed("连接中断，当前读取权无法确认；数值已隐藏，恢复后重新加载。");
        }
        if(alive)timer=setTimeout(pull,1500);
        return;
      }
      if(!alive)return;
      if(startEpoch!==epochRef.current){timer=setTimeout(pull,500);return;}
      if(res.instance_id&&res.viewer_ref){
        const ident=`${res.instance_id}|${res.viewer_ref}`;
        if(identityRef.current&&identityRef.current!==ident){timer=setTimeout(pull,300);return;}
      }
      if(capturedRun&&res.run&&res.run.id!==capturedRun){timer=setTimeout(pull,300);return;}
      if(capturedAlias!==targetAliasRef.current){timer=setTimeout(pull,300);return;}
      const rcv=Date.now();
      if(!res.run){
        setOffline(false);
        setLastSyncAt(new Date(rcv).toISOString());
        privacyRef.current="allowed";
        setPrivacy({state:"allowed"});
        baselineArmedRef.current=false;
        setSnap(res);
        return; // no task/ambiguous selection waits for overview/detail-driven target changes
      }
      setOffline(false);
      setLastSyncAt(new Date(rcv).toISOString());
      if(!res.run.results_readable){
        const info={
          disclosure_state:res.run.disclosure_state,disclosure_reason:res.run.disclosure_reason,
          evidence_retained:res.run.evidence_retained,
        };
        if(privacyRef.current!=="denied")clearProtected("denied",info);
        else setSnap(redactSnap(res,info));
        setSnap(redactSnap(res,info));
        return; // terminal or not, permission revalidation is owned by low-frequency overview/events
      }
      if(!capturedRun){
        targetRunIdRef.current=res.run.id;
        setTargetRunId(res.run.id);
      }
      const wasAllowed=privacyRef.current==="allowed";
      const baseline=!wasAllowed||!baselineArmedRef.current;
      const newLive=res.live_events||[];
      const newPilot=res.pilot_events||[];
      const serverLiveLast=Number(res.live_events_last_seq||0);
      const serverPilotLast=Number(res.pilot_events_last_seq||0);
      if(!baseline){
        const missingLive=Math.max(0,serverLiveLast-liveSeqRef.current-newLive.length);
        const missingPilot=Math.max(0,serverPilotLast-pilotSeqRef.current-newPilot.length);
        missedRef.current+=missingLive+missingPilot;
        for(const e of newLive){
          const key=`L:${res.run.id}:${e.seq}`;
          if(!pendingLatencyRef.current.has(key))pendingLatencyRef.current.set(key,{event_id:key,stream:"live",seq:e.seq,at:e.at,request_id:e.request_id||null});
        }
        for(const e of newPilot){
          const key=`P:${res.run.id}:${e.seq}`;
          if(!pendingLatencyRef.current.has(key))pendingLatencyRef.current.set(key,{event_id:key,stream:"pilot",seq:e.seq,at:e.at});
        }
      }
      expectedSeqRef.current={live:serverLiveLast,pilot:serverPilotLast};
      if(window&&window.__argoLiveLatencyRecords)window.__argoLiveMissedEvents=missedRef.current;
      if(newLive.length){
        newLive.forEach(e=>liveMapRef.current.set(e.seq,e));
        liveSeqRef.current=Math.max(liveSeqRef.current,serverLiveLast);
        setLiveEvents([...liveMapRef.current.values()].sort((a,b)=>a.seq-b.seq));
      }else if(serverLiveLast)liveSeqRef.current=Math.max(liveSeqRef.current,serverLiveLast);
      if(newPilot.length){
        newPilot.forEach(e=>pilotMapRef.current.set(e.seq,e));
        pilotSeqRef.current=Math.max(pilotSeqRef.current,serverPilotLast);
        setPilotEvents([...pilotMapRef.current.values()].sort((a,b)=>a.seq-b.seq));
      }else if(serverPilotLast)pilotSeqRef.current=Math.max(pilotSeqRef.current,serverPilotLast);
      privacyRef.current="allowed";
      setPrivacy({state:"allowed"});
      baselineArmedRef.current=true;
      setSnap(res);
      if(res.server_ts){
        const lat=Math.max(0,rcv-Date.parse(res.server_ts));
        if(Number.isFinite(lat))setLatencyMs(lat);
      }
      if(res.is_terminal)return; // stop high-frequency detail polling at terminal; overview stays low-frequency
      timer=setTimeout(pull,700);
    }
    pull();
    return ()=>{alive=false;clearTimeout(timer);};
  },[targetRunId,targetAlias,probeTick]);

  // Latency is measured only after the live batch has been committed and two animation frames elapsed.
  useEffect(()=>{
    if(privacy.state!=="allowed"||!pendingLatencyRef.current.size)return;
    if(document.visibilityState!=="visible")return;
    let raf1=0,raf2=0;
    raf1=requestAnimationFrame(()=>{
      raf2=requestAnimationFrame(()=>{
        if(privacyRef.current!=="allowed")return;
        const now=Date.now();
        const records=window.__argoLiveLatencyRecords=window.__argoLiveLatencyRecords||[];
        const numeric=window.__argoLiveLatency=window.__argoLiveLatency||[];
        for(const [key,pending] of [...pendingLatencyRef.current.entries()]){
          pendingLatencyRef.current.delete(key);
          const atMs=parseTime(pending.at);
          if(atMs===null)continue;
          const ms=Math.max(0,now-atMs);
          records.push({...pending,rendered_at:new Date(now).toISOString(),latency_ms:ms,method:"two_raf_after_dom_commit"});
          numeric.push(ms);
        }
      });
    });
    return ()=>{cancelAnimationFrame(raf1);cancelAnimationFrame(raf2);};
  },[liveEvents,pilotEvents,privacy.state]);

  // Persistently visible/focused panel check, connectivity probe, and handshake revocation on loss.
  function revokeHandshakeNow(reason){
    setHandshake(null);
    sentHandshakeKeyRef.current="";
    const rq=reqDetailRef.current;
    if(rq?.action==="run-approved"&&rq?.state==="awaiting_window"){
      apiRef.current("/live/ui-handshake/revoke",{request_id:rq.request_id,reason},"POST").catch(()=>{});
    }
  }
  revokeRef.current=revokeHandshakeNow;

  useEffect(()=>{
    const update=()=>{
      const v=document.visibilityState==="visible"&&document.hasFocus();
      setViewFocused(v);
      if(!v)revokeRef.current?.("window_hidden_or_unfocused");
      else setProbeTick(v=>v+1);
    };
    const online=()=>setProbeTick(v=>v+1);
    document.addEventListener("visibilitychange",update);
    window.addEventListener("focus",update);
    window.addEventListener("blur",update);
    window.addEventListener("online",online);
    update();
    return ()=>{
      document.removeEventListener("visibilitychange",update);
      window.removeEventListener("focus",update);
      window.removeEventListener("blur",update);
      window.removeEventListener("online",online);
      revokeRef.current?.("view_unmounted");
    };
  },[]);

  const access=executionState(snap);
  const locked=!!snap?.collab?.state?.revision_locked;
  const {view,switcher}=useLiveMap();
  useEffect(()=>{
    if(handshake&&(obscured||access.lock||snap?.run?.paused))revokeHandshakeNow("execution_blocked");
  },[obscured,access.lock,snap?.run?.paused,handshake]);
  // Request-bound, visibility-gated handshake. No alias/run can substitute for this nonce and window id.
  useEffect(()=>{
    if(obscured||access.lock||snap?.run?.paused||!viewFocused||!activeReqId||!reqDetail||!snap?.run)return;
    if(reqDetail.action!=="run-approved"||reqDetail.state!=="awaiting_window"||!reqDetail.handshake_nonce)return;
    if(document.visibilityState!=="visible"||!document.hasFocus())return;
    const rect=panelRef.current?.getBoundingClientRect();
    if(!rect||rect.width<2||rect.height<2||rect.bottom<=0||rect.top>=window.innerHeight)return;
    const myWindow=liveParams?.windowId||"";
    if(!myWindow||myWindow!==reqDetail.window_session_id)return;
    if(reqDetail.pilot_run_id!==snap.run.id||reqDetail.project_id!==snap.run.project_id)return;
    if(snap.run.phase!=="awaiting_delegate")return;
    if(snap.instance_id&&reqDetail.instance_id&&snap.instance_id!==reqDetail.instance_id)return;
    if(snap.plan_summary?.frozen_spec_digest!==reqDetail.frozen_spec_digest)return;
    if(snap.pairing?.id!==reqDetail.pairing_id||snap.pairing?.state!=="active"||!snap.pairing?.allow_execute)return;
    const key=`${reqDetail.request_id}|${reqDetail.handshake_nonce}|${reqDetail.revision}`;
    if(sentHandshakeKeyRef.current===key)return;
    sentHandshakeKeyRef.current=key;
    const body={
      request_id:reqDetail.request_id,handshake_nonce:reqDetail.handshake_nonce,
      window_session_id:myWindow,pilot_run_id:reqDetail.pilot_run_id,plan_id:reqDetail.plan_id,
      pairing_id:reqDetail.pairing_id,frozen_spec_digest:reqDetail.frozen_spec_digest,
      view_state:"visible_focused",
    };
    (async()=>{
      try{
        const r=await apiRef.current("/live/ui-ready",body,"POST");
        setReqDetail(prev=>prev&&prev.request_id===reqDetail.request_id?{
          ...prev,state:r.state||"triggering",started:!!r.started,
          trigger_receipt_id:r.trigger_receipt_id||prev.trigger_receipt_id,
        }:prev);
        if(r.state==="awaiting_window"&&r.handshake_id){
          setHandshake({request_id:reqDetail.request_id,handshake_id:r.handshake_id,handshake_nonce:body.handshake_nonce,revision:reqDetail.revision,window_session_id:myWindow});
        }else{
          setHandshake(null);
        }
        setProbeTick(v=>v+1);
      }catch(e){
        sentHandshakeKeyRef.current="";
        setErr(humanError(e));
      }
    })();
  },[obscured,access.lock,snap?.run?.paused,viewFocused,activeReqId,reqDetail?.state,reqDetail?.handshake_nonce,reqDetail?.revision,
     reqDetail?.pairing_id,reqDetail?.pilot_run_id,reqDetail?.window_session_id,targetRunId,
     snap?.run?.id,snap?.run?.phase,snap?.pairing?.id,snap?.pairing?.state,snap?.pairing?.allow_execute,
     snap?.plan_summary?.frozen_spec_digest,probeTick]);

  useEffect(()=>{
    if(!handshake)return;
    let alive=true;
    const timer=setInterval(async()=>{
      try{
        await apiRef.current("/live/ui-handshake/heartbeat",{
          request_id:handshake.request_id,handshake_id:handshake.handshake_id,
          handshake_nonce:handshake.handshake_nonce,window_session_id:handshake.window_session_id,
        },"POST");
      }catch(e){
        if(alive){
          setHandshake(null);
          sentHandshakeKeyRef.current="";
          setErr(humanError(e));
          setProbeTick(v=>v+1);
        }
      }
    },1000);
    return ()=>{alive=false;clearInterval(timer);};
  },[handshake?.handshake_id]);

  useEffect(()=>{
    if(autoFollow&&snap?.run&&privacy.state==="allowed"&&snap.tree?.length){
      const rq=reqDetailRef.current;
      const unknown=!!rq&&rq.action==="run-approved"&&rq.state==="receipt_unknown";
      const fk=unknown?RECEIPT_UNKNOWN_KEY:defaultFocusNode(snap.tree,snap.run.phase);
      if(fk)setSelectedKey(fk);
    }
  },[autoFollow,snap?.run?.id,snap?.run?.phase,privacy.state,snap?.tree,reqDetail?.state]);

  // Close the overflow menu when clicking elsewhere.
  useEffect(()=>{
    if(!menuOpen)return;
    const onDown=e=>{
      if(menuRef.current?.contains(e.target)||menuBtnRef.current?.contains(e.target))return;
      setMenuOpen(false);
    };
    document.addEventListener("mousedown",onDown);
    return ()=>document.removeEventListener("mousedown",onDown);
  },[menuOpen]);

  // Esc: menu → confirm → return from history review to the live focus. Focus is restored.
  useEffect(()=>{
    const onKey=e=>{
      if(e.key!=="Escape")return;
      if(menuOpen){
        e.preventDefault();setMenuOpen(false);menuBtnRef.current?.focus();
      }else if(confirmAction){
        e.preventDefault();setConfirmAction(null);menuBtnRef.current?.focus();
      }else if(privacyRef.current==="allowed"&&!autoFollowRef.current){
        e.preventDefault();
        setAutoFollow(true);
        setSelectedKey(defaultFocusNode(snap?.tree||[],snap?.run?.phase));
        requestAnimationFrame(()=>{
          const el=panelRef.current?.querySelector(".lv-step[aria-pressed='true']")||contextRef.current?.querySelector("h2");
          el?.focus?.({preventScroll:true});
        });
      }
    };
    window.addEventListener("keydown",onKey);
    return ()=>window.removeEventListener("keydown",onKey);
  },[menuOpen,confirmAction,snap?.tree,snap?.run?.phase]);

  useEffect(()=>{
    if(confirmAction){
      const t=setTimeout(()=>cancelConfirmRef.current?.focus(),0);
      return ()=>clearTimeout(t);
    }
  },[confirmAction]);

  const fullTimeline=useMemo(()=>{
    const items=[];
    liveEvents.forEach(e=>items.push({
      id:`L-${e.seq}`,at:e.at,actor:ACTOR_ZH[e.actor]||"本机客户端",
      msg:e.note||e.action||"状态更新",
      tag:e.receipt_id?`回执 ${shortId(e.receipt_id)}`:(EVENT_STATUS_ZH[e.status]||VERB_ZH[e.action]||"状态更新"),
      status:e.status,
    }));
    pilotEvents.forEach(e=>items.push({
      id:`P-${e.seq}`,at:e.at,actor:ACTOR_ZH[e.node]||"Argoism 调度",
      msg:e.note||VERB_ZH[e.verb]||"执行状态更新",
      tag:VERB_ZH[e.verb]||"执行事件",
      status:e.verb,
    }));
    items.sort((a,b)=>(parseTime(a.at)||0)-(parseTime(b.at)||0)||a.id.localeCompare(b.id));
    return items;
  },[liveEvents,pilotEvents]);

  useEffect(()=>{
    if(replayIdx===null)return;
    if(replayIdx>=fullTimeline.length)return;
    const t=setTimeout(()=>setReplayIdx(v=>v===null?null:v+1),450);
    return ()=>clearTimeout(t);
  },[replayIdx,fullTimeline.length]);

  const visibleTimeline=replayIdx===null?fullTimeline:fullTimeline.slice(0,replayIdx);
  const run=snap?.run;
  const allowed=privacy.state==="allowed";
  const tree=allowed?(snap?.tree||[]):[];
  const byKey=useMemo(()=>Object.fromEntries(tree.map(n=>[n.key,n])),[tree]);
  const activeFocusKey=useMemo(()=>allowed?(access.pending?.node_key||defaultFocusNode(tree,run?.phase)):"",[allowed,tree,run?.phase,access.pending?.node_key]);

  async function doControl(action){
    if(!run?.id)return;
    setErr("");setBusy(true);
    if(action==="pause")setPausePending(true);
    try{
      await api(`/r5/pilots/${run.id}/control`,{action},"POST");
      setProbeTick(v=>v+1);
    }catch(e){
      setPausePending(false);
      setErr(humanError(e));
    }finally{setBusy(false);}
  }

  async function doPair(){
    if(!run?.id)return;
    setErr("");setBusy(true);
    try{
      const r=await api("/live/pairings",{
        pilot_run_id:run.id,
        alias:pairAlias.trim().toLowerCase()||"demo-pilot",
        allow_execute:pairAllowExec,
        ttl_seconds:1800,
      },"POST");
      setTargetAlias(r.pairing.alias||"");
      targetAliasRef.current=r.pairing.alias||"";
      setTargetRunId(run.id);
      targetRunIdRef.current=run.id;
      setProbeTick(v=>v+1);
    }catch(e){setErr(humanError(e));}finally{setBusy(false);}
  }

  async function doAuthorize(pilot_run_id,alias){
    if(!activeReqId||sendingRef.current)return;
    sendingRef.current=true;
    setErr("");setBusy(true);
    try{
      const res=await api(`/live/intents/${activeReqId}/authorize`,{pilot_run_id,alias},"POST");
      setReqDetail(res);
      resetForTarget(res.pilot_run_id,res.alias,activeReqId);
      setPickerOpen(false);
    }catch(e){setErr(humanError(e));}finally{sendingRef.current=false;setBusy(false);}
  }

  async function doCancelRequest(){
    if(!activeReqId)return;
    setErr("");setBusy(true);
    try{
      const res=await api(`/live/intents/${activeReqId}/cancel`,{},"POST");
      setReqDetail(res);
    }catch(e){setErr(humanError(e));}finally{setBusy(false);}
  }

  async function doRevokePairing(){
    const pid=snap?.pairing?.id;
    if(!pid)return;
    setErr("");setBusy(true);
    try{
      await api(`/live/pairings/${pid}/revoke`,{},"POST");
      setProbeTick(v=>v+1);
    }catch(e){setErr(humanError(e));}finally{setBusy(false);}
  }

  function pickRun(rid,al){
    resetForTarget(rid,al||"", "");
    setPickerOpen(false);
    setAutoFollow(true);
    setProbeTick(v=>v+1);
  }

  function handleSelectNode(k){
    setSelectedKey(k);
    setAutoFollow(k===activeFocusKey);
  }

  function returnToCurrent(){
    const rq=reqDetailRef.current;
    const unknown=!!rq&&rq.action==="run-approved"&&rq.state==="receipt_unknown";
    const key=unknown?RECEIPT_UNKNOWN_KEY:activeFocusKey;
    setAutoFollow(true);
    setSelectedKey(key);
    requestAnimationFrame(()=>{
      const el=panelRef.current?.querySelector(`[data-node-key="${key}"]`);
      if(el)el.focus?.({preventScroll:true});
      else contextRef.current?.querySelector("h2")?.focus?.({preventScroll:true});
    });
  }

  function startReplay(){
    setReplayIdx(0);
    setFeedOpen(true);
  }
  function stopReplay(){setReplayIdx(null);}

  async function runConfirm(){
    if(confirmAction==="revoke")await doControl("revoke");
    else if(confirmAction==="unpair")await doRevokePairing();
    setConfirmAction(null);
  }

  async function doSendCollab(payload){
    if(!run?.id||sending.current)return false;
    const scope=scopeRef.current;
    const body={...payload,request_id:activeReqId||undefined};
    const signature=JSON.stringify([run.id,body]);
    if(retryRef.current?.signature!==signature)retryRef.current={signature,key:crypto.randomUUID()};
    sending.current=signature;
    setErr("");setBusy(true);setDelivery("指令已发送，等待受理");
    try{
      const res=await api(`/live/runs/${run.id}/collab/command`,{...body,idempotency_key:retryRef.current.key},"POST");
      if(scope!==scopeRef.current||privacyRef.current!=="allowed")return false;
      const msg=res?.msg;
      setProbeTick(v=>v+1);
      if(res?.collab)setSnap(prev=>prev?.run?.id===run.id?{...prev,collab:res.collab}:prev);
      if(!res?.ok||!msg?.state||["rejected","failed","superseded"].includes(msg.state)){
        setErr((msg?.state==="failed"?"执行失败":"未受理")+" · "+(msg?.summary||msg?.status_reason||"请刷新后重试"));
        return false;
      }
      retryRef.current=null;
      return true;
    }catch(e){if(scope===scopeRef.current)setErr(humanError(e));return false;}
    finally{if(scope===scopeRef.current){sending.current=null;setBusy(false);setDelivery("");}}
  }

  async function doReturnToAgent(){
    if(!run?.id)return false;
    return await doSendCollab({
      intent:"return_to_agent",
      node_key:effectiveKey&&byKey[effectiveKey]?effectiveKey:"argoism_scheduler",
      expected_frozen_spec_digest:snap?.plan_summary?.frozen_spec_digest,
      expected_phase:run.phase,
    });
  }

  async function doReplyQuestion(question,choice){
    if(!run?.id||!question)return false;
    return await doSendCollab({
      intent:"reply_question",
      question_id:question.id,
      decision_lock:question.decision_lock,
      choice,
      node_key:question.node_key||"argoism_scheduler",
    });
  }

  async function doDeferQuestion(questionId){
    if(!run?.id||!questionId||sending.current)return;
    const scope=scopeRef.current;
    sending.current=questionId;setBusy(true);setErr("");
    try{
      const res=await api(`/live/runs/${run.id}/collab/questions/${questionId}/defer`,{},"POST");
      if(scope!==scopeRef.current||privacyRef.current!=="allowed")return;
      if(!res?.ok||res.msg?.id!==questionId||!res.msg.deferred_at)throw Error("未收到暂缓确认");
      setSnap(prev=>prev?.collab?.pending_question?.id===questionId?{...prev,collab:{...prev.collab,pending_question:res.msg}}:prev);
      expandQuestion("");setProbeTick(v=>v+1);
    }catch(e){if(scope===scopeRef.current)setErr("暂缓失败，请重试 · "+humanError(e));}
    finally{if(scope===scopeRef.current){sending.current=null;setBusy(false);}}
  }

  async function doRecordReview(status,note){
    if(!run?.id)return;
    setErr("");setBusy(true);
    try{
      await api(`/live/runs/${run.id}/review`,{status,note},"POST");
      setProbeTick(v=>v+1);
    }catch(e){setErr(humanError(e));}
    finally{setBusy(false);}
  }

  const allRuns=overview?.runs||[];
  const needsSelection=pickerOpen||(!run&&!reqDetail&&snap?.match_mode==="ambiguous");
  const isEmpty=!run&&!needsSelection&&snap&&["empty","not_found"].includes(snap.match_mode)&&!reqDetail;
  const reqAction=reqDetail?.action==="run-approved";

  if(!locked&&!access.grant&&reqAction&&["awaiting_owner_confirm","ambiguous"].includes(reqDetail.state)){
    return <RequestGate key={reqDetail.request_id} requestDetail={reqDetail}
      onAuthorize={doAuthorize} onCancel={doCancelRequest} onProject={()=>onSwitchTab?.("r4")} busy={busy} err={err}/>;
  }
  if(reqAction&&["no_task","rejected"].includes(reqDetail.state)&&!run){
    return <GateNotice title="没有定位到这次执行请求的目标" actions={
      <><button type="button" className="lv-btn primary lv-btn-lg" onClick={()=>onSwitchTab?.("r4")}>前往研究项目</button>
        <button type="button" className="lv-btn lv-btn-lg" onClick={()=>{resetForTarget("","", "");setReqDetail(null);}}>返回实时研究</button></>
    }>
      <p>原请求别名“{reqDetail.requested_alias||"未提供"}”没有匹配到可执行任务。错误别名不会被静默映射到其他研究；请核对别名，或先批准一条等待触发的虚构试验。</p>
    </GateNotice>;
  }
  if(reqAction&&["expired","cancelled","invalidated","superseded"].includes(reqDetail.state)&&!run){
    return <GateNotice title={STAY_NOTICE_TITLE[reqDetail.state]||"本次执行请求已失效"} actions={
      <button type="button" className="lv-btn primary lv-btn-lg" onClick={()=>{resetForTarget("","", "");setReqDetail(null);}}>返回实时研究</button>
    }>
      <p>{reqDetail.state==="superseded"?"原请求没有在可信窗口确认；之后的新配对不会接收旧命令，因此未触发。":reqDetail.state==="cancelled"?"本次执行请求已取消，未触发。":reqDetail.state==="expired"?"本次执行请求超过等待期限，未触发。":"执行请求绑定的配对已撤销或被替换，旧命令未触发并将作废。"}</p>
    </GateNotice>;
  }
  if(reqAction&&reqDetail.state==="awaiting_window"&&!run){
    return <GateNotice title="正在定位本次研究的监看视图" actions={<button type="button" className="lv-btn lv-btn-lg" onClick={()=>setProbeTick(v=>v+1)}>重新确认</button>}>
      <p>已获得本次请求的授权。正在等待对应任务加载完成，并确认当前监看窗口可见且聚焦；确认通过后会自动继续原研究，无需再次下令。</p>
      {err&&<div role="alert" className="lv-err-box">{err}</div>}
    </GateNotice>;
  }

  if(needsSelection||isEmpty){
    const cands=pickerOpen?allRuns:(snap?.candidates||allRuns);
    const notice=reqAction&&["expired","cancelled","invalidated","superseded"].includes(reqDetail.state)&&!run;
    return <div className="lv lv-gate-wrap">
      <section className="lv-gate lv-gate-notice">
        <h1 className="lv-gate-title">{notice?(STAY_NOTICE_TITLE[reqDetail.state]||"本次执行请求已失效"):needsSelection?"请选择要监看的研究试验":"暂无可监看的研究试验"}</h1>
        <p className="lv-gate-lead">{notice?"旧请求未触发。可重新发起请求或选择已有任务查看；查看不会触发执行。":needsSelection?"检测到多条研究试验。为避免误触，请明确选择一条进入监看；不会自动运行最近一条。":"请先在研究项目中批准一条虚构面板试验，再回到这里实时跟随。"}</p>
        {cands.length>0&&<div className="lv-choices lv-picker">
          {cands.map(c=><button key={c.id} type="button" role="radio" aria-checked={false} className="lv-choice" onClick={()=>pickRun(c.id,c.pairing?.alias||"")}>
            <span className="lv-choice-dot" aria-hidden="true"/>
            <span className="lv-choice-copy">
              <strong>{c.child_id} · {c.pairing?.alias||shortId(c.id)||"研究试验"}</strong>
              <small>{ORIGIN_ZH[c.evidence_origin]||"虚构练习 · 非真实研究"} · {PHASE_ZH[c.phase]||stateLabel(c.phase)}</small>
            </span>
          </button>)}
        </div>}
        <div className="lv-gate-actions">
          <button type="button" className="lv-btn primary lv-btn-lg" onClick={()=>onSwitchTab?.("r4")}>前往研究项目</button>
          <button type="button" className="lv-btn lv-btn-lg" onClick={()=>setProbeTick(v=>v+1)}>刷新</button>
        </div>
      </section>
    </div>;
  }

  const executionStart=run?.execution_started_at||run?.delegate_trigger?.at||null;
  const executionEnd=run?.execution_ended_at||run?.updated_at||null;
  const waitingMs=run?Math.max(0,(parseTime(executionStart)??Date.now())-(parseTime(run.created_at)??Date.now())):0;
  const hasStarted=!!executionStart||!!run?.delegate_trigger;
  const privacyDenied=privacy.state==="denied";
  const privacyMasked=privacy.state!=="allowed";
  const requestNotice=reqAction&&["invalidated","superseded","expired","cancelled"].includes(reqDetail.state)?(STAY_NOTICE_TITLE[reqDetail.state]||"本次执行请求已失效"):"";
  const requestUnknown=reqAction&&reqDetail?.state==="receipt_unknown";
  const requestRejected=reqAction&&reqDetail?.state==="failed"&&reqDetail?.receipt_status==="rejected";
  const requestTerminalFailure=reqAction&&reqDetail?.state==="failed"&&reqDetail?.receipt_status!=="rejected";
  const requestTrackingLost=reqAction&&reqDetail?.state==="triggered"&&reqDetail?.tracking_state==="interrupted";

  const titleText=snap?.plan_summary?.project_title||snap?.plan_summary?.dataset_name||run?.child_id||"实时研究";
  const originText=run?(ORIGIN_ZH[run.evidence_origin]||"虚构练习 · 非真实研究"):"虚构练习 · 非真实研究";
  const toneByPhase=access.grant&&run&&!snap?.is_terminal?"bad":requestUnknown||requestRejected?"warn":(run?(privacyMasked?"warn":run.paused||pausePending||run.phase==="awaiting_delegate"||run.phase==="needs_reconcile"?"warn":
    ["failed","quarantined","revoked","expired","cancelled","stopped_drift"].includes(run.phase)?"bad":
    ["complete","complete_with_warnings"].includes(run.phase)?"done":"active"):"idle");

  function headlineText(){
    if(!run)return "";
    if(privacyMasked){
      if(privacyDenied)return "当前不允许展示这项研究的结果";
      return offline?"连接中断，结果已隐藏":"正在等待确认读取权限";
    }
    if(locked)return access.lock;
    if(replayIdx!==null)return `回放已归档的真实事件 ${Math.min(replayIdx,fullTimeline.length)} / ${fullTimeline.length}`;
    if(requestUnknown)return "正在核对执行状态 · 请先核对原任务";
    if(requestRejected)return "本次请求未获放行，未触发研究";
    if(requestTerminalFailure)return "研究已结束但未形成通过的结果";
    if(run.phase==="needs_reconcile")return "暂不继续计算，等待核对执行回执";
    if(!snap.is_terminal&&access.lock)return access.lock;
    if(pausePending)return "正在暂停，等待当前步骤响应";
    if(run.paused&&!snap.is_terminal)return "已暂停 · 等待你继续";
    if(run.phase==="awaiting_delegate"){
      if(reqAction&&reqDetail.state==="awaiting_window")return "已授权 · 等待窗口就绪";
      if(reqAction&&reqDetail.state==="triggering")return "正在提交执行请求";
      if(reqAction&&reqDetail.state==="triggered")return "已触发 · 等待调度";
      if(reqAction&&reqDetail.state==="awaiting_owner_confirm")return "待授权";
      return snap?.pairing?.state==="active"?"仅观察 · 等待执行请求":"等待客户端配对";
    }

    if(["complete","complete_with_warnings"].includes(run.phase)){
      if(snap?.result?.three_way_match===true)return `三路核验一致 · ${snap?.review_record?.label||"尚无人工复核记录"}`;
      if(snap?.result)return "核验未通过 · 结果不展示";
      return "已完成 · 尚无核验结果";
    }
    if(run.phase==="quarantined")return snap?.result?.three_way_match===false?"三路核验未通过 · 结果已隔离":"结果已隔离 · 未展示估计值";
    if(["failed","cancelled","revoked","expired","stopped_drift"].includes(run.phase))return `已结束 · ${PHASE_ZH[run.phase]||"未完成"}`;
    if(run.phase==="active"){
      const st=byKey.stata_main,py=byKey.python_check;
      const realBranches=[st,py].filter(n=>n?.has_real_record);
      const runningBranches=realBranches.filter(n=>n.state==="running");
      if(runningBranches.length===2)return "Stata 与 Python 正在并行计算";
      if(runningBranches.length===1)return `${runningBranches[0].label} 正在计算`;
      const ref=byKey.stata_ref,tw=byKey.three_way_verify,arc=byKey.archive,sched=byKey.argoism_scheduler;
      if(ref?.state==="running")return "独立 Stata 参考正在计算";
      if(tw?.state==="running")return "正在核对三路结果";
      if(arc?.state==="running")return "正在归档研究证据";
      if(sched?.state==="running")return realBranches.length?"正在协调双引擎计算":"正在调度双引擎计算";
    }
    return "执行中，等待下一步记录";
  }
  const headline=headlineText();

  function flowMeta(){
    if(!run)return "";
    if(requestUnknown)return "状态待核实";
    if(locked||run.phase==="awaiting_delegate")return "";
    if(snap?.is_terminal)return `用时 ${fmtDur(executionStart||run.created_at,executionEnd||run.updated_at,nowMs)}`;
    return `已运行 ${fmtDur(hasStarted?executionStart:run.created_at,null,nowMs)}`;
  }

  const disclosureLabel=DISCLOSURE_ZH[run?.disclosure_state]||"读取权限待确认";

  // determine the visible context target
  const effectiveKey=(requestUnknown&&(autoFollow||!selectedKey||selectedKey===RECEIPT_UNKNOWN_KEY))?RECEIPT_UNKNOWN_KEY:
    (autoFollow&&access.pending?activeFocusKey:(selectedKey&&selectedKey!==RECEIPT_UNKNOWN_KEY)?selectedKey:activeFocusKey);
  const selectedNode=allowed&&effectiveKey&&byKey[effectiveKey]?byKey[effectiveKey]:null;
  const clientNode=byKey.antigravity_request;
  const mcpNode=byKey.mcp_delegate;
  let requestGroupState="waiting";
  if(mcpNode?.state==="failed"||mcpNode?.state==="revoked"||clientNode?.state==="failed")requestGroupState="failed";
  else if(mcpNode?.state==="done"||(clientNode?.state==="done"&&!mcpNode))requestGroupState="done";
  else if(mcpNode?.state==="running")requestGroupState="running";
  else if(mcpNode?.state==="ready")requestGroupState="ready";
  else if(mcpNode?.state==="waiting_approval")requestGroupState="waiting_approval";
  else if(clientNode?.state==="running")requestGroupState="running";
  else requestGroupState=clientNode?.state||"waiting";
  if(requestUnknown)requestGroupState="receipt_unknown";
  const requestGroupTone=requestGroupState==="done"?"done":requestGroupState==="running"?"active":requestGroupState==="ready"?"active":requestGroupState==="waiting_approval"||requestGroupState==="receipt_unknown"?"warn":requestGroupState==="failed"?"bad":"idle";

  const realBranches=[byKey.stata_main,byKey.python_check].filter(n=>n?.has_real_record);
  const anyRealBranch=realBranches.length>0;
  const branchStateShort=b=>b.state==="running"?"计算中":b.state==="done"?"已完成":b.state==="paused"?"已暂停":b.state==="failed"?"未完成":"待开始";

  const onControl=(a)=>{if(a==="revoke"){setMenuOpen(false);setConfirmAction("revoke");return;}doControl(a);};
  const hasMoreActions=allRuns.length>1||(snap?.pairing?.state==="active")||(run&&["active","awaiting_delegate"].includes(run.phase))||(allowed&&snap?.is_terminal&&fullTimeline.length>0);

  const headActions=[];
  if(run?.phase==="active"&&!run.paused&&!privacyMasked&&!access.human&&!locked&&!access.grant){
    headActions.push(<button key="pause" type="button" className="lv-btn" disabled={busy||pausePending} onClick={()=>doControl("pause")} aria-busy={pausePending||undefined}>
      <Glyph name="pause" size={17}/>{pausePending?"暂停中…":"暂停"}
    </button>);
  }
  if(run?.phase==="active"&&run.paused&&!privacyMasked&&!access.lock&&!requestUnknown&&!pausePending){
    headActions.push(<button key="resume" type="button" className="lv-btn primary" disabled={busy} onClick={()=>doControl("resume")}>
      <Glyph name="play" size={16}/>继续
    </button>);
  }

  const moreItems=[];
  if(allRuns.length>1)moreItems.push(<button key="switch" type="button" role="menuitem" className="lv-menu-item" onClick={()=>{setMenuOpen(false);setPickerOpen(true);}}>切换任务</button>);
  if(allowed&&snap?.is_terminal&&fullTimeline.length>0)moreItems.push(
    replayIdx===null
      ?<button key="replay" type="button" role="menuitem" className="lv-menu-item" onClick={()=>{setMenuOpen(false);startReplay();}}><Glyph name="play" size={16}/>回放记录</button>
      :<button key="replay" type="button" role="menuitem" className="lv-menu-item" onClick={()=>{setMenuOpen(false);stopReplay();}}><Glyph name="close" size={15}/>退出回放</button>);
  if(privacyMasked!==undefined)moreItems.push(<button key="project" type="button" role="menuitem" className="lv-menu-item" onClick={()=>{setMenuOpen(false);onSwitchTab?.("r4");}}>打开研究项目</button>);
  const riskyItems=[];
  if(snap?.pairing?.state==="active")riskyItems.push(<button key="unpair" type="button" role="menuitem" className="lv-menu-item is-danger" onClick={()=>{setMenuOpen(false);setConfirmAction("unpair");}}><Glyph name="undo" size={16}/>撤销联动…</button>);
  if(run&&["active","awaiting_delegate"].includes(run.phase))riskyItems.push(<button key="revoke" type="button" role="menuitem" className="lv-menu-item is-danger" onClick={()=>{setMenuOpen(false);setConfirmAction("revoke");}}><Glyph name="undo" size={16}/>撤销本次试验…</button>);

  const showFeed=allowed;

  return <div className="lv" aria-label="实时研究" ref={panelRef} data-latency-ms={latencyMs??""} data-privacy-state={privacy.state} data-offline={offline?"true":"false"}>
    <header className="lv-head">
      <div className="lv-heading">
        <h1 className="lv-title" title={titleText}><ExpandText text={titleText} limit={36}/></h1>
        <div className="lv-meta">
          {run&&<span className={`lv-origin ${run.evidence_origin==="real_public_a0"?"is-real":"is-synthetic"}`}>{originText}</span>}
          {run&&<><span className="lv-dotsep" aria-hidden="true">·</span><span className="lv-snapshot">数据快照 {snap?.plan_summary?.snapshot_version!=null?"V"+snap.plan_summary.snapshot_version:shortId(snap?.plan_summary?.snapshot_id||"—")}</span></>}
          {headline&&<><span className="lv-dotsep" aria-hidden="true">·</span><span className={`lv-headline is-${toneByPhase}`} role="status" aria-live="polite">{headline}</span></>}
        </div>
      </div>
      <div className="lv-head-tools">
        {run&&<span className={`lv-net ${offline?"is-off":"is-on"}`}><i aria-hidden="true"/>{offline?`离线 · 上次 ${fmtClock(lastSyncAt)}`:"本机在线"}</span>}
        {headActions}
        {run&&<div className="lv-more">
          <button ref={menuBtnRef} type="button" className="lv-btn lv-btn-icon" aria-haspopup="menu" aria-expanded={menuOpen} aria-label="更多操作" title="更多操作"
            onClick={()=>setMenuOpen(v=>!v)} onKeyDown={e=>{
              if(e.key==="ArrowDown"){e.preventDefault();if(!menuOpen)setMenuOpen(true);requestAnimationFrame(()=>menuRef.current?.querySelector('[role="menuitem"]')?.focus());}
            }}>
            <Glyph name="more" size={18}/><span className="lv-more-label">更多</span><Glyph name="chevron" size={14}/>
          </button>
          {menuOpen&&<div className="lv-menu" role="menu" aria-label="更多操作" ref={menuRef}
            onKeyDown={e=>{
              if(e.key==="Escape"){e.preventDefault();setMenuOpen(false);menuBtnRef.current?.focus();return;}
              if(e.key==="ArrowDown"||e.key==="ArrowUp"){
                const items=[...e.currentTarget.querySelectorAll('[role="menuitem"]')];
                const i=items.indexOf(document.activeElement);
                e.preventDefault();
                const next=items[(i+(e.key==="ArrowDown"?1:-1)+items.length)%items.length];
                next?.focus();
              }
            }}>
            {moreItems}
            {moreItems.length>0&&riskyItems.length>0&&<span className="lv-menu-sep" role="separator"/>}
            {riskyItems}
          </div>}
        </div>}
      </div>
    </header>

    {err&&<div role="alert" className="lv-banner bad"><span>{err}</span><button type="button" className="lv-btn lv-btn-sm" onClick={()=>setErr("")}>关闭</button></div>}
    {requestUnknown&&<div role="status" className="lv-banner">
      <span><b>正在核对执行状态</b> · 尚未确认本次请求的执行回执。请核对原任务；不会自动重试，也不会重复授权。</span>
      <button type="button" className="lv-btn lv-btn-sm" onClick={()=>onSwitchTab?.("r4")}>核对原任务</button>
    </div>}
    {requestRejected&&<div role="alert" className="lv-banner bad">
      <span>本次执行请求在提交前未获放行，未触发研究，也不会自动重试。</span>
      <button type="button" className="lv-btn lv-btn-sm" onClick={()=>onSwitchTab?.("r4")}>核对原任务</button>
    </div>}
    {requestTerminalFailure&&<div role="alert" className="lv-banner bad"><span>研究已结束但未形成通过的结果，执行请求已到终态；不会自动重试。</span></div>}
    {requestTrackingLost&&<div role="status" className="lv-banner"><span>执行回执已确认；后台状态跟踪曾中断。当前进度以服务端快照为准，不会重复触发。</span></div>}
    {requestNotice&&<div role="status" className="lv-banner bad"><span>{requestNotice}：旧请求未触发，不会转交给新配对。</span></div>}
    {delivery&&<p role="status">{delivery}</p>}
    {allowed&&!snap?.is_terminal&&access.grant&&<div className="lv-collab-strip">
      <span>保留现有证据，暂停后续计算</span>
      <button className="lv-btn" onClick={()=>setProbeTick(v=>v+1)}>刷新授权</button>
    </div>}

    {confirmAction&&<div className="lv-confirm" role="alertdialog" aria-label={confirmAction==="revoke"?"确认撤销本次试验":"确认撤销本机客户端联动授权"}>
      <div className="lv-confirm-copy">
        <strong>{confirmAction==="revoke"?"撤销本次试验？":"撤销本机客户端联动授权？"}</strong>
        <p>{confirmAction==="revoke"
          ?"撤销会停止后续步骤并结束这次试验。已产生的证据仍会保留用于核对，但这次试验不能再继续，也不会自动重新执行。"
          :"撤销后，本机受托客户端不能再用这次联动触发或读取试验，尚未开始的执行请求会同时作废。已开始的研究不会因此取消，你已获准查看的结果仍会保留。"}</p>
      </div>
      <div className="lv-confirm-actions">
        <button ref={cancelConfirmRef} type="button" className="lv-btn" disabled={busy} onClick={()=>{setConfirmAction(null);menuBtnRef.current?.focus();}}>{confirmAction==="revoke"?"保留试验":"暂不撤销"}</button>
        <button type="button" className="lv-btn danger" disabled={busy} onClick={()=>runConfirm()}>{busy?(confirmAction==="revoke"?"正在撤销…":"正在撤销联动…"):(confirmAction==="revoke"?"确认撤销试验":"确认撤销联动")}</button>
      </div>
    </div>}

    {run&&!locked&&!access.grant&&!privacyMasked&&run.phase==="awaiting_delegate"&&!(snap?.pairing?.state==="active"&&snap?.pairing?.allow_execute)&&!reqAction&&(
      <section className="lv-approve" aria-label="等待你批准">
        <div className="lv-approve-copy">
          <h2>{snap?.pairing?.state==="re_pair_required"?"服务重启后需要重新授权":"等待你授权本机客户端"}</h2>
          <p>本机受托客户端尚未获准触发这次试验。授权只针对这一条已批准试验，受托令牌只保存在服务内存，不开放对外发送的汇总。</p>
        </div>
        <div className="lv-approve-form">
          <label className="lv-approve-field"><span>任务别名</span>
            <input type="text" aria-label="任务别名" value={pairAlias} onChange={e=>setPairAlias(e.target.value)} placeholder="demo-pilot" spellCheck="false" autoComplete="off"/>
          </label>
          <label className="lv-check"><input type="checkbox" checked={pairAllowExec} onChange={e=>setPairAllowExec(e.target.checked)}/><span>允许本机受托客户端触发本次试验一次</span></label>
          <button type="button" className="lv-btn primary lv-btn-lg" disabled={busy} onClick={doPair}>授权联动</button>
        </div>
      </section>
    )}

    {privacyMasked
      ?<div className="lv-lock" role="status" aria-live="assertive">
        <span className="lv-lock-icon"><Glyph name="lock" size={22}/></span>
        <div>
          <h2>{privacyDenied?"结果展示权限已失效":"暂时无法确认当前读取权"}</h2>
          <p>{privacyDenied
            ?"当前任务的数值结果、执行详情、图表、回放与事件缓存已清空。恢复权限后，只从新的授权响应重新加载。"
            :"离线或读取权限无法确认时，数值已隐藏，也不再标记在线。恢复后将从新的授权响应重新加载。"}</p>
          {privacyDenied&&<p className="lv-lock-meta">{disclosureLabel}{run?.evidence_retained?" · 历史证据已保留":" · 尚无历史证据"}</p>}
        </div>
      </div>
      :<div className={`lv-body${allowed?"":" is-loading"}`}>
        <section className="lv-flow" aria-label="研究进程">
          <div className="lv-flow-head">
            <h2>研究进程</h2>
            <span className="lv-flow-meta">{flowMeta()}</span>{switcher}
          </div>
          <LiveMap view={view}>
            <FlowStep dataKey={REQUEST_GROUP_KEY} node={{state:requestGroupState}} title={locked?"此前请求":NODE_SHORT.request}
              stateTone={locked?"idle":requestGroupTone} stateText={locked?"已锁定":!snap.is_terminal&&access.grant?"授权受阻":run?.phase==="awaiting_delegate"&&!privacyMasked?(reqDetail?.state==="awaiting_window"?"已授权":reqAction?"待确认":"仅观察"):groupLabel(requestGroupState)}
              selected={effectiveKey===REQUEST_GROUP_KEY} focused={activeFocusKey===REQUEST_GROUP_KEY} onSelect={handleSelectNode}/>
            <FlowStep dataKey="argoism_scheduler" node={byKey.argoism_scheduler} stateText={locked?"已锁定":!snap?.is_terminal&&access.grant?"授权受阻":access.pending?"待答复":access.human?"已暂停":undefined} selected={effectiveKey==="argoism_scheduler"} focused={activeFocusKey==="argoism_scheduler"} onSelect={handleSelectNode}/>
            {anyRealBranch
              ?<div className="lv-branches" aria-label={realBranches.length===2?"并行计算分支":"计算分支"}>
                {realBranches.length===2&&<span className="lv-branches-tag">并行计算</span>}
                {realBranches.length===2&&<Junction/>}<div className="lv-branches-grid">
                  {realBranches.map(n=><FlowStep key={n.key} dataKey={n.key} node={n} title={n.label}
                    stateText={locked?"此前记录":branchStateShort(n)}
                    selected={effectiveKey===n.key} focused={activeFocusKey===n.key} onSelect={handleSelectNode} variant="is-branch"/>)}
                </div>{realBranches.length===2&&<Junction join/>}
              </div>
              :<div className="lv-branch-wait" role="status" data-awaiting-branches="true">
                <span className="lv-branch-wait-dot" aria-hidden="true"/>
                <span><strong>{locked?"已锁定":"等待分支记录"}</strong><small>暂无 Stata / Python 独立记录</small></span>
              </div>}
            <FlowStep dataKey="stata_ref" stateText={locked?"此前记录":undefined} node={byKey.stata_ref} selected={effectiveKey==="stata_ref"} focused={activeFocusKey==="stata_ref"} onSelect={handleSelectNode}/>
            <FlowStep dataKey="three_way_verify" stateText={locked?"此前记录":undefined} node={byKey.three_way_verify} selected={effectiveKey==="three_way_verify"} focused={activeFocusKey==="three_way_verify"} onSelect={handleSelectNode}/>
            <FlowStep dataKey="archive" stateText={locked?"此前记录":undefined} node={byKey.archive} selected={effectiveKey==="archive"} focused={activeFocusKey==="archive"} onSelect={handleSelectNode}/>
          </LiveMap>
          {!autoFollow&&<div className="lv-follow-note"><span>已暂停跟随</span><button type="button" className="lv-link" onClick={returnToCurrent}>回到当前</button></div>}
        </section>

        <section className="lv-context" aria-label="上下文详情" ref={contextRef}>
          {allowed&&snap?.collab?.pending_question&&(
            <DecisionCard question={snap.collab.pending_question}
              nodeLabel={byKey[snap.collab.pending_question.node_key]?.label||"当前任务"}
              busy={busy}
              deferred={!!access.pending.deferred_at&&expandedQuestion!==access.pending.id}
              onExpand={()=>expandQuestion(access.pending.id)}
              onDefer={doDeferQuestion}
              onReply={doReplyQuestion}/>
          )}
          {effectiveKey===RESULT_KEY&&<ResultView snap={snap} run={run} busy={busy} onRecordReview={doRecordReview}/>}
          {effectiveKey===RECONCILE_KEY&&<ReconcileView busy={busy} onReconcile={()=>doControl("reconcile")} onProject={()=>onSwitchTab?.("r4")}/>}
          {effectiveKey===RECEIPT_UNKNOWN_KEY&&<ReceiptUnknownView onProject={()=>onSwitchTab?.("r4")}/>}
          {effectiveKey===REQUEST_GROUP_KEY&&!access.pending&&<RequestGroupDetail locked={locked} clientNode={clientNode} mcpNode={mcpNode} groupState={requestGroupState} groupTone={requestGroupTone}/>}
          {selectedNode&&(!access.pending||!autoFollow)&&<NodeDetail key={effectiveKey} locked={locked} node={selectedNode} nowMs={nowMs}/>}
          {allowed&&!snap.is_terminal&&access.human&&!locked&&<section className="lv-decision-card">
            <h3>人工接手</h3>
            <p>{access.canReturn?"交回后从未完成的步骤继续。" :access.lock||"暂时无法确认执行状态"}</p>
            <button className="lv-btn primary" disabled={busy||!access.canReturn||requestUnknown||pausePending} onClick={doReturnToAgent}>交回 Agent 继续</button>
          </section>}
          {allowed&&!access.pending&&!locked&&visibleTimeline.length>0&&<p className="lv-recent">
            最近事件 · <time>{fmtClock(visibleTimeline.at(-1).at)}</time>　{visibleTimeline.at(-1).msg}
          </p>}
          {allowed&&run&&<CollabInlinePanel key={run.id+effectiveKey} run={run}
            nodeKey={selectedNode?.key||(effectiveKey===REQUEST_GROUP_KEY?"mcp_delegate":"argoism_scheduler")}
            nodeLabel={selectedNode?.label||(effectiveKey===RESULT_KEY?"核心结果":"当前任务")}
            collab={snap?.collab} isTerminal={!!snap?.is_terminal} busy={busy}
            onSend={doSendCollab} restricted={!!access.grant||!!snap.collab?.state?.revision_locked||!autoFollow||requestUnknown}/>}
          {!access.pending&&!snap?.is_terminal&&visibleTimeline.length>0&&<p className="lv-muted">最近事件 · <ExpandText text={visibleTimeline.at(-1).msg} limit={52}/></p>}
          {allowed&&snap?.collab&&<details className="lv-details"><summary>协作与核验依据</summary>
            <p>{VERIFY_ZH[snap.collab.state?.verification_status]?.text||"尚无样本核验记录"}</p>
            <p>{snap.collab.gate_blocker?.message}</p>
            <p>计算授权 · {{current:"有效",expired:"过期",revoked:"撤销"}[snap.collab.state?.compute_state]||"待核实"}</p>
          </details>}
          <TechnicalDetails snap={snap} run={run} latencyMs={latencyMs} lastSyncAt={lastSyncAt} waitingMs={waitingMs}/>
        </section>
      </div>}

    {showFeed&&<section className="lv-feed" aria-label="操作记录">
      <div className="lv-feed-head">
        <button type="button" className="lv-feed-toggle" aria-expanded={feedOpen} aria-controls="lv-feed-list" onClick={()=>setFeedOpen(v=>!v)}>
          <Glyph name="chevron" size={16}/><span>操作记录</span><span className="lv-feed-count">{visibleTimeline.length} 条</span>
          {replayIdx!==null&&<span className="lv-replay-badge">回放 · {Math.min(replayIdx,fullTimeline.length)}/{fullTimeline.length}</span>}
        </button>
        <div className="lv-feed-tools">
          {snap?.is_terminal&&fullTimeline.length>0&&(replayIdx===null
            ?<button type="button" className="lv-btn lv-btn-sm" onClick={startReplay}><Glyph name="play" size={14}/>回放记录</button>
            :<button type="button" className="lv-btn lv-btn-sm" onClick={stopReplay}><Glyph name="close" size={14}/>退出回放</button>)}
          <span className="lv-feed-hint">{snap?.is_terminal?"已同步至终态":"随事件更新"}</span>
        </div>
      </div>
      {feedOpen&&<div id="lv-feed-list" className="lv-feed-list" role="log" aria-label="操作记录列表">
        {!visibleTimeline.length
          ?<div className="lv-ev lv-ev-empty">暂无操作事件</div>
          :visibleTimeline.map(ev=><div className="lv-ev" key={ev.id}>
            <time>{fmtClock(ev.at)}</time>
            <span className="lv-ev-actor">{ev.actor}</span>
            <span className="lv-ev-msg">{ev.msg}</span>
            <span className="lv-ev-tag">{ev.tag}</span>
          </div>)}
      </div>}
    </section>}
  </div>;
}

const STAY_NOTICE_TITLE={
  expired:"本次执行请求已过期",cancelled:"本次执行请求已取消",
  invalidated:"本次执行请求已失效",superseded:"原执行请求已作废",
};
