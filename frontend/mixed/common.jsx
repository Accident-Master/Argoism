import React from "react";

export const pretty = x=>JSON.stringify(x,null,2);
export const short = id=>id?.slice(0,8);
export const labels = {wav:"录音",draft:"初稿",edited:"精修稿",redacted:"脱敏稿",yes:"肯定",no:"否定",missing:"未编码"};
export const expires = ()=>new Date(Date.now()+3600000*8).toISOString();
export const last = rows=>rows[rows.length-1];
export const latest = rows=>[...new Map(rows.map(row=>[row.stream,row])).values()];
export function Input({name,value,set,...props}){
  return <label className="field">{name}<input {...props} value={value} onChange={e=>set(e.target.value)}/></label>;
}
export function Select({name,value,set,options,disabled=false}){
  return <label className="field">{name}<select aria-label={name} value={value||""} onChange={e=>set(e.target.value)} disabled={disabled}>
    {options.map(([id,title])=><option key={id} value={id}>{title}</option>)}</select></label>;
}
export function Raw({name,value}){
  return <details><summary>{name}</summary><pre>{pretty(value)}</pre></details>;
}
export function Act({ctx,action,children,success,disabled=false,primary=false}){
  return <button className={primary?"primary":""} disabled={disabled||ctx.busy}
    onClick={()=>ctx.act(action,success||"已完成")}>{children}</button>;
}
export async function play(api,id,start,end,player){
  const {content}=await api("/mixed/materials/"+id);
  const audio=player.current;
  audio.src="data:audio/wav;base64,"+content;
  audio.ontimeupdate=()=>{if(audio.currentTime*1000>=end)audio.pause();};
  await new Promise((resolve,reject)=>{audio.onloadedmetadata=resolve;audio.onerror=()=>reject(Error("录音加载失败"));});
  audio.currentTime=start/1000;
  await audio.play();
}
