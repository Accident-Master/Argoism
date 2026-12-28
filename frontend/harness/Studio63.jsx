import React,{useEffect,useState,useRef} from "react";
import ResearchMap from "./ResearchMap.jsx";
import {Papers} from "./Bridge62.jsx";
import {Publication} from "./Review61.jsx";
import "./studio63.css";

const labels={planned:"等待",claimed:"准备中",running:"计算中",done:"完成",reused:"沿用",cancelled:"已取消",failed:"待修正",blocked:"受阻",skipped:"已跳过"};
const ask=(api,op,args={})=>api("/r6",{schema:"research.v1",op,...args});
const call=(api,op,args)=>ask(api,"flow."+op,args);
const sample="用我的企业面板研究数字化转型与生产率的关系，保留所有结果，生成 Word 和图表";
const saved=new Map();

function Draft({api,id,children,fail}){
 const [d,set]=useState();
 const value=useRef(),dirty=useRef(false),seq=useRef(0),timer=useRef();
 function flush(){
   clearTimeout(timer.current);
   if(!dirty.current)return;
   dirty.current=false;
   const data={id,...value.current},rev=++seq.current;
   const pending=(saved.get(id)||Promise.resolve()).catch(()=>{}).then(()=>call(api,"save_draft",data));
   saved.set(id,pending);
   pending.catch(()=>{if(rev===seq.current){dirty.current=true;fail("草稿未保存，请检查本机服务")}})
     .finally(()=>{if(saved.get(id)===pending)saved.delete(id)});
 }
 useEffect(()=>{
   let active=true;
   (async()=>{
     try{
       await saved.get(id);
       const x=await call(api,"read_draft",{id});
       if(active)set(value.current={...x,intentKey:x.intentKey||crypto.randomUUID()})
     }catch(e){if(active)fail(e.message)}
   })();
   window.addEventListener("pagehide",flush);
   return ()=>{active=false;flush();window.removeEventListener("pagehide",flush)}
 },[id]);
 function edit(patch,now=false){
   value.current={...value.current,...patch};set(value.current);
   dirty.current=true;clearTimeout(timer.current);
   if(now)flush();else timer.current=setTimeout(flush,240);
 }
 return d?children(d,edit):<small>读取草稿…</small>
}

function Clients({catalog,run}){
 const [client,choose]=useState(""),[ids,pick]=useState([]);
 const selected=catalog.clients.find(c=>c.id===client);
 return <details className="clients63"><summary>本机研究客户端</summary>
 {catalog.clients.map(c=><div className="line63" key={c.id}><span>{c.alias} · {c.id.slice(0,10)}</span>
 <small>{c.policy?.enabled?"仅限 "+catalog.sources.filter(s=>c.policy.assets.includes(s.id)).map(s=>s.name+" v"+s.version).join("、"):"未委托"}</small>
 <button onClick={()=>{choose(c.id);pick(c.policy?.assets||[])}}>设置范围</button>
 {c.policy?.enabled&&<button onClick={()=>run("unlink",{agent:c.id})}>撤销</button>}</div>)}
 {selected&&<div><p>更改范围会终止旧委托。仅授权本地计算，材料留在本机。</p>
 {catalog.sources.map(s=><label key={s.id}><input type="checkbox" checked={ids.includes(s.id)} onChange={e=>pick(e.target.checked?[...ids,s.id]:ids.filter(k=>k!==s.id))}/>{s.name} v{s.version}　</label>)}
 <button disabled={!ids.length} onClick={()=>run("bind_client",{agent:client,assets:ids},()=>choose(""))}>保存委托</button></div>}
 {!catalog.clients.length&&<small>等待本机客户端连接</small>}</details>
}

