import React,{useEffect,useState} from "react";
import {service} from "./service.js";
export function Scoped({task,t}){
 const [run,set]=useState(),[msg,error]=useState(""),[result,show]=useState(),[waiting,wait]=useState(false);
 const api=service(task.token);
 const [requested,type]=useState("");
 useEffect(()=>{
   if(!run)return;
   let live=true,timer;
   async function poll(){
     try{
       const x=await api("/runs/"+run+"/results");
       if(live){show(x);timer=setTimeout(poll,x.result?3200:1200)}
     }catch(e){if(live){show(null);error(e.message)}}
   }
   poll();return ()=>{live=false;clearTimeout(timer)}
 },[run,task.token]);
 async function send([method,fields],request=false){
   wait(true);error("");show(null);set(null);
   try{
     const r=await api(request?"/team/request-scope":"/team/research",
       {session:t.session_id,snapshot:t.shares[0].snapshot_id,method,fields,purpose:t.purpose});
     if(request)error("已交管理员处理");else set(r.run_id)
   }catch(e){error(e.message)}finally{wait(false)}
 }
 return <div><p>授权端执行 · {t.research.results==="admin"?"仅管理员查看结果":"返回汇总"}</p>
 {t.research.programs.map(([m,f])=><button disabled={waiting} key={m+f} onClick={()=>send([m,f])}>{m==="summary"?"汇总":"相关分析"}　{f.join("、")}</button>)}
 <details><summary>向管理员申请其他字段</summary>
 <input value={requested} placeholder="希望汇总的字段" onChange={e=>type(e.target.value)}/>
 <button disabled={waiting||!requested.trim()} onClick={()=>send(["summary",[requested.trim()]],true)}>提交范围差异</button></details>
 {msg&&<p role="status">{msg}</p>}{result&&<pre>{JSON.stringify(result.result||result.state,null,2)}</pre>}</div>
}