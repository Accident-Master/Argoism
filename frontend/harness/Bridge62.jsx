import React,{useState,useEffect} from "react";
import {R5PilotPanel} from "./R5PilotPanel.jsx";

export function Bridge({api,r5Bundle}){
 const [projects,set]=useState([]),[id,open]=useState(""),[error,fail]=useState("");
 useEffect(()=>{api("/r4/projects").then(x=>{set(x.projects);if(x.projects.length===1)open(x.projects[0].id)}).catch(e=>fail(e.message))},[]);
 return <section className="bridge62"><div className="line62"><h2>受控面板试验</h2><select value={id} aria-label="关联研究项目" onChange={e=>open(e.target.value)}>
 <option value="">选择已有项目</option>{projects.map(p=><option key={p.id} value={p.id}>{p.title}</option>)}</select></div>
 {!projects.length&&<p>{error||"请先在研究项目中建立课题。"}</p>}
 {id&&<R5PilotPanel key={id} {...{api,r5Bundle}} projectId={id}/>}
 </section>
}

export function Papers({api,id,type,guard,invalidate,onReady,folder}){
 const mounted=React.useRef(false);
 React.useLayoutEffect(()=>{mounted.current=true;return ()=>{mounted.current=false}},[]);
 const [d,show]=useState(),[err,fail]=useState(""),[busy,wait]=useState(false);
 const action=(op,args)=>api("/materials",{op,id,type,...args});
 useEffect(()=>{
   let active=true,t;
   async function load(){
    try{const x=await action("list");if(!active)return;show(x);if(!x.history.some(i=>i.binding===x.current))t=setTimeout(load,3500)}
    catch(e){if(active&&mounted.current){show(null);fail(e.message);invalidate?.(true)}}
   }
   load();return ()=>{active=false;clearTimeout(t)}
 },[id,busy]);
 async function work(fn){
   wait(true);fail("");try{await fn()}catch(e){
     if(mounted.current){show(null);fail(e.message);invalidate?.()}
   }finally{if(mounted.current)wait(false)}
 }
 async function download(edition){
   const current=guard?.();
   const r=await action("download",{edition}),a=document.createElement("a");
   if(!mounted.current||(current&&!current()))return;
   a.href=URL.createObjectURL(new Blob([Uint8Array.from(atob(r.data),x=>x.charCodeAt(0))],{type:"application/zip"}));
   a.download=r.name;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),3000);
 }
 const latest=d?.history.find(i=>i.binding===d.current),o=latest?.options||{};
 useEffect(()=>{onReady?.(!!latest);return ()=>onReady?.(false)},[!!latest,id]);
 return <section tabIndex={-1} id={type==="study"?"study-paper":undefined} className="paper62"><div className="line62"><strong>论文材料</strong>
 {d&&<span>{d.mark}　{latest?"稿 "+latest.edition:"等待整理"}</span>}
 {folder&&latest&&d.export&&<button disabled={busy} title="将当前稿件保存为独立的本机副本" onClick={()=>work(()=>action("open_folder",{edition:latest.edition}))}>保存并打开目录</button>}
 {latest&&d.export&&<button disabled={busy} onClick={()=>work(()=>download(latest.edition))}>下载 Word 与图表</button>}</div>
 {err&&<p role="alert">{err}</p>}
 {d&&<details key={d.history.length}><summary>排版与版本</summary>
 <form onSubmit={e=>{
    e.preventDefault();const f=new FormData(e.currentTarget);
    work(()=>action("edit",{base:d.history.length,binding:d.current,options:{...Object.fromEntries(f),figureFirst:f.has("figureFirst"),digits:Number(f.get("digits"))}}))
 }}>
 <div className="line62">{[["title","短标题"],["caption","题注"],["note","注释"]].map(([name,label])=><label key={name}>{label}<input name={name} defaultValue={o[name]||(name==="title"?"研究简报":"")} maxLength={160}/></label>)}
 <label>小数位<input name="digits" type="number" min={2} max={8} defaultValue={o.digits||4}/></label></div>
 <label><input type="checkbox" name="figureFirst" defaultChecked={o.figureFirst}/> 图在表前</label> <button disabled={busy}>另存新稿</button></form>
 {d.history.map(i=><p key={i.edition}>R{i.revision} · 稿 {i.edition}　{i.options.title}　{i.author}　{i.binding!==d.current?"旧研究版本":d.export?<button disabled={busy} onClick={()=>work(()=>download(i.edition))}>下载</button>:"未批准导出"}</p>)}
 </details>}</section>
}