function Start({api,catalog,run,open,fail,busy}){
 const file=useRef();
 return <div className="new63"><h1>开展研究</h1>
 <Draft id="home" {...{api,fail}}>{(d,edit)=>{
   const sources=catalog.sources,source=sources.find(s=>s.id===d.source)||(!d.source&&sources.length===1?sources[0]:null);
   function begin(){
     if(!source||!d.text?.trim()||busy)return;
     run("submit",{goal:d.text,key:d.intentKey,source:source.id},x=>{edit({text:"",intentKey:crypto.randomUUID()},true);open(x.id)})
   }
   return <><div className="compose63">
    <textarea aria-label="研究目标" placeholder="希望通过数据了解什么？" rows={3} value={d.text||""} maxLength={2000}
      onKeyDown={e=>{if(e.key==="Enter"&&e.ctrlKey)begin()}} onChange={e=>edit({text:e.target.value})}/>
    <div className="line63">
     <input hidden type="file" accept=".csv" ref={file} onChange={async e=>{
       const f=e.target.files[0];if(!f)return;e.target.value="";
       try{
         if(f.size>16*1024*1024)throw Error("快速添加支持 16 MB 内的 CSV");
         const a=new Uint8Array(await f.arrayBuffer());let raw="";
         for(let i=0;i<a.length;i+=16384)raw+=String.fromCharCode(...a.subarray(i,i+16384));
         run("register",{name:f.name,content:btoa(raw),classification:"synthetic_A0"},x=>edit({source:x.id},true))
       }catch(e){fail(e.message)}
     }}/>
     <button disabled={busy} onClick={()=>file.current.click()}>＋ 添加数据</button>
     <select aria-label="研究数据" value={source?.id||""} onChange={e=>edit({source:e.target.value})}>
       <option value="">选择面板</option>{sources.map(s=><option key={s.id} value={s.id}>{s.name} · v{s.version} · {s.rows} 行</option>)}
     </select>
     <button disabled={!source||busy||!d.text?.trim()} className="primary" onClick={begin}>{catalog.control.paused?"加入暂停队列":"开始研究"}　↗</button>
    </div></div>
    {!!catalog.references?.length&&<details><summary>引用已登记面板</summary>
      {catalog.references.map(r=><button key={r.grant} disabled={busy} onClick={()=>run("reference",{grant:r.grant},x=>edit({source:x.id},true))}>
       {r.name} · {r.snapshot.slice(0,8)} · {r.grant.slice(0,8)}</button>)}</details>}
    <div className="line63 hint63"><small>仅限虚构 A0 面板 · 本机保存</small><button onClick={()=>edit({text:sample})}>填入示例问题</button></div></>
 }}</Draft>
 <h2>最近研究</h2>
 {catalog.studies.map(a=><button key={a.id} className="recent63" onClick={()=>open(a.id)}>
 <span>{a.goal}</span><small>{a.stage}　›</small></button>)}
 {!catalog.studies.length&&<p className="empty63">从上方开始，进度和材料会保存在这里。</p>}
 <Clients {...{catalog,run}}/></div>
}

