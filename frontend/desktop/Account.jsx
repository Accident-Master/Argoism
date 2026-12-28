import React,{useState,useEffect} from "react";
import {Logo} from "./icons.jsx";
import {WindowControls} from "./Shell.jsx";
import "./r62.css";

async function exchange(action,data={},key){
 const r=await fetch("/api/v1/account/"+action,{method:"POST",headers:{"Content-Type":"application/json","X-Argo-Account":"v1",...(key?{Authorization:"Bearer "+key}:{})},body:JSON.stringify(data)});
 const x=await r.json();
 if(!r.ok)throw Error(x.message||"请重新验证");
 return x;
}

export function Account({children}){
 const [stage,set]=useState("loading"),[session,save]=useState(),[error,fail]=useState(""),[busy,wait]=useState(false),[visible,toggle]=useState(false);
 const [nativeDevice,canRemember]=useState(false);
 useEffect(()=>{
   if(!["create","login","recover"].includes(stage))return;
   let active=true;
   fetch("/api/v1/account/state").then(r=>r.json()).then(x=>{if(active)canRemember(!!x.native)}).catch(()=>canRemember(false));
   return ()=>{active=false}
 },[stage]);
 function exit(){canRemember(false);save(null);set("login");toggle(false);fail("")}
 function accept(x){save(x);set(x.recovery?"recovery":"active");toggle(false);fail("")}
 useEffect(()=>{
   window.chrome?.webview?.postMessage({type:"ui_ready"});
   fetch("/api/v1/account/state").then(async r=>{
     if(r.status===404)return set("legacy");
     const x=await r.json();
     if(!r.ok)throw Error();
     if(!x.bound)return set(x.native?"create":"legacy");
     if(x.remembered)try{return accept(await exchange("resume"))}catch{}
     set("login")
   }).catch(()=>fail("本机服务暂不可用，请检查启动窗口。"));
 },[]);
 useEffect(()=>{
   if(!session)return;
   let last=Date.now(),active=last;
   function touch(e){if(e.isTrusted)active=Date.now()}
   const timer=setInterval(async()=>{
     if(Date.now()-active>=session.ttl*1000)return exit();
     if(active>last&&Date.now()-last>60000){
       last=Date.now();
       try{await exchange("active",{},session.session)}catch{exit()}
     }
   },3000);
   window.addEventListener("keydown",touch);window.addEventListener("pointerdown",touch);
   return ()=>{clearInterval(timer);window.removeEventListener("keydown",touch);window.removeEventListener("pointerdown",touch)}
 },[session]);
 if(stage==="legacy")return children(null);
 if(stage==="active")return children({key:session.session,exit,accept});
 async function send(e){
   e.preventDefault();wait(true);fail("");
   const f=new FormData(e.currentTarget);
   try{accept(await exchange(stage,{...Object.fromEntries(f),remember:f.has("remember")}))}
   catch(e){fail(e.message)}finally{wait(false)}
 }
 return <div className="login62">
 {window.__argoHost&&<div className="win-rail"><WindowControls active onAction={action=>window.chrome.webview.postMessage({type:"window_control",action})}/></div>}
 <section><Logo/><h1>{{login:"欢迎回来",create:"设置本机账号",recover:"找回账号",recovery:"保存恢复码"}[stage]}</h1>
 {stage==="recovery"?<><p>仅显示这一次。请离线保存，勿与他人共享。</p><code>{session.recovery}</code>
 <button className="primary" onClick={()=>accept({...session,recovery:null})}>已保存，进入研究空间</button></>:stage!=="loading"&&
 <form onSubmit={send} key={stage} autoComplete="off">
 <label>账号<input required name="name" autoFocus maxLength={60}/></label>
 {stage==="recover"&&<label>恢复码<input type="password" name="recovery" required/></label>}
 <label>{stage==="recover"?"新密码":"密码"}<div className="pwd62">
 <input name={stage==="recover"?"newPassword":"password"} type={visible?"text":"password"} required placeholder={stage==="login"?"":"至少 8 个字符，含大小写字母"}/>
 <button type="button" onClick={()=>toggle(!visible)}>{visible?"隐藏":"显示"}</button></div></label>
 <div className="line62">{nativeDevice?<label><input name="remember" type="checkbox"/> 记住此设备 7 天</label>:<small>本次登录仅当前窗口有效</small>}
 {stage!=="create"&&<button type="button" onClick={()=>{fail("");toggle(false);set(stage==="login"?"recover":"login")}}>{stage==="login"?"使用恢复码":"返回登录"}</button>}</div>
 <button disabled={busy} className="primary">{{login:"登录",create:"创建账号",recover:"重置密码"}[stage]}</button></form>}
 {error&&<p role="alert">{error}</p>}</section></div>
}

export function Devices({account}){
 const [data,show]=useState(),[error,fail]=useState("");
 async function doIt(action,args){
   try{
    const x=await exchange(action,args,account.key);
    if(x.closed)return account.exit();
    if(x.session)return account.accept(x);
    if(action==="devices")show(x);else doIt("devices")
   }catch(e){fail(e.message)}
 }
 useEffect(()=>{doIt("devices")},[]);
 return <section className="devices62"><h2>本机账号 · {data?.name}</h2>
 <div className="line62"><button onClick={()=>doIt("lock")}>锁定</button><button onClick={()=>doIt("logout")}>退出登录</button></div>
 <p>锁定或退出将清除此设备续登。已批准的后台计算按原期限继续。</p>
 <details><summary>设备与密码</summary>
 {data?.devices.map(d=><div key={d.id} className="line62">{d.id===data.current?"本机":d.id.slice(0,8)}　{d.remembered?"续登至 "+new Date(d.until*1000).toLocaleDateString():"临时会话"}
 <button onClick={()=>doIt("revoke",{device:d.id})}>撤销</button></div>)}
 <form onSubmit={e=>{e.preventDefault();doIt("change",Object.fromEntries(new FormData(e.target)))}}>
 <input name="password" type="password" placeholder="当前密码" required/><input name="newPassword" type="password" placeholder="新密码 · 至少 8 个字符，含大小写字母" required/>
 <button>改密并换发恢复码</button></form></details>{error&&<p role="alert">{error}</p>}</section>
}
