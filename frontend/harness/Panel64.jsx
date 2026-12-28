import React,{useEffect,useRef,useState} from "react";
import {Papers} from "./Bridge62.jsx";
import {EvidenceCheck} from "./Verification64.jsx";
import "./panel64.css";

const steps={preflight_recheck:"核对快照",r3_execute:"双路估计",independent_ref:"独立 Stata",three_way_verify:"三路核验",memo_archive:"证据归档"};
const jobs={queued:"等待排版",running:"正在排版",retry:"将自动重试排版",failed:"排版失败",done:"材料已就绪",closed:"材料权限已关闭"};
const format=x=>new Date(x).toLocaleTimeString("zh-CN");
function Check({children,value,set,disabled}){
 return <label><input type="checkbox" checked={value} disabled={disabled} onChange={e=>set(e.target.checked)}/>{children}</label>
}

export default function Panel64({kind,api,general,r5Bundle}){
 const real=kind==="real_public_a0", store="panel64:"+kind;
 const [board,list]=useState(),[project,pick]=useState(""),[title,name]=useState(""),[err,fail]=useState("");
 const [file,choose]=useState(),[src,source]=useState({}),[confirmed,confirm]=useState(false);
 const [display,show]=useState(true),[materials,make]=useState(true),[release,allow]=useState(false),[follow,share]=useState(false);
 const [preview,review]=useState(),[rid,select]=useState(""),[busy,wait]=useState(false);
 const active=useRef(true);
 useEffect(()=>{active.current=true;load();return()=>{active.current=false}},[]);
 async function load(){
  try{
   const x=await api("/panel");if(!active.current)return;list(x);
   const last=x.runs.find(i=>i.id===localStorage.getItem(store))||x.runs[0];
   pick(last?.project_id||x.projects[0]?.id||"");select(last?.id||"")
  }catch(e){fail(e.message)}
 }
 function open(id){select(id);localStorage.setItem(store,id);fail("");review(null)}
 function change(id){const f=document.querySelector(".panel64 input[type=file]");if(f)f.value="";pick(id);open("");confirm(false);choose(null);source({})}
 async function work(fn){wait(true);fail("");try{await fn()}catch(e){fail(e.message)}finally{wait(false)}}
 async function ready(id){
   const x=await api("/panel/preview/"+id);
   if(x.preview.status!=="preview")throw Error(x.preview.reason||"请检查计算范围");
   choose(null);confirm(false);review(x)
 }
 async function prepare(){
  let pid=project;
  if(!pid){
    const result=await api("/r4/projects",{title:title.trim(),question:"SPEC-01/TFP_LP-PILOT"});
    pid=result.id;pick(pid);list(await api("/panel"))
  }
  const q={kind,project:pid,confirmed,display,materials,export:release,follow,
    source:{...src,access_tier:"A0",owner_verified_locally:confirmed,non_sensitive_confirmed:confirmed}};
  const tag=JSON.stringify([q,file.name,file.size,file.lastModified]);
  const key=Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256",new TextEncoder().encode(tag))),x=>x.toString(16).padStart(2,"0")).join("");
  const saved=JSON.parse(localStorage.getItem("declaration64")||"null");
  const attempt=saved?.key===key&&saved.until>Date.now()?saved:{key,until:Date.now()+5390000,id:crypto.randomUUID()};
  localStorage.setItem("declaration64",JSON.stringify(attempt));
  const decl=await api("/panel/declare",q,"POST",attempt.id);
  const fd=new FormData();fd.append("file",file);
  const snap=await api("/panel/prepare/"+decl.id,fd);
  list(await api("/panel"));await ready(snap.id)
 }
 async function approve(){
   const r=await api("/panel/approve/"+preview.id,{expected:preview.preview.expected});
   open(r.pilot_run_id);list(await api("/panel"))
 }
 const plan=preview?.preview.plan,pf=plan?.preflight;
 const pending=board?.prepared.filter(i=>i.project===project).sort((a,b)=>b.at.localeCompare(a.at))[0];
 const projectRuns=board?.runs.filter(i=>i.project_id===project);
 return <div className="panel64 studio63">
  <div className="p64head"><span>R6.4-R1　/　{real?"个人受控":"虚构练习"}　·　A0</span><button onClick={general}>通用研究 ↗</button></div>
  <h1>受控面板研究</h1>
  <p>数字化转型与生产率　·　企业和年份固定效应　·　SPEC-01</p>
  {board&&<><div className="p64row p64project">
   <select aria-label="研究项目" disabled={busy} value={project} onChange={e=>change(e.target.value)}>
    <option value="">＋ 新建项目</option>{board.projects.map(p=><option key={p.id} value={p.id}>{p.title}</option>)}
   </select>
   {!project&&<input placeholder="项目名称" maxLength={120} value={title} onChange={e=>name(e.target.value)}/>}
   {!!projectRuns.length&&<select aria-label="研究记录" value={rid} disabled={busy} onChange={e=>open(e.target.value)}>
    <option value="">新准备单</option>{projectRuns.map(r=><option value={r.id} key={r.id}>{format(r.created_at)} · {r.id.slice(0,8)}</option>)}</select>}
   {rid&&<button onClick={()=>change(project)}>＋ 新准备单</button>}
  </div>
  {board.paused&&<p role="alert">工作区已暂停，请在通用研究中恢复。</p>}
  {rid?<Result key={rid} {...{api,rid,r5Bundle}}/>:preview?<section>
   <h2>核对样本与范围</h2>
   <div className="p64flow">{[["原始行",pf.rows],["缺失剔除",pf.missing_union],["单例剔除",pf.complete-pf.N],["估计样本",pf.N],["企业簇",pf.G]].map(([a,b])=><div key={a}><small>{a}</small><strong>{b}</strong></div>)}</div>
   <p>{pf.years.join("、")} 年　·　{pf.source_columns} 列中仅计算 13 列　·　有效至 {format(preview.expires)}</p>
   <p>{[preview.request.allow_owner_display?"本人可见":"仅状态",preview.request.allow_materials&&"自动排版",preview.request.allow_export&&"可下载",preview.follow&&"允许跟随状态"].filter(Boolean).join("　/　")}</p>
   <details><summary>核对冻结内容与列名</summary><p>快照 {plan.asset.snapshot_id}</p><p>文件 {plan.identities.source.sha256}</p><p>{plan.allowed_columns.join(" · ")}</p></details>
   {preview.preview.warnings.map((w,i)=><p key={i}>{w}</p>)}
   <div className="p64foot"><p>批准后立即冻结并启动三路计算，各一次。关窗后后台继续。</p>
    <button disabled={busy} onClick={()=>review(null)}>返回</button>
    <button className="go64" disabled={busy||board.paused} onClick={()=>work(approve)}>{preview.preview.existing_run_id?"查看已有研究":"批准并运行"}</button></div>
  </section>:<fieldset disabled={busy}>
   {pending&&<button className="p64continue" onClick={()=>work(()=>ready(pending.id))}>续接准备单 · {format(pending.at)} ↗</button>}
   <h2>01　{real?"公开来源与文件":"虚构面板"}</h2>
   <input type="file"  aria-label="选择面板" accept=".csv" onChange={e=>{choose(e.target.files[0]);confirm(false)}}/>
   {real&&<div className="p64row">{Object.entries({source_name:"来源名称",origin_ref:"可核对的出处",license_basis:"公开使用依据"}).map(([k,v])=><input key={k} maxLength={200} value={src[k]||""} placeholder={v} onChange={e=>{source({...src,[k]:e.target.value});confirm(false)}}/>)}</div>}
   <Check value={confirmed} set={confirm}>{real?"本人已核实来源、文件身份和使用权，仅含公开非敏感 A0 数据":"仅使用虚构 A0 数据"}</Check>
   <hr/><h2>02　使用范围</h2>
   <div className="p64row">
    <Check value={display} set={v=>{show(v);if(!v){make(false);allow(false)}}}>本机展示</Check>
    <Check value={materials} disabled={!display} set={v=>{make(v);if(!v)allow(false)}}>自动排版</Check>
    <Check value={release} disabled={!materials} set={allow}>本人下载</Check>
    <Check value={follow} set={share}>允许本机助手跟随状态</Check>
   </div>
   <p>助手无法读取数值和原表。预检通过后导入本机快照，授权 13 列计算 90 分钟。</p>
   <div className="p64foot"><p>{busy?"正在准备，请稍候…":"下一步核对估计样本，暂不运行。"}</p>
    <button className="go64" disabled={!confirmed||!file||(!project&&!title.trim())} onClick={()=>work(prepare)}>核对并准备</button></div>
  </fieldset>}</>}
  {err&&<p role="alert">{err}</p>}
 </div>
}