function Study({api,b,fail,run,busy,control}){
 const w=b.work,nodes=b.plan?.nodes||{},keys=Object.keys(nodes);
 const count=keys.filter(k=>["done","reused"].includes(b.state[k]?.status)).length;
 const [change,setChange]=useState(false);
 const terminal=["stopped","revoked","archived"].includes(b.phase);
 const paused=w.paused||b.phase==="paused";
 const view={id:b.id,version:b.version};
 const materials=useRef(),side=useRef();
 const go=ref=>ref.current?.scrollIntoView({block:"nearest",behavior:matchMedia("(prefers-reduced-motion: reduce)").matches?"instant":"smooth"});
 return <><div className="summary63"><div><h1>{b.goal}</h1>
 <div role="status" className="progress63" data-active={w.running}>
 <i/>{w.stage}{!!keys.length&&<small>{count} / {keys.length} 项</small>}</div></div>
 {!terminal&&!b.blocked&&<div className="line63">
 {(w.can_pause||paused)&&!b.unknown?.length&&<button disabled={busy||(paused&&!w.can_resume)}
   title={paused&&control.paused?"请先恢复全部，单项仍会保持暂停":undefined}
   onClick={()=>run(paused?"resume_one":"pause_one",view)}>{paused?"恢复此项":"暂停此项"}</button>}
 {w.retry_ticket&&<button className="primary" disabled={busy} onClick={()=>run("retry_materials",{...view,ticket:w.retry_ticket})}>仅重试排版</button>}
 {w.materials&&<button className="primary" onClick={()=>go(materials)}>查看材料</button>}</div>}</div>
 {w.error&&<p role="alert">{w.error}。{w.publication==="retrying"?"系统将自动重试。":""}计算结果已保存，无需重算。</p>}
 {!terminal&&!b.blocked&&w.planning&&<div className="line63">
  {b.agents?.length?<span>已委托 {b.clients?.[0]?.alias}，等待提交程序</span>:
   b.available_clients?.length?b.available_clients.map(c=><button key={c.id} disabled={busy}
    onClick={()=>run("assign_client",{...view,agent:c.id})}>委托 {c.alias}</button>):
   <p>需客户端编写程序。请在「全部研究 → 本机研究客户端」设置此面板的范围。</p>}</div>}
 {terminal||b.blocked?null:<Draft id={b.id} {...{api,fail}}>{(d,edit)=>{
   const k=nodes[d.node]?d.node:keys.find(k=>b.state[k]?.status==="running")||keys[0];
   const a=b.attempts?.find(x=>x.id===b.state[k]?.attempt);
   function choose(node){edit({node},true);if(innerWidth<=1150&&!document.fullscreenElement)requestAnimationFrame(()=>go(side))}
   return <>
   {!keys.length&&<p>{w.reason||"已保留数据版本与目标，等待客户端提交方案。"}</p>}
   {keys.length>0&&<div className="rd-grid"><div>
    <ResearchMap {...{nodes,labels}} state={b.state} revision={b.id+":"+b.revision} live={w.running} selected={k} pick={choose}/>
   </div><aside ref={side}>
    <h2>{nodes[k].title}</h2><p>{labels[b.state[k].status]} · {nodes[k].engine}</p>
    {a?.diagnostic&&a.diagnostic!=="ok"&&<p role="alert">{a.diagnostic}</p>}
    {a?.table&&<p>{a.table.title}</p>}
    {b.unknown?.includes(k)&&<div role="alert"><p>执行中断。请核对下方记录，隔离后保留消耗且不重投。</p>
     <button disabled={busy} onClick={()=>{
       const note=prompt("填写对账依据，确认将未取得回执的尝试标为未知并隔离");
       if(note?.trim())run("reconcile",{...view,node:k,attempt:b.state[k].attempt,key:crypto.randomUUID(),note,confirm:true})
     }}>核对并隔离</button></div>}
    <details><summary>程序与依赖</summary><pre>{nodes[k].source||JSON.stringify(nodes[k].deps)}</pre></details>
    {a&&<details><summary>核验与回执</summary><pre>{JSON.stringify(a,null,2)}</pre></details>}
    <details><summary>执行记录</summary>{b.events.filter(x=>x.node===k).map(x=><p key={x.id}>{new Date(x.at).toLocaleTimeString()}　{x.note||labels[x.action]||x.action}</p>)}</details>
    </aside></div>}
   {b.instructions?.map(i=><p key={i.id}>{i.sender==="Owner"?"我":"客户端"}　{i.text}　<small>{labels[i.state]||i.state}</small></p>)}
   <div className="line63 note63">
    <button aria-pressed={change} onClick={()=>setChange(!change)}>{change?"返回批注":"改题"}</button>
    <input aria-label="研究消息" placeholder={change?"修改目标将重新评估相关分支":"记录批注或指导研究客户端…"} value={d.text||""} onChange={e=>edit({text:e.target.value})}/>
    <button disabled={busy||!d.text?.trim()||(change&&(w.running||paused||control.paused))} onClick={()=>run(change?"update":"comment",
      change?{...view,epoch:control.epoch,goal:d.text,reason:"研究员调整目标"}:{...view,note:d.text,node:k||""},
      ()=>{setChange(false);edit({text:""},true)})}>{change?"更新目标":"发送"}</button>
   </div>
   <details className="audit63"><summary>研究范围与历史</summary>
    <p>{b.name} · {b.rows} 行 · 本机执行 {b.spent} / {b.limits.calls} 次</p>
    <p>快照 {b.asset.snapshot_id}　到期 {new Date(b.until).toLocaleString()}</p>
    {b.changes?.map(c=><details key={c.version}><summary>修订 {c.version}　{c.reason} · 影响 {c.changed.length} 项</summary><p>{c.plan.target}</p><pre>{JSON.stringify(c.code_diff,null,2)}</pre></details>)}
    <button onClick={()=>{if(confirm("停止后不再继续，历史回执将保留。"))run("cancel_task",view)}}>停止研究</button>
   </details>
   {w.materials&&<div ref={materials}><Papers folder key={b.id+b.revision} type="study" id={b.id} api={api}/></div>}
   <Publication api={api} b={b} fail={fail}/>
   </>
 }}</Draft>}</>
}

