import React,{useEffect,useMemo,useState} from "react";
import "./r5.css";
import {EvidenceCheck} from "./Verification64.jsx";

const ALLOWED_13_FALLBACK=[
  "code","year","TFP_LP","ln数字化转型","size","lage","cflow","qycs","dual","employ","bods","idr","MARKET",
];
const PHASE_LABEL={
  awaiting_delegate:"待受托触发",active:"执行中",complete:"已核验一致",
  complete_with_warnings:"含提醒完成",failed:"失败",quarantined:"已隔离",
  cancelled:"已取消",revoked:"已撤销",expired:"已过期",
  needs_reconcile:"待对账",stopped_drift:"摘要漂移已停",
};
const PHASE_CLS={
  complete:"ok",complete_with_warnings:"warn",active:"run",awaiting_delegate:"run",
  failed:"bad",quarantined:"bad",expired:"bad",stopped_drift:"bad",
  cancelled:"warn",revoked:"warn",needs_reconcile:"warn",
};
const DISCLOSURE_LABEL={
  authorized:"本机允许展示",
  owner_display_disabled:"本机展示未授权",
  run_revoked:"试验已撤销",
  admission_revoked:"准入已撤销",
  admission_expired:"准入已过期",
  restore_regrant_required:"恢复后需重新授权",
  admission_blocked:"准入校验阻断",
  test_admission_forbidden:"测试准入不可用于生产",
};
const NODE_CLS={done:"done",running:"running",failed:"failed"};
const NODE_TXT={waiting:"待执行",running:"运行中",done:"完成",failed:"失败",skipped:"跳过"};
const ESTIMANDS=["ln数字化转型","size","lage","cflow","qycs","dual","employ","bods","idr","MARKET"];

const short=v=>v?`${String(v).slice(0,12)}…`:"—";
const fmtBytes=b=>{
  if(b==null||!Number.isFinite(Number(b)))return "—";
  const n=Number(b);
  if(n>=1024*1024)return `${(n/(1024*1024)).toFixed(2)} MB`;
  if(n>=1024)return `${(n/1024).toFixed(1)} KB`;
  return `${n} B`;
};
const fmt=(v,d=4)=>{
  if(v==null||!Number.isFinite(Number(v)))return "—";
  const n=Number(v);
  if(Math.abs(n)>=1000||(Math.abs(n)>0&&Math.abs(n)<1e-4))return n.toExponential(3);
  return Number(n.toFixed(d)).toString();
};
const NODE_ORDER=["preflight_recheck","r3_execute","independent_ref","three_way_verify","memo_archive"];
const ROLE_ZH={rule:"规则校验",r3_engine:"R3→R2 双引擎",reference:"独立参考",archive:"归档封存"};
const originMeta=(kind,origin,hasAdm,hasRun)=>{
  if(hasRun){
    if(origin==="real_public_a0")return {label:"真实公开 A0 · 已定向准入",cls:"real"};
    if(origin==="synthetic_policy_test")return {label:"测试策略替身 · 非真实 D02",cls:"closed"};
    return {label:"虚构练习 · 非真实 D02",cls:"synth"};
  }
  if(kind==="real_public_a0")return hasAdm?{label:"真实公开 A0 · 已选准入",cls:"real"}:{label:"真实公开 A0 · 待准入",cls:"closed"};
  return {label:"虚构练习 · 非真实 D02",cls:"synth"};
};

function IdentityTable({identities,asset,sample,pf}){
  const src=identities?.source||{sha256:asset?.file_sha256,bytes:asset?.source_bytes,columns:asset?.source_columns??pf?.source_columns,rows:pf?.rows};
  const snap=identities?.snapshot||{snapshot_id:asset?.snapshot_id,manifest_hash:asset?.manifest_hash,dictionary_hash:asset?.dictionary_hash};
  const proj=identities?.projection||{sha256:asset?.projection_sha256||asset?.view_hash,bytes:asset?.projection_bytes,columns_count:asset?.projection_columns||13,rows:pf?.rows};
  const keySha=sample?.ascii_lf_key_sha256||pf?.reference_key_sha256;
  return <div className="r5-id-grid" aria-label="四层数据身份摘要">
    <div className="r5-id-item">
      <small>1. 源文件（不可变原件）</small>
      <b title={src?.sha256||""}>{short(src?.sha256)}</b>
      <span>{src?.columns??"—"} 列 · {fmtBytes(src?.bytes)} · {src?.rows!=null?`${src.rows.toLocaleString()} 行`:"—"}</span>
    </div>
    <div className="r5-id-item">
      <small>2. 快照 / 数据字典</small>
      <b title={snap?.snapshot_id||""}>{short(snap?.snapshot_id)}</b>
      <span title={`manifest ${snap?.manifest_hash||""} / dict ${snap?.dictionary_hash||""}`}>字典 {short(snap?.dictionary_hash)}</span>
    </div>
    <div className="r5-id-item">
      <small>3. 授权计算投影（有序）</small>
      <b title={proj?.sha256||""}>{short(proj?.sha256)}</b>
      <span>{proj?.columns_count??(Array.isArray(proj?.columns)?proj.columns.length:13)} 列 · {fmtBytes(proj?.bytes)}</span>
    </div>
    <div className="r5-id-item">
      <small>4. 最终估计样本键摘要</small>
      <b title={keySha||""}>{short(keySha)}</b>
      <span>N={sample?.N??pf?.N??"—"} · G={sample?.G??pf?.G??"—"} · df={sample?.df??pf?.df??"—"}</span>
    </div>
  </div>;
}