function Result({api,rid,r5Bundle}){
 const [r,set]=useState(),[err,fail]=useState(""),[check,verify]=useState(),[busy,wait]=useState(false);
 const active=useRef(false),serial=useRef(0),access=useRef(false);
 async function poll(){
  const n=++serial.current;
  try{
   const next=await api("/panel/state/"+rid);
   if(!active.current||n!==serial.current)return;
   access.current=!!next.verified&&next.policy?.export;
   if(!access.current)verify(null);
   set(next)
  }catch(e){if(active.current&&n===serial.current){access.current=false;set(null);fail(e.message)}}
 }
 useEffect(()=>{active.current=true;let timer;
  async function loop(){await poll();if(active.current)timer=setTimeout(loop,2000)}
  loop();window.addEventListener("focus",poll);
  return()=>{active.current=false;clearTimeout(timer);window.removeEventListener("focus",poll)}
 },[rid]);
 async function act(fn){wait(true);fail("");try{await fn();await poll()}catch(e){fail(e.message)}finally{wait(false)}}
 const pilot="/r5/pilots/"+rid,action="/panel/action/"+rid;
 const conflict=check!=null&&check.ok!==true;
 const tw=r?.comparison,core=conflict?null:tw?.core,current=()=>active.current&&access.current;
 const phase=!r?"正在同步":r.closed?"许可已关闭":r.paused?"已暂停":r.phase==="active"?"正在研究":r.phase==="complete"?
   (conflict?"总体核验未通过":r.verified?"三路核验一致":r.policy?"核验未通过":"已结束 · 仅状态"):r.phase==="quarantined"?"核验未通过":"已停止 · "+r.phase;
 return <section><div className="p64row"><h2>{phase}</h2>
  {r&&!r.closed&&r.phase==="active"&&<button disabled={busy} onClick={()=>act(()=>api(pilot+"/control",{action:r.paused?"resume":"pause"}))}>{r.paused?"恢复":"暂停"}</button>}
  {r?.shared&&<button disabled={busy} onClick={()=>act(()=>api(action,{op:"unshare"}))}>停止跟随</button>}
 </div>
 <p>研究 {rid}　·　{r?.accepted?"已接纳":"未人工接纳"}</p>
 {r&&<div className="p64flow">{Object.entries(steps).map(([k,v])=><div key={k} data-step={r.steps[k]}>{v}</div>)}</div>}
 {r?.reason&&<p role="alert">{r.reason}</p>}
 {check&&<EvidenceCheck result={check}/>}
 {core&&<>
  <h2>ln数字化转型　{core.b.toPrecision(6)}　·　{tw.direction}，{tw.significance}</h2>
  <p>p = {core.p.toPrecision(5)}　·　{tw.sample.N} 个观测　·　{tw.sample.G} 个企业簇　·　50 / 50 项一致</p>
  <details><summary>三路结果与逐对绝对差</summary>
   <p>快照 {r.snapshot}　·　容差 10⁻⁸ + 10⁻⁶ × 两值绝对值最大者</p>
   <table><thead><tr>{["变量","指标","Stata","Python","独立 Stata","主 / 复","主 / 独","复 / 独"].map(x=><th key={x}>{x}</th>)}</tr></thead>
   <tbody>{tw.matrix.map(m=><tr key={m.variable+m.metric}><td>{m.variable}</td><td>{m.metric}</td>{["stata","python","reference","diff_sp","diff_sr","diff_pr"].map(k=><td key={k}>{m[k]}</td>)}</tr>)}</tbody></table>
  </details>
  <div className="p64row"><h2>{jobs[r.paper.state]||"未启用材料"}</h2>
   {r.paper.state==="failed"&&<button disabled={busy} onClick={()=>act(()=>api(action,{op:"retry",ticket:r.paper.ticket}))}>仅重试排版</button>}
   {r.policy.export&&<><button disabled={busy} onClick={()=>act(async()=>{const v=await api(pilot+"/verify");if(current())verify(v)})}>复核证据</button>
    <button disabled={busy} onClick={()=>act(()=>r5Bundle(rid,current))}>下载证据 ZIP</button></>}
  </div>
  {r.paper.reason&&<p role="alert">{r.paper.reason}</p>}
  {r.paper.state==="done"&&<Papers api={api} id={rid} type="pilot" guard={()=>current} invalidate={()=>poll()}/>}
 </>}
 {r?.admission&&<button disabled={busy} onClick={()=>act(()=>api("/r5/admissions/"+r.admission+"/revoke",{}))}>撤销准入</button>}
 {err&&<p role="alert">{err}</p>}
 </section>
}