import Panel64 from "./Panel64.jsx";
export function Studio(props){
 const [mode,setMode]=useState(),[general,open]=useState(!!props.initial);
 useEffect(()=>{let live=true;fetch("/api/v1/account/state").then(r=>r.json()).then(x=>{if(live)setMode(x.workspace64||null)}).catch(()=>{if(live)setMode(null)});return()=>{live=false}},[]);
 if(mode===undefined)return null;
 if(!mode)return <GeneralStudio {...props}/>;
 if(general)return <><button onClick={()=>open(false)}>‹ 受控面板研究</button><GeneralStudio {...props}/></>;
 return <Panel64 {...props} kind={mode} general={()=>open(true)}/>;
}
function GeneralStudio({api,instance,initial,legacy}){
 const store="studio63:"+(instance||"local");
 const [id,select]=useState(initial||localStorage.getItem(store)||""),[data,show]=useState(),[err,fail]=useState("");
 const [offline,lost]=useState(false),[busy,wait]=useState(false),[tick,refresh]=useState(0);
 const serial=useRef(0),alive=useRef(true);
 function open(next){serial.current++;localStorage.setItem(store,next);show(null);select(next);fail("")}
 useEffect(()=>{alive.current=true;return ()=>{alive.current=false}},[]);
 useEffect(()=>{
   let timer,active=true;
   async function poll(){
     const ticket=++serial.current;
     try{
       const d=id?await ask(api,"status",{id}):await call(api,"catalog");
       if(!active||ticket!==serial.current)return;
       if(id&&!d.work){legacy();return}
       show(old=>old?.id===id&&old.version>d.version?old:d);lost(false)
     }catch(e){
       if(!active||ticket!==serial.current)return;
       show(null);lost(true);
     }finally{if(active)timer=setTimeout(poll,id?900:2600)}
   }
   poll();return ()=>{active=false;serial.current++;clearTimeout(timer)}
 },[id,tick]);
 async function run(op,args,done){
   if(busy)return;
   wait(true);fail("");serial.current++;
   try{
     const result=await (op==="reconcile"?ask:call)(api,op,args);
     if(alive.current){done?.(result);refresh(t=>t+1)}
   }catch(e){if(alive.current)fail(e.message)}
   finally{if(alive.current)wait(false)}
 }
 const control=data?.control;
 return <div className="rd studio63">
 <div className="line63 bar63">
 {id?<button onClick={()=>open("")}>‹ 全部研究</button>:<strong>研究</strong>}
 {control&&<button disabled={busy} onClick={()=>run(control.paused?"resume_all":"pause_all",{epoch:control.epoch})}>
 {control.paused?"恢复全部":"暂停全部"}</button>}
 {control?.paused&&<span role="status">{data.running||data.studies?.some(x=>x.running)?"暂停中":"已全局暂停"}</span>}</div>
 {offline&&<div role="alert">本机服务中断，正在重连。服务已退出时请重新启动。<button onClick={()=>refresh(t=>t+1)}>重连</button></div>}
 {err&&<p role="alert">{err}</p>}
 {data&&(id?<Study key={id} {...{api,b:data,fail,run,busy,control}}/>:<Start catalog={data} {...{api,run,open,fail,busy}}/>)}
 </div>
}