function AttritionChart({pf,sample}){
  const raw=pf?.rows||0;
  const miss=pf?.missing_union??0;
  const comp=sample?.complete??pf?.complete??0;
  const rounds=sample?.rounds??pf?.singleton_losses??[];
  const singDrop=rounds.reduce((a,b)=>a+(b||0),0);
  const fin=sample?.N??pf?.N??0;
  const maxV=Math.max(1,raw);
  const srcCols=pf?.source_columns??pf?.columns??"—";
  const bars=[
    {label:"原始样本",val:raw,color:"#94a3b8",sub:`${raw.toLocaleString()} 行 × ${srcCols} 列`},
    {label:"缺失并集",val:miss,color:"#d97706",sub:`−${miss.toLocaleString()}`},
    {label:"完整观测",val:comp,color:"#4f7df3",sub:`${comp.toLocaleString()} 行`},
    {label:`单例 (${rounds.length} 轮)`,val:singDrop,color:"#dc2626",sub:rounds.length?`−[${rounds.join(",")}]`:"0"},
    {label:"最终 N",val:fin,color:"#166553",sub:`${fin.toLocaleString()} 行 · G=${sample?.G??pf?.G??"—"}`},
  ];
  const W=376,H=146,left=86,barW=W-left-137;
  return <div className="r5-chart-card">
    <h3>样本流失</h3>
    <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label="样本流失图">
      {bars.map((b,i)=>{
        const y=10+i*27;
        const w=Math.max(b.val>0?4:0,Math.round((b.val/maxV)*barW));
        return <g key={b.label}>
          <text x={left-8} y={y+12} textAnchor="end" fontSize="10.5" fill="#475467">{b.label}</text>
          <rect x={left} y={y+2} width={barW} height={13} rx={4} fill="#f2f4f7"/>
          <rect x={left} y={y+2} width={w} height={13} rx={4} fill={b.color}/>
          <text x={left+barW+7} y={y+12} fontSize="10" fill="#1e293b">{b.sub}</text>
        </g>;
      })}
    </svg>
  </div>;
}

function ForestPlot({matrix}){
  const items=useMemo(()=>{
    const map={};
    (matrix||[]).forEach(r=>{
      if(!map[r.variable])map[r.variable]={variable:r.variable};
      map[r.variable][r.metric]=r.stata;
    });
    return ESTIMANDS.map(v=>map[v]).filter(x=>x&&Number.isFinite(x.b)&&Number.isFinite(x.lower)&&Number.isFinite(x.upper));
  },[matrix]);
  if(!items.length)return null;
  let mn=0,mx=0;
  items.forEach(d=>{mn=Math.min(mn,d.lower);mx=Math.max(mx,d.upper);});
  const pad=(mx-mn||1)*0.12;
  mn-=pad;mx+=pad;
  const W=370,left=90,right=14,rowH=18,top=14,H=top+items.length*rowH+24;
  const toX=v=>left+((v-mn)/(mx-mn||1))*(W-left-right);
  const zx=toX(0);
  return <div className="r5-chart-card">
    <h3>系数与 95% 聚类置信区间（Stata 主估计）</h3>
    <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label="系数置信区间森林图">
      <line x1={zx} x2={zx} y1={top-4} y2={H-20} stroke="#94a3b8" strokeDasharray="3 3" strokeWidth="1"/>
      {items.map((d,i)=>{
        const y=top+i*rowH+rowH/2;
        const isCore=d.variable==="ln数字化转型";
        const col=isCore?"#48647c":"#475467";
        return <g key={d.variable}>
          <text x={left-7} y={y+3.5} textAnchor="end" fontSize={isCore?"10.5":"9.8"} fontWeight={isCore?"650":"400"} fill={isCore?"#1e40af":"#475467"}>{d.variable}</text>
          <line x1={toX(d.lower)} x2={toX(d.upper)} y1={y} y2={y} stroke={col} strokeWidth={isCore?"2.6":"1.6"} strokeLinecap="round"/>
          <circle cx={toX(d.b)} cy={y} r={isCore?4:2.8} fill={col}>
            <title>{`${d.variable}: β=${fmt(d.b,5)}, 95% CI [${fmt(d.lower,5)}, ${fmt(d.upper,5)}]`}</title>
          </circle>
        </g>;
      })}
      <text x={zx} y={H-6} textAnchor="middle" fontSize="9.5" fill="#64748b">0</text>
      <text x={left} y={H-6} fontSize="9.5" fill="#94a3b8">{fmt(mn,2)}</text>
      <text x={W-right} y={H-6} textAnchor="end" fontSize="9.5" fill="#94a3b8">{fmt(mx,2)}</text>
    </svg>
  </div>;
}

