import React,{useState,useEffect} from "react";
import {Icon} from "./icons.jsx";
import {service} from "../team/service.js";

export function Catalog({api,open,home,go,team}){
  const [items,setItems]=useState([]),[error,setError]=useState(""),[next,more]=useState(0);
  const [work,setWork]=useState([]),[loading,setLoading]=useState(false);
  async function list(cursor,valid=()=>true){
    setLoading(true);
    try{
      // Search pages contain fields. Skip repeated pages of one wide snapshot
      // while bounding the requests made by a single catalog action.
      const assets=new Map((cursor?items:[]).map(m=>[m.snapshot_id,m]));
      const target=cursor?assets.size+1:2;
      for(let i=0;i<8;i++){
        const page=await api("/datasets?cursor="+cursor);
        if(!valid())return;
        for(const m of page.matches)assets.set(m.snapshot_id,m);
        setItems([...assets.values()]);
        more(page.next_cursor);setError("");
        if(assets.size>=target||!(page.next_cursor>cursor))break;
        cursor=page.next_cursor;
      }
    }catch(e){if(valid())setError(e.message)}
    finally{if(valid())setLoading(false)}
  }
  useEffect(()=>{
    let alive=true;list(0,()=>alive);
    if(home)api("/changes").then(v=>{if(alive)setWork(v.candidates)}).catch(e=>setError(e.message));
    return ()=>{alive=false};
  },[home]);
  return <section className="panel asset-catalog"><h2>已发布资产</h2>
    {error?<p role="alert">{error}</p>:!items.length&&<p className="muted">{next===0?"读取目录…":"请导入公开或虚构资料。"}</p>}
    <div className="home-list">{items.map(item=><button key={item.snapshot_id} onClick={()=>open(item.snapshot_id)}>
      <Icon name="table"/>{item.name}<small>{item.data_layer}</small><Icon name="next"/></button>)}</div>
    <div className="actions">{next>0&&<button disabled={loading} onClick={()=>list(next)}>更多资产</button>}
      {home&&<><button onClick={()=>go(0)}>导入资料</button><button className={work.length?"primary":""} onClick={()=>go(2)}>待处理变更 · {work.length}</button>
      <button onClick={()=>go(4)}>查看运行记录</button>{team&&<button onClick={()=>go(9)}>分派与审核</button>}</>}</div>
  </section>
}

export function MemberDesk({page,task,act,go,view,busy}){
  const [mine,setMine]=useState(),[run,setRun]=useState(),[error,setError]=useState("");
  const [round,setRound]=useState(""),[file,setFile]=useState(null),[grant,setGrant]=useState(""),[recipe,setRecipe]=useState("");
  const [result,setResult]=useState(null);
  const api=service(task?.token||"");
  useEffect(()=>{
    let alive=true;
    if(task)api("/team/mine").then(r=>{if(alive)setMine(r)}).catch(e=>{if(alive){setMine(null);setError(e.message)}});
    return ()=>{alive=false};
  },[task?.token]);
  if(!mine)return <section className="panel"><p>{error||(!task?"请先用成员凭证进入一项有效任务。":"正在核对任务授权…")}</p>
    <button onClick={()=>go(9)}>返回我的任务</button></section>;
  const compute=mine.grants.filter(g=>g.capability==="compute");
  const submission=async()=>{
    const g=compute.find(x=>x.id===grant);
    const cp=await api("/team/checkpoints",{files:{"analysis.py":await file.text()}});
    const source={snapshot_id:g.snapshot_id,grant_id:g.id,selector:JSON.parse(g.selector_json)};
    const lock=await api("/inputs/prepare",{...source,session_id:task.session,mode:"formal"});
    const job=await api("/runs",{schema_version:1,session_id:task.session,checkpoint_id:cp.checkpoint_id,
      code_bundle_hash:cp.code_bundle_hash,environment_lock:cp.environment_lock,mode:"formal",entrypoint_script:"analysis.py",
      requested_purpose:g.purpose,inputs:[{...source,name:"table",view_hash:lock.view_hash,dictionary_hash:lock.dictionary_hash}],
      seed:null,output_paths:["result.json"],idempotency_key:crypto.randomUUID()});
    setRun(job);setMine(await api("/team/mine"));
  };
  return <>
    <section className="panel"><h2>任务资料</h2><div className="home-list">{mine.grants.map(g=><article key={g.id}>
      <b>{g.purpose} · V{g.version}</b>　{g.capability==="download"?"允许读取":g.capability==="compute"?"仅计算 · 不显示原始行":"仅字典"}
      <p className="muted">{JSON.parse(g.selector_json).columns.join("、")}</p>
      {g.capability==="download"&&<button onClick={()=>view(g)}>查看授权表格</button>}
      <details><summary>快照与授权范围</summary><pre>{JSON.stringify(g,null,2)}</pre></details></article>)}</div>
      <button onClick={()=>go(9)}>提交成果或申请范围</button>
    </section>
    {page===7&&<section className="panel"><h2>提交研究主库配方</h2>
      <label>脚本 Data PR · JSON<textarea value={recipe} onChange={e=>{setRecipe(e.target.value);setResult(null)}}/></label>
      <button disabled={busy||!recipe||!compute.length} onClick={()=>act(async()=>{
        const c=await api("/changes",{...JSON.parse(recipe),session_id:task.session,kind:"script"});
        setResult(await api("/changes/"+c.candidate_id+"/preview",{}));
      })}>冻结并预演</button>{result&&<pre>{JSON.stringify(result,null,2)}</pre>}</section>}
    {page===8&&task.kind==="human"&&<section className="panel"><h2>独立编码</h2>
      <label>输入负责人分配的轮次 ID<input value={round} onChange={e=>setRound(e.target.value)}/></label>
      {round&&<a href={"?coding="+encodeURIComponent(round)} target="_blank" rel="noreferrer">打开独立编码页</a>}</section>}
    {page===4&&<><section className="panel"><h2>任务运行与回执</h2>
      {compute.length>0&&<fieldset disabled={busy}><legend>提交正式 Python 分析</legend>
        <select aria-label="计算输入" onChange={e=>setGrant(e.target.value)} value={grant}><option value="">选择计算授权</option>
          {compute.map(g=><option key={g.id} value={g.id}>V{g.version} · {g.snapshot_id} · {g.destination}</option>)}</select>
        <input aria-label="分析脚本" type="file" accept=".py" onChange={e=>setFile(e.target.files[0])}/>
        <button disabled={!file||!grant} onClick={()=>act(submission,"已提交，等待负责人确认")}>提交正式运行</button></fieldset>}
      <div className="home-list">{mine.runs.map(r=><button key={r.id} onClick={()=>act(async()=>setRun(await api("/runs/"+r.id+"/results")))}>
        {r.id} · {r.state} · 读取结果</button>)}</div>
      {run&&<pre>{JSON.stringify(run,null,2)}</pre>}</section></>}
  </>
}