export function Decision({b,catalog,call,send,busy}){
 const [pv,set]=useState(),[error,fail]=useState(""),[approved,trust]=useState(false);
 const [reason,returnNote]=useState("");
 const client=catalog.clients?.find(x=>x.id===b.agents[0]);
 if(!client)return <p>等待客户端连接</p>;
 if(!approved&&!client.trusted)return <section className="decision62"><h3>核对拟案客户端</h3><p>{client.alias} · {client.id.slice(0,16)}　仅记住身份，不授权数据。</p>
 <button onClick={()=>call("trust",{key:crypto.randomUUID(),confirm:true,agent:client.id}).then(()=>trust(true)).catch(e=>fail(e.message))}>信任此客户端</button>{error}</section>;
 async function preview(e){
   e.preventDefault();const f=new FormData(e.currentTarget);
   const q={version:b.version,id:b.id,scope:f.get("scope"),grant:f.get("grant"),materials:f.has("materials"),export:f.has("export"),
   engines:[...new Set(b.draft.nodes.map(n=>n.engine).filter(x=>x!=="join"))],
   limits:Object.fromEntries(["seconds","per_call","calls","concurrency","retries"].map(k=>[k,Number(f.get(k))]))};
   fail("");try{set({q,...await call("preview_draft",{...q,key:crypto.randomUUID()})})}catch(e){fail(e.message)}
 }
 const x=pv?.frozen;
 return <section className="decision62"><div className="line62"><strong>{client.alias}　·　{b.draft.nodes.length} 个节点</strong>
 {x&&<><button onClick={()=>set(null)}>调整范围</button>
 <button className="primary" disabled={busy} onClick={()=>send("approve_draft",{...pv.q,digest:pv.digest,confirm:true})}>批准并运行</button></>}</div>
 <p>{b.draft.target}　·　{b.draft.assumptions}</p>
 {!x?<form onSubmit={preview}><div className="line62"><label>虚构计算切片<select required name="grant">{catalog.sources?.map(a=><option key={a.grant_id} value={a.grant_id}>{a.dataset_name} · {a.grant_id.slice(0,8)}</option>)}</select></label>
 <label>用途<input name="scope" required defaultValue={b.draft.target}/></label></div>
 <div className="line62">{Object.entries({seconds:["研究秒数",3600],calls:["调用",8],concurrency:["并行",2],per_call:["单次秒数",60],retries:["重试",1]}).map(([k,[l,v]])=><label key={k}>{l}<input name={k} type="number" required defaultValue={v}/></label>)}</div>
 <div className="line62"><label><input name="materials" type="checkbox"/> 自动整理本机材料</label><label><input name="export" type="checkbox"/> 允许本人导出</label>
 <button className="primary">核对方案</button></div></form>:<>
 <p>{x.name} · {x.rows} 行　用途 {x.scope}　{ x.engines.join(" / ") }　程序冻结 · 不允许自行改码</p>
 <p>批准起 {x.limits.seconds} 秒，最晚 {new Date(x.data_until).toLocaleString()}　{ x.limits.calls } 次 · 并行 {x.limits.concurrency} · 每次 {x.limits.per_call} 秒 · 重试 {x.limits.retries} · 费用 0</p>
 <p>仅本机 · {x.delivery.materials?"自动整理":"不整理"} · {x.delivery.export?"本人可导出":"不导出"} · 不外发</p>
 <details><summary>字段、代码与环境 · {pv.digest.slice(0,12)}</summary><pre>{JSON.stringify(x,null,2)}</pre></details></>}
 <details><summary>退回拟案</summary><input value={reason} onChange={e=>returnNote(e.target.value)} placeholder="说明调整原因"/><button disabled={busy||!reason.trim()} onClick={()=>send("reject",{note:reason})}>退回</button></details>
 {error&&<p role="alert">{error}</p>}</section>
}