function MemoBlock({text}){
  if(!text)return null;
  const lines=text.split(/\r?\n/);
  const blocks=[];
  let ul=[];
  const flush=()=>{if(ul.length){blocks.push(<ul key={`u${blocks.length}`}>{ul.map((t,i)=><li key={i}>{t.replace(/\*\*/g,"").replace(/`/g,"")}</li>)}</ul>);ul=[];}};
  lines.forEach(raw=>{
    const ln=raw.trim();
    if(!ln){flush();return;}
    if(ln.startsWith("#")){flush();blocks.push(<h4 key={`h${blocks.length}`}>{ln.replace(/^#+\s*/,"")}</h4>);}
    else if(ln.startsWith("- ")){ul.push(ln.slice(2));}
    else{flush();blocks.push(<p key={`p${blocks.length}`} style={{margin:"4px 0"}}>{ln.replace(/\*\*/g,"")}</p>);}
  });
  flush();
  return <div className="r5-memo">{blocks}</div>;
}

import {Papers} from "./Bridge62.jsx";
import {usePilotAccess} from "./usePilotAccess.js";
export function R5PilotPanel(props){
  return <PilotSession key={props.projectId} {...props}/>;
}
function PilotSession({api,projectId,r5Bundle}){
  const [selection,inspect]=useState(null);
  const [batchKind,setBatchKind]=useState("synthetic_practice");
  const [grantId,setGrantId]=useState("");
  const [admissionId,setAdmissionId]=useState("");
  const [materials,paper]=useState(false),[release,allow]=useState(false);
  const [allowSum,setAllowSum]=useState(false);
  const [triggerMode,setTriggerMode]=useState("owner_immediate");
  const [preview,setPreview]=useState(null);

  const [verifyRes,setVerifyRes]=useState(null);
  const [issuedDlg,setIssuedDlg]=useState(null);
  const [dlgAllowSum,setDlgAllowSum]=useState(false);
  const [busy,setBusy]=useState(false);
  const [err,setErr]=useState("");
  const [note,setNote]=useState("");
  const [tick,setTick]=useState(0);

  // Guided real public A0 onboarding flow
  const [csvFile,setCsvFile]=useState(null);
  const [pfRes,setPfRes]=useState(null);
  const [datasetName,setDatasetName]=useState("");
  const [admSha,setAdmSha]=useState("");
  const [admLabel,setAdmLabel]=useState("");
  const [admSource,setAdmSource]=useState("");
  const [admLicense,setAdmLicense]=useState("");
  const [admOrigin,setAdmOrigin]=useState("");
  const [admNonSens,setAdmNonSens]=useState(false);
  const [admLocalVer,setAdmLocalVer]=useState(false);
  const [admAllowImp,setAdmAllowImp]=useState(true);
  const [admAllowComp,setAdmAllowComp]=useState(true);
  const [admAllowOwnerDisp,setAdmAllowOwnerDisp]=useState(true);
  const [admAllowDel,setAdmAllowDel]=useState(false);

  function reset(){
    inspect(null);setVerifyRes(null);setIssuedDlg(null);setPreview(null);
  }
  const {state,detail,readable,scopeKey,runId,setRunId,loadList,guard,invalidate}=usePilotAccess({
    api,projectId,batchKind,admissionId,tick,setGrantId,setErr,reset
  });
  React.useLayoutEffect(()=>{reset()},[batchKind,admissionId]);
  async function downloadBundle(){
    const current=guard();
    try{await r5Bundle(runId,current)}
    catch(e){if(current()){setErr(e.message);invalidate()}}
  }

  const admissions=state?.admissions||[];
  const selectedAdm=admissions.find(a=>a.id===admissionId)||null;
  const eligibleSources=(state?.authorized_sources||[]).filter(s=>batchKind==="synthetic_practice"?s.synthetic:(!s.synthetic));
  const admSrcSum=state?.admission_source_summary;
  const cols13=state?.environment?.allowed_columns||ALLOWED_13_FALLBACK;

  async function doFilePreflight(){
    if(!csvFile){setErr("请先选择本地 CSV 文件。");return;}
    setErr("");setNote("");setBusy(true);
    try{
      const fd=new FormData();
      fd.append("file",csvFile);
      const r=await api("/r5/preflight",fd,"POST",undefined,{"X-Argo-Source":encodeURIComponent(JSON.stringify({source_name:admSource,license_basis:admLicense,origin_ref:admOrigin,non_sensitive_confirmed:admNonSens,owner_verified_locally:admLocalVer,access_tier:"A0"}))});
      setPfRes(r);
      if(r.file_sha256)setAdmSha(r.file_sha256);
      if(!datasetName)setDatasetName(csvFile.name.replace(/\.csv$/i,""));
      setNote(r.ok?`只读预检通过：${r.rows?.toLocaleString()} 行 × ${r.columns} 列（已隔离 ${r.excluded_column_count||0} 列）`:`预检发现问题：${(r.issues||[]).slice(0,2).join("；")}`);
    }catch(e){setErr(e.message);}finally{setBusy(false);}
  }

  async function doCreateAdmission(e){
    e.preventDefault();
    setErr("");setNote("");setBusy(true);
    try{
      const r=await api("/r5/admissions",{
        label:admLabel.trim()||admSource.trim(),
        file_sha256:admSha.trim().toLowerCase(),
        allow_import:admAllowImp,
        allow_compute:admAllowComp,
        allow_owner_display:admAllowOwnerDisp,
        allow_delegate_summary:admAllowDel,
        source_verification:{
          source_name:admSource.trim(),
          license_basis:admLicense.trim(),
          origin_ref:admOrigin.trim(),
          non_sensitive_confirmed:admNonSens,
          owner_verified_locally:admLocalVer,
        },
      },"POST");
      setAdmissionId(r.id);
      setNote(`已创建本机定向准入 ${r.id.slice(0,8)}（本机展示：${r.allow_owner_display?"允许":"关闭"} · 受托汇总：${r.allow_delegate_summary?"允许":"关闭"}）`);
      await loadList(r.id);
    }catch(e2){setErr(e2.message);}finally{setBusy(false);}
  }

  async function doStageAndImport(){
    if(!selectedAdm){setErr("请先创建或选择定向准入批次。");return;}
    if(!csvFile){setErr("请先选择与准入摘要一致的本地 CSV 文件。");return;}
    if(pfRes?.file_sha256&&pfRes.file_sha256!==selectedAdm.file_sha256){
      setErr("当前所选文件 SHA-256 与该准入记录不一致，请核对文件或重新创建准入。");
      return;
    }
    setErr("");setNote("");setBusy(true);
    try{
      const fd=new FormData();
      fd.append("file",csvFile);
      const st=await api(`/r5/admissions/${selectedAdm.id}/stage`,fd,"POST");
      const name=(datasetName||csvFile.name.replace(/\.csv$/i,"")||"admitted-panel").slice(0,120);
      const sv=selectedAdm.source_verification||{};
      const imp=await api(`/r5/admissions/${selectedAdm.id}/import`,{
        file_token:st.file_token,
        name,
        data_layer:"D1",
        access_tier:"A0",
        synthetic:false,
        grain:"panel",
        key_spec:{key_fields:["code","year"]},
        source_note:`${sv.source_name||"verified source"} | ${sv.license_basis||""} | ${sv.origin_ref||""}`.slice(0,1000),
      },"POST");
      setNote(`已原子导入并绑定快照 ${imp.snapshot_id.slice(0,10)}…（源文件 ${imp.source_columns||"—"} 列 · 字典 ${short(imp.dictionary_hash)}）。下一步请授予 13 列 compute 权限。`);
      await loadList(selectedAdm.id);
    }catch(e){setErr(e.message);}finally{setBusy(false);}
  }

  async function doGrantCompute(){
    if(!selectedAdm?.dataset_id||!selectedAdm?.snapshot_id){
      setErr("该准入尚未绑定快照，请先完成暂存与原子导入。");
      return;
    }
    setErr("");setNote("");setBusy(true);
    try{
      const me=await api("/identity");
      const purpose="SPEC-01/TFP_LP-PILOT";
      const admExpMs=Date.parse(selectedAdm.expires_at||"");
      const capMs=Date.now()+90*60*1000;
      const expMs=Number.isFinite(admExpMs)?Math.min(admExpMs,capMs):capMs;
      const expIso=new Date(Math.max(Date.now()+60*1000,expMs)).toISOString();
      const sess=await api("/sessions",{
        purpose,
        exploration_execution_policy:"auto_run_trusted_a0",
        bindings:[{dataset_id:selectedAdm.dataset_id,snapshot_id:selectedAdm.snapshot_id}],
      },"POST");
      const gr=await api("/grants",{
        principal_id:me.principal_id,
        session_id:sess.session_id,
        snapshot_id:selectedAdm.snapshot_id,
        capability:"compute",
        purpose,
        destination:"local",
        expires_at:expIso,
        selector:{
          schema_version:1,
          type:"table",
          columns:cols13,
          key_filters:[],
          purpose,
          destination:"local",
          limit:null,
        },
      },"POST");
      const refreshed=await loadList(selectedAdm.id);
      const found=(refreshed?.authorized_sources||[]).some(s=>s.grant_id===gr.grant_id);
      if(found)setGrantId(gr.grant_id);
      setNote(`已授予 13 列 compute 权限（${gr.grant_id.slice(0,8)}…），授权来源列表已刷新。`);
    }catch(e){setErr(e.message);}finally{setBusy(false);}
  }

  async function doPreview(){
    setErr("");setNote("");setBusy(true);
    try{
      const body={allow_materials:materials,allow_export:release,batch_kind:batchKind,allow_delegate_summary:allowSum,execution_trigger:triggerMode};
      if(grantId)body.grant_id=grantId;
      if(batchKind==="real_public_a0"&&admissionId){
        body.admission_id=admissionId;
        if(selectedAdm)body.allow_owner_display=Boolean(selectedAdm.allow_owner_display);
      }
      const res=await api(`/r5/projects/${projectId}/pilots/preview`,body,"POST");
      setPreview({...res,request:body,key:crypto.randomUUID()});
    }catch(e){setErr(e.message);}finally{setBusy(false);}
  }

  async function doApprove(){
    if(!preview?.expected||!preview?.request)return;
    setErr("");setBusy(true);
    try{
      const res=await api(`/r5/projects/${projectId}/pilots/approve`,{request:preview.request,expected:preview.expected},"POST",preview.key);
      setPreview(null);
      setRunId(res.pilot_run_id);
      setNote(res.deduplicated?"检测到同批同规格已存在运行，已直接复用。":"已一次批准并冻结子试验。");

    }catch(e){setErr(e.message);}finally{setBusy(false);}
  }

  async function doControl(action){
    if(!runId)return;
    setErr("");setBusy(true);
    try{
      const r=await api(`/r5/pilots/${runId}/control`,{action},"POST");
      if(action==="reconcile"&&r?.status==="unresolved")setErr(r.message||"尚无已核验回执，保持待对账。");
      setTick(v=>v+1);
    }catch(e){setErr(e.message);}finally{setBusy(false);}
  }

  async function doIssueDelegate(){
    const current=guard();
    setErr("");setBusy(true);
    try{
      const r=await api(`/r5/pilots/${runId}/delegations`,{
        label:"R5 受限 MCP 客户端",
        allow_summary_disclosure:dlgAllowSum,
        allowed_actions:dlgAllowSum?["discover","plan","execute","status","summary"]:["discover","plan","execute","status"],
        expires_in_seconds:600,
      },"POST");
      if(current()){setIssuedDlg(r);setTick(v=>v+1)}
    }catch(e){setErr(e.message);}finally{setBusy(false);}
  }

  async function doOfflineVerify(){
    const current=guard();
    setErr("");setBusy(true);
    try{
      const r=await api(`/r5/pilots/${runId}/verify`);
      if(current())setVerifyRes(r);
    }catch(e){if(current()){invalidate();setErr(e.message)}}finally{setBusy(false);}
  }

  const run=detail?.run;
  const plan=detail?.plan;
  const tw=verifyRes&&verifyRes.ok!==true?{three_way_match:false,headline_reason:"证据包总体核验未通过"}:run?.three_way;
  const disc=detail?.disclosure_status;
  const drawer=readable&&tw?.core&&selection!==null?[
    {title:"核心系数与证据溯源",kind:"r5",data:{core:tw.core,direction:tw.direction,significance:tw.significance,snapshot_id:plan?.asset?.snapshot_id,manifest_hash:plan?.asset?.manifest_hash,dictionary_hash:plan?.asset?.dictionary_hash,source_file_sha256:plan?.identities?.source?.sha256||plan?.asset?.file_sha256,projection_sha256:plan?.identities?.projection?.sha256||plan?.asset?.view_hash,ascii_lf_key_sha256:tw?.sample?.ascii_lf_key_sha256,frozen_spec_digest:plan?.frozen_spec_digest,ref_do_sha256:plan?.ref_do_sha256}},
    {title:"聚类标准误与置信区间",kind:"r5",data:{core:tw.core,ranks:tw.ranks,vcov:plan?.estimator_contract?.vcov}},
    {title:"最终估计样本与键摘要",kind:"r5",data:{sample:tw.sample,preflight_rows:plan?.preflight?.rows,missing_union:plan?.preflight?.missing_union}},
    {title:"三路核验与程序摘要",kind:"r5",data:{pairs:tw.pairs,tolerance:tw.tolerance,engines:tw.engines,ref_do_sha256:plan?.ref_do_sha256}}
  ][selection]:null;
  const ladder=detail?.status_ladder||run?.status_ladder||[];
  const om=originMeta(run?.batch_kind||batchKind,run?.evidence_origin||preview?.plan?.evidence_origin,Boolean(admissionId),Boolean(run));

  return <div className="r5" aria-label="面板研究试验">
    {drawer&&<dialog className="rd-modal" aria-label={drawer.title} ref={el=>{if(el&&!el.open)el.showModal()}}
      onCancel={()=>inspect(null)} onClose={()=>inspect(null)}>
      <header><h2>{drawer.title}</h2><button type="button" onClick={()=>inspect(null)}>关闭</button></header>
      <pre>{JSON.stringify(drawer.data,null,2)}</pre>
    </dialog>}
    <div className="r5-head">
      <div>
        <h2>SPEC-01 · 企业生产率与数字化转型</h2>
        <div className="r5-badges">
          <span className={`r5-origin-pill ${om.cls}`}>{om.label}</span>
          <span className="r5-origin-pill closed">{run?.phase||"未选运行"}</span>
          <span className="r5-origin-pill noacc">正式接纳：否</span>
          <span className="r5-origin-pill closed">hq：未执行 · soe：不入模</span>
        </div>
      </div>
      <div className="r4-actions">
        {runId&&<button type="button" onClick={()=>{setRunId("");}}>返回试验列表</button>}
        {runId&&run?.phase==="active"&&<button type="button" disabled={busy} onClick={()=>doControl(run.paused?"resume":"pause")}>{run.paused?"恢复":"暂停"}</button>}
        {runId&&["active","awaiting_delegate"].includes(run?.phase)&&<button type="button" disabled={busy} onClick={()=>doControl("revoke")}>撤销</button>}
        {runId&&run?.phase==="needs_reconcile"&&<button type="button" className="primary" disabled={busy} onClick={()=>doControl("reconcile")}>对账收集</button>}
        {runId&&readable&&plan?.disclosure?.export!==false&&["complete","complete_with_warnings","quarantined"].includes(run?.phase)&&r5Bundle&&<button type="button" className="primary" disabled={busy} onClick={downloadBundle}>下载证据包</button>}
      </div>
    </div>

    <div className="r5-contract-strip">
      <span><b>父台账</b> {String(state?.environment?.parent_ledger_sha256||"d4f8a95f…").slice(0,12)}…（14 条计划 / 6 张卡只读）</span>
      <span><b>方程</b> TFP_LP ~ ln数字化转型 + 9 控制</span>
      <span><b>固定效应</b> 企业 + 年份</span>
      <span><b>标准误</b> 企业聚类 CR1（df = G − 1）</span>
      <span><b>投影</b> 严格 13 列</span>
    </div>

    {err&&<div role="alert" className="r3-alert bad"><span>{err}</span><button type="button" onClick={()=>setErr("")}>关闭</button></div>}
    {note&&<div role="status" className="r3-alert info"><span>{note}</span><button type="button" onClick={()=>setNote("")}>关闭</button></div>}

    {/* VIEW 1: COMPOSE / GUIDED ADMISSION / PREVIEW / RUN LIST */}
    {!runId&&<>
      <div className="r3-card" style={{display:"flex",flexDirection:"column",gap:12}}>
        <div className="r5-inline-row">
          <label>批次类型
            <select aria-label="试验批次类型" value={batchKind} onChange={e=>{setBatchKind(e.target.value);setGrantId("");setPreview(null);}}>
              <option value="synthetic_practice">虚构练习（synthetic A0）</option>
              <option value="real_public_a0">真实公开 A0（受控引导准入）</option>
            </select>
          </label>
          {batchKind==="real_public_a0"&&<label>准入批次
            <select aria-label="选择定向准入" value={admissionId} onChange={e=>{setAdmissionId(e.target.value);setGrantId("");setPreview(null);}}>
              <option value="">新建或选择准入…</option>
              {admissions.map(a=><option key={a.id} value={a.id}>
                {a.id.slice(0,8)} · {a.label}{a.revoked_at?"（已撤销）":a.policy_test_only?"（测试替身）":a.snapshot_id?"（已绑快照）":"（待导入）"}
              </option>)}
            </select>
          </label>}
          <label>授权快照
            <select aria-label="选择授权快照" value={grantId} onChange={e=>{setGrantId(e.target.value);setPreview(null);}}>
              <option value="">{eligibleSources.length>1?`请选择（共 ${eligibleSources.length} 项）…`:"自动匹配唯一合格快照…"}</option>
              {eligibleSources.map(s=><option key={s.grant_id} value={s.grant_id}>
                {s.dataset_name} V{s.version}（{s.allowed_columns.length} 列 · {s.grant_id.slice(0,6)}）
              </option>)}
            </select>
          </label>
          <span className="r3-push"/>
          <label><input type="checkbox" checked={materials} onChange={e=>{paper(e.target.checked);allow(false);setPreview(null)}}/> 本机材料</label>
          <label><input type="checkbox" disabled={!materials} checked={release} onChange={e=>{allow(e.target.checked);setPreview(null)}}/> 本人导出</label>
          <button type="button" className="primary" disabled={busy} onClick={doPreview}>预演计划</button>
        </div>

        {/* Guided real-public-A0 workflow (no manual POST calls required!) */}
        {batchKind==="real_public_a0"&&<div className="r5-guide" aria-label="受控准入引导流程">
          <div className="r5-guide-step">
            <div className="r5-guide-head">
              <b>① 选择 CSV 并只读预检</b>
              <span className={`r5-step ${pfRes?.ok?"done":""}`}>{pfRes?.ok?"已通过":(pfRes?"有问题":"待检查")}</span>
            </div>
            <div className="r5-inline-row">
              <input aria-label="选择待预检 CSV 文件" type="file" accept=".csv" onChange={e=>{const f=e.target.files?.[0]||null;setCsvFile(f);setPfRes(null);setErr("");if(f)setDatasetName(f.name.replace(/\.csv$/i,""));}}/>
              <button type="button" disabled={busy||!csvFile||!admSource||!admLicense||!admOrigin||!admNonSens||!admLocalVer} onClick={doFilePreflight}>只读预检</button>
            </div>
            {pfRes&&<div className="r5-guide-meta">
              <span title={pfRes.file_sha256||""}>原文件 SHA-256：<code>{short(pfRes.file_sha256)}</code></span>
              <span>{pfRes.rows?.toLocaleString()} 行 × {pfRes.columns} 列 · {fmtBytes(pfRes.bytes)}</span>
              <span>缺失并集：{pfRes.missing_union??"—"} · 单例轮次：[{(pfRes.singleton_losses||[]).join(",")}] · 键类型：{pfRes.code_literal_type}</span>
              <span>隔离非模型列：{pfRes.excluded_column_count||0}（敏感候选 {pfRes.excluded_sensitive_count||0}）</span>
            </div>}
          </div>

          <div className="r5-guide-step">
            <div className="r5-guide-head">
              <b>② 来源核实与创建定向准入</b>
              <span className={`r5-step ${selectedAdm?"done":""}`}>{selectedAdm?`已选 ${selectedAdm.id.slice(0,8)}`:"未创建"}</span>
            </div>
            <form onSubmit={doCreateAdmission} style={{display:"flex",flexDirection:"column",gap:8}}>
              <div className="r4-form-grid">
                <label>原文件 SHA-256<input aria-label="原文件 SHA-256" required value={admSha} onChange={e=>setAdmSha(e.target.value)} placeholder="预检自动填入 64 位摘要"/></label>
                <label>来源名称<input aria-label="来源名称" required value={admSource} onChange={e=>setAdmSource(e.target.value)} placeholder="经核实的公开来源名称"/></label>
                <label>使用权依据<input aria-label="使用权依据" required value={admLicense} onChange={e=>setAdmLicense(e.target.value)} placeholder="公开许可或使用依据"/></label>
                <label>出处定位<input aria-label="出处定位" required value={admOrigin} onChange={e=>setAdmOrigin(e.target.value)} placeholder="可核对出处标识"/></label>
              </div>
              <div className="r5-inline-row">
                <label><input type="checkbox" checked={admNonSens} onChange={e=>setAdmNonSens(e.target.checked)}/> 确认公开非敏感 A0</label>
                <label><input type="checkbox" checked={admLocalVer} onChange={e=>setAdmLocalVer(e.target.checked)}/> 已本机核实原件身份</label>
                <label><input type="checkbox" checked={admAllowImp} onChange={e=>setAdmAllowImp(e.target.checked)}/> 允许导入</label>
                <label><input type="checkbox" checked={admAllowComp} onChange={e=>setAdmAllowComp(e.target.checked)}/> 允许本机计算</label>
                <label><input type="checkbox" checked={admAllowOwnerDisp} onChange={e=>setAdmAllowOwnerDisp(e.target.checked)}/> 允许本机汇总展示</label>
                <label><input type="checkbox" checked={admAllowDel} onChange={e=>setAdmAllowDel(e.target.checked)}/> 允许受托摘要</label>
                <button type="submit" disabled={busy}>创建准入批次</button>
              </div>
            </form>
          </div>

          <div className="r5-guide-step">
            <div className="r5-guide-head">
              <b>③ 受控暂存与原子导入</b>
              <span className={`r5-step ${selectedAdm?.snapshot_id?"done":""}`}>{selectedAdm?.snapshot_id?`已绑 ${short(selectedAdm.snapshot_id)}`:"待导入"}</span>
            </div>
            <div className="r5-inline-row">
              <label>数据集名称<input aria-label="数据集名称" value={datasetName} onChange={e=>setDatasetName(e.target.value)} placeholder="例如：D02 核验副本"/></label>
              <button type="button" disabled={busy||!selectedAdm||Boolean(selectedAdm?.snapshot_id)||!csvFile||Boolean(selectedAdm?.revoked_at)} onClick={doStageAndImport}>
                {selectedAdm?.snapshot_id?"已导入并绑定快照":"暂存并导入快照"}
              </button>
            </div>
          </div>

          <div className="r5-guide-step">
            <div className="r5-guide-head">
              <b>④ 授予 13 列 compute 权限并刷新来源</b>
              <span className={`r5-step ${eligibleSources.length>0?"done":""}`}>{eligibleSources.length>0?`合格 ${eligibleSources.length} 项`:"待授权"}</span>
            </div>
            <div className="r5-inline-row">
              <button type="button" disabled={busy||!selectedAdm?.snapshot_id||Boolean(selectedAdm?.revoked_at)} onClick={doGrantCompute}>授予 13 列 compute 权限</button>
              <button type="button" disabled={busy} onClick={()=>loadList(admissionId)}>刷新授权来源</button>
              {admSrcSum&&<span className="r5-guide-hint">
                真实授权记录 {admSrcSum.total_real_grants} 条 · 当前准入可用 {admSrcSum.eligible_for_admission} 条
                {admSrcSum.ineligible_count>0?` · 不匹配/失效 ${admSrcSum.ineligible_count} 条`:""}
              </span>}
            </div>
          </div>
        </div>}

        <details className="r5-details">
          <summary>运行触发与受托汇总选项</summary>
          <div className="r5-inline-row">
            <label>启动方式
              <select aria-label="启动方式" value={triggerMode} onChange={e=>{setTriggerMode(e.target.value);setPreview(null);}}>
                <option value="owner_immediate">批准后自动运行</option>
                <option value="delegate_mcp">等待受托 MCP 客户端触发</option>
              </select>
            </label>
            <label><input type="checkbox" checked={allowSum} onChange={e=>{setAllowSum(e.target.checked);setPreview(null);}}/> 允许受托客户端读取脱敏汇总（默认关闭）</label>
          </div>
        </details>
      </div>

      {preview&&preview.status==="block"&&<div role="alert" className="r3-card" style={{borderColor:"#f3c4c0",background:"#fff8f7"}}>
        <b style={{color:"#b42318"}}>已阻断（{preview.stage_blocked}）：{preview.reason}</b>
        {(preview.pending_confirmations||[]).length>0&&<ul style={{margin:"8px 0 0",paddingLeft:18,fontSize:".78rem",color:"#475467"}}>
          {preview.pending_confirmations.map((p,i)=><li key={i}>{p}</li>)}
        </ul>}
      </div>}

      {preview&&preview.status==="preview"&&<div className="r3-card" style={{display:"flex",flexDirection:"column",gap:12}}>
        <div className="r5-head">
          <div>
            <h2 style={{fontSize:".96rem"}}>冻结范围确认 · {preview.plan.asset.dataset_name} V{preview.plan.asset.snapshot_version}</h2>
            <div className="r4-meta">
              <span>预算：Stata ×1 · Python ×1 · 独立参考 ×1 · 留一关闭 · 费用 0</span>
              <span>本机汇总展示：{preview.plan.disclosure?.owner_display?"允许":"关闭（仅保留证据与状态）"}</span>
              <span>受托汇总披露：{preview.plan.disclosure?.delegate_summary?"允许":"关闭"}</span>
            </div>
          </div>
          <div className="r4-actions">
            <button type="button" onClick={()=>setPreview(null)}>返回</button>
            <button type="button" className="primary" disabled={busy} onClick={doApprove}>
              {preview.existing_run_id?"打开已有运行":"批准并运行"}
            </button>
          </div>
        </div>
        <IdentityTable identities={preview.plan.identities} asset={preview.plan.asset} pf={preview.plan.preflight}/>
        <AttritionChart pf={preview.plan.preflight}/>
        {preview.warnings?.length>0&&<div className="r3-alert warn"><span>{preview.warnings.join("；")}</span></div>}
        <details className="r5-details"><summary>查看冻结摘要与 13 列投影</summary>
          <pre style={{fontSize:".72rem",overflow:"auto",maxHeight:220}}>{JSON.stringify({
            frozen_spec_digest:preview.plan.frozen_spec_digest,
            ref_do_sha256:preview.plan.ref_do_sha256,
            identities:preview.plan.identities,
            disclosure:preview.plan.disclosure,
          },null,2)}</pre>
        </details>
      </div>}

      <div className="r3-card">
        <h3 style={{margin:"0 0 8px",fontSize:".9rem"}}>试验运行记录</h3>
        {!state?<p role="status">核对查看权限…</p>:!(state?.runs||[]).length
          ?<p className="r3-empty">暂无面板研究试验运行。点击上方「预演计划」开始。</p>
          :<div className="r3-list">
            {state.runs.map(r=><button key={r.id} type="button" className="r3-row" onClick={()=>setRunId(r.id)}>
              <span className="r3-row-title">
                <b>{r.child_id} · {r.id.slice(0,8)}</b>
                <small>
                  {originMeta(r.batch_kind,r.evidence_origin,Boolean(r.admission_id),true).label}
                  {" · "}
                  {r.results_readable===false
                    ?`结果未授权展示（${DISCLOSURE_LABEL[r.disclosure_state]||r.disclosure_state} · 证据${r.evidence_retained?"已保留":"未生成"}）`
                    :`N=${r.N??"—"} / G=${r.G??"—"}`}
                </small>
              </span>
              <span className={`r3-pill ${PHASE_CLS[r.phase]||""}`}>{PHASE_LABEL[r.phase]||r.phase}</span>
            </button>)}
          </div>}
      </div>
    </>}

    {/* VIEW 2: ACTIVE / TERMINAL RUN */}
    {runId&&run&&<>
      <div className="r3-card" style={{display:"flex",flexDirection:"column",gap:10}}>
        <div className="r5-head">
          <div className="r5-badges">
            <span className={`r3-pill ${PHASE_CLS[run.phase]||""}`}>{run.paused?"已暂停":(PHASE_LABEL[run.phase]||run.phase)}</span>
            <span style={{fontSize:".78rem",color:"var(--muted)"}}>运行 {run.id.slice(0,8)} · 预算已用 Stata {run.budget_used?.stata_main??0}/1 · Python {run.budget_used?.python_check??0}/1 · 参考 {run.budget_used?.stata_ref??0}/1</span>
          </div>
          {run.phase==="awaiting_delegate"&&<span style={{fontSize:".76rem",color:"#1e40af"}}>等待受托 MCP 客户端调用 r5_request_execute</span>}
        </div>
        <div className="r5-ladder" aria-label="治理状态阶梯">
          {ladder.map(st=><span key={st.key} className={`r5-step ${st.done?"done":(st.key==="human_accepted"?"locked":"")}`}>
            {st.done?"✓ ":st.key==="human_accepted"?"○ ":"· "}{st.label}
          </span>)}
        </div>
        <div className="r5-nodes">
          {NODE_ORDER.filter(k=>run.nodes?.[k]).map(k=>{
            const n=run.nodes[k];
            return <div key={k} className={`r5-node ${NODE_CLS[n.state]||""}`}>
              <small>{NODE_TXT[n.state]||n.state}</small>
              <b>{n.label||k}</b>
              <span>{n.safe_error?n.safe_error.slice(0,36):(ROLE_ZH[n.role]||n.role||"")}</span>
            </div>;
          })}
        </div>
        {plan&&readable&&<IdentityTable identities={plan.identities} asset={plan.asset} sample={readable?tw?.sample:null} pf={readable?plan.preflight:null}/>}
      </div>

      {!readable&&<div role="alert" className="r3-alert warn">
        <span>
          <b>当前不允许展示结果数值（{DISCLOSURE_LABEL[disc?.disclosure_state]||disc?.disclosure_state}）</b>
          {" · "}历史证据：{disc?.evidence_retained?"已封存保留":"尚未生成"}
          {disc?.reason?` · ${disc.reason}`:""}
        </span>
      </div>}

      {readable&&tw?.three_way_match&&plan?.disclosure?.materials&&<Papers guard={guard} invalidate={invalidate} key={scopeKey} api={api} type="pilot" id={runId}/>}
      {readable&&!tw?.three_way_match&&!["active","awaiting_delegate"].includes(run.phase)&&<div role="alert" className="r3-alert bad">
        <span>{tw?.headline_reason||run.terminal_reason||"试验未通过核验或已中止；未将其标为成功，已保留现场记录。"}</span>
      </div>}

      {readable&&tw?.three_way_match&&tw?.core&&<div className="r5-kpi-grid">
        <button type="button" className="r4-cmp-kpi" onClick={()=>inspect(0)}>
          <small>核心变量 · ln数字化转型（Stata）</small>
          <strong>{fmt(tw.core.b,5)}</strong>
          <span>{tw.direction} · {tw.significance}{tw.direction_matches_prespecified===false?"（与预期反向）":""}</span>
        </button>
        <button type="button" className="r4-cmp-kpi" onClick={()=>inspect(1)}>
          <small>95% 聚类置信区间</small>
          <strong>[{fmt(tw.core.lower,4)}, {fmt(tw.core.upper,4)}]</strong>
          <span>SE={fmt(tw.core.se,5)} · {tw.core.p===0?"p < 1e-16":(tw.core.p<1e-4?`p=${tw.core.p.toExponential(2)}`:`p=${fmt(tw.core.p,4)}`)}</span>
        </button>
        <button type="button" className="r4-cmp-kpi" onClick={()=>inspect(2)}>
          <small>最终样本（完整 / 单例剔除）</small>
          <strong>N={tw.sample?.N?.toLocaleString()} · G={tw.sample?.G?.toLocaleString()}</strong>
          <span>{tw.sample?.years?.[0]}–{tw.sample?.years?.slice(-1)[0]} · 基期 {tw.sample?.base} · df={tw.sample?.df}</span>
        </button>
        <button type="button" className="r4-cmp-kpi" onClick={()=>inspect(3)}>
          <small>三路独立核验</small>
          <strong className="r5-ok">50/50 一致</strong>
          <span>最大差 {tw.max_abs_diff!=null?tw.max_abs_diff.toExponential(2):"—"} · 正式接纳：否</span>
        </button>
      </div>}

      {readable&&tw&&<div className="r5-viz-grid">
        <AttritionChart pf={plan?.preflight} sample={tw.sample}/>
        {tw.three_way_match&&<ForestPlot matrix={tw.matrix}/>}
      </div>}

      {readable&&run.memo_md&&<MemoBlock text={run.memo_md}/>}

      {readable&&tw?.matrix?.length>0&&<details className="r5-details">
        <summary>三路核验明细（50 项数值矩阵与逐对差值）</summary>
        <div className="r5-table-wrap">
          <table className="r5-table">
            <thead><tr><th>变量</th><th>指标</th><th>Stata</th><th>Python</th><th>独立参考</th><th>最大差</th><th>核验</th></tr></thead>
            <tbody>{tw.matrix.map(r=><tr key={`${r.variable}.${r.metric}`}>
              <td>{r.variable}</td><td>{r.metric}</td>
              <td>{fmt(r.stata,6)}</td><td>{fmt(r.python,6)}</td><td>{fmt(r.reference,6)}</td>
              <td>{Math.max(r.diff_sp||0,r.diff_sr||0,r.diff_pr||0).toExponential(2)}</td>
              <td className={r.matched?"r5-ok":"r5-bad"}>{r.matched?"通过":"超差"}</td>
            </tr>)}</tbody>
          </table>
        </div>
      </details>}

      <details className="r5-details">
        <summary>受托 MCP 客户端、离线验签与证据来源</summary>
        <div className="r5-inline-row" style={{marginBottom:8}}>
          <label><input type="checkbox" checked={dlgAllowSum} onChange={e=>setDlgAllowSum(e.target.checked)}/> 允许读取脱敏汇总</label>
          <button type="button" disabled={busy||!["awaiting_delegate","active","complete","quarantined"].includes(run.phase)} onClick={doIssueDelegate}>签发受托令牌</button>
          <button type="button" disabled={busy||!readable||plan?.disclosure?.export===false} onClick={doOfflineVerify}>离线验签（零重算）</button>
        </div>
        {issuedDlg&&<div className="r3-alert info" style={{flexDirection:"column",alignItems:"flex-start",gap:4}}>
          <b>受托令牌（仅显示一次）：</b>
          <code style={{fontSize:".72rem",wordBreak:"break-all"}}>{issuedDlg.delegate_token}</code>
        </div>}
        {readable&&verifyRes&&<div className={`r3-alert ${verifyRes.ok?"info":"bad"}`}>
          <EvidenceCheck result={verifyRes}/>
        </div>}
        {(detail?.delegates||[]).length>0&&<div className="r4-meta" style={{marginTop:6}}>
          {detail.delegates.map(d=><span key={d.id}>委托 {d.id.slice(0,8)}（{d.allow_summary_disclosure?"含汇总":"仅状态"} · {d.revoked_at?"已撤销":"有效"}）
            {!d.revoked_at&&<button type="button" style={{marginLeft:4,fontSize:".7rem"}} onClick={async()=>{await api(`/r5/pilots/${runId}/delegations/${d.id}/revoke`,{},"POST");setTick(v=>v+1);}}>撤权</button>}
          </span>)}
        </div>}
      </details>

      <details className="r5-details">
        <summary>事件日志与技术摘要（{detail?.events?.length||0} 条）</summary>
        <pre style={{fontSize:".72rem",overflow:"auto",maxHeight:240,margin:0}}>{JSON.stringify({
          frozen_spec_digest:plan?.frozen_spec_digest,
          ref_do_sha256:plan?.ref_do_sha256,
          r5_code_digest:plan?.r5_code_digest,
          identities:readable?plan?.identities:undefined,
          disclosure_status:disc,
          ascii_lf_key_sha256:readable?tw?.sample?.ascii_lf_key_sha256:"[redacted]",
          attempts:detail?.attempts,
          events:detail?.events,
        },null,2)}</pre>
      </details>
    </>}
  </div>;
}
