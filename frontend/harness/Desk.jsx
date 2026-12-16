import React,{useState,useEffect,useRef} from "react";
import {Icon} from "../desktop/icons.jsx";
import {Graph,Results,Timeline,title,states} from "./Graph.jsx";
import {Library,Extensions} from "./Library.jsx";
import "./desk.css";

const modes={local:"本机自动",managed:"托管客户端",external:"外部 MCP",deepseek:"DeepSeek"};
const samples={policy:"澄江市 · 政策组合",demo:"海与松 · 双目标",unknown:"可行性未知",conflict:"偏好冲突",firm:"企业工序",public:"湘潭 · 制度记录"};
const fresh={goal:"",template:"policy",mode:"local",parallel:3,seconds:600,attempts:2,budget:0};
const example="澄江市的政策选择如何权衡减排、就业与可达性？";
export const stamp=v=>new Date(v).toLocaleString("zh-CN",{hour12:false});

export function Harness({page,api,go,open,research,selectResearch,bundle}){
  const [home,set]=useState(),[assets,list]=useState([]),[error,warn]=useState(""),[busy,wait]=useState(false);
  const [draft,edit]=useState(fresh),[preview,show]=useState(),[run,read]=useState(),[tab,pick]=useState("进程图");
  const [offline,lost]=useState(false),[reconnect,retry]=useState(0);
  const [newPlan,create]=useState(false);
  const id=page===13&&!newPlan?research:"";
  async function act(fn){
    if(busy)return;
    warn("");wait(true);
    try{await fn()}catch(e){warn(e.message)}finally{wait(false)}
  }
  async function refresh(){
    set(await api("/harness"));
    if(page!==15)list(await api("/harness/assets"))
  }
  useEffect(()=>{act(refresh)},[]);
  useEffect(()=>{
    read(null);lost(false);pick("进程图");
    if(!id)return;
    let current=true,timer,seq=0;
    async function poll(){
      try{
        const next=await api("/harness/"+id+"?after="+seq);
        if(!current)return;
        lost(false);
        if(next.seq>seq){
          seq=next.seq;
          read(v=>({...v,...next,events:[...(v?.events||[]),...next.events],results:{...v?.results,...next.results}}));
          if(next.state.phase!=="active"){await refresh();return}
        }
      }catch{if(current)lost(true)}
      if(current)timer=setTimeout(poll,550)
    }
    poll();return ()=>{current=false;clearTimeout(timer)}
  },[id,reconnect]);
  function choose(r){selectResearch(r);create(false);show(null);if(page!==13)go(13)}
  const common={home,assets,api,go,open,choose,refresh,act,busy};
  const update=diff=>{edit({...draft,...diff});show(null)};
  const begin=(v=fresh)=>{edit(v);show(null);create(true)};
  return <div className="hd">
    {error&&<p role="alert" className="hd-warning">{error}</p>}
    {!home?<p role="status">正在读取工作区…</p>:page===14?<Library {...common}/>:page===15?<Extensions {...common}/>:id?
      <>
        <div className="hd-bar"><button onClick={()=>choose("")}><Icon name="left" size={16}/>全部研究</button>
          <select aria-label="切换研究" value={id} onChange={e=>choose(e.target.value)}>{home.runs.map(r=><option key={r.id} value={r.id}>{stamp(r.date)} · {r.id===id?"当前研究":r.goal}</option>)}</select>
          <button className="push" onClick={()=>begin()}><Icon name="plus" size={16}/>新研究</button></div>
        {offline&&<p role="alert">连接中断，正在补齐事件。<button onClick={()=>retry(v=>v+1)}>重新连接</button></p>}
        {run?.id===id&&<div>
          <div className="hd-head"><h1>{run.plan.goal}</h1><span className="hd-status" aria-live="polite">{states[run.state.phase]}</span></div>
          <div className="hd-bar tabs">{["进程图","时间线","成果与证据"].map(t=><button key={t} aria-pressed={tab===t} onClick={()=>pick(t)}>{t}</button>)}
            <span className="push">{modes[run.plan.mode]} · {run.events.length} 条事件</span></div>
          {run.plan.mode==="external"&&<p>受托客户端所需的运行 ID　<code>{id}</code></p>}
          {run.changed&&<p className="hd-warning">历史结果 · {run.changed}</p>}
          {run.events.filter(e=>e.verb==="stream").length>0&&<p>{run.events.filter(e=>e.verb==="stream").map(e=>e.note)}</p>}
          {tab==="进程图"?<Graph {...{run,busy}} command={(action,node,note)=>act(()=>api("/harness",{action,run:id,node,note}))}/>:tab==="时间线"?<Timeline run={run}/>:null}
          {tab!=="时间线"&&<Results run={run} full={tab==="成果与证据"} open={open}/>}
          <div className="hd-bar bottom">
            <button onClick={()=>act(()=>bundle(id))}>下载证据包</button>
            <button onClick={()=>begin({...run.plan.request,previous:id})}>基于此计划修订</button>
            {run.plan.previous&&<button onClick={()=>choose(run.plan.previous)}>查看原研究</button>}
            {run.state.phase==="active"&&<button className="push" onClick={()=>confirm("撤销后停止剩余分支，保留当前证据。")&&act(()=>api("/harness",{action:"revoke",run:id}))}>撤销授权</button>}
          </div>
          <details><summary>授权、输入与依赖锁</summary><p>运行 ID　{id}</p><p>{home.modes[run.plan.mode]}</p><p>运行环境　{run.plan.site} · 截止 {stamp(run.state.expires)} · 已预留 {run.state.reserved/1e6} 美元</p><pre>{JSON.stringify(run.plan,null,2)}</pre></details>
        </div>}
      </>:<>
      <div className="hd-head"><h1>{draft.previous?"修订研究路径":"发起研究"}</h1>
        {newPlan&&research&&<button className="push" onClick={()=>choose(research)}>返回研究</button>}</div>
      <div className="hd-compose">
        <textarea aria-label="研究目标" placeholder="你想用哪些选择证据，检验怎样的目标权衡？" value={draft.goal} maxLength={500} onChange={e=>update({goal:e.target.value})}/>
        <div className="hd-bar">
          <select aria-label="研究输入" value={draft.project||draft.template} onChange={e=>update(e.target.value in samples?{template:e.target.value,project:null}:{project:e.target.value})}>
            <optgroup label="A0 样例">{Object.entries(samples).map(([k,v])=><option key={k} value={k}>{v}</option>)}</optgroup>
            <optgroup label="项目修订">{assets.filter(a=>a.type==="项目").map(a=><option key={a.id} value={a.id}>{a.title} · R{a.version}</option>)}</optgroup>
          </select>
          <select aria-label="执行方式" value={draft.mode} onChange={e=>update({mode:e.target.value,budget:e.target.value==="deepseek"?50000:0,transmit:false})}>
            {Object.entries(modes).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select>
          <button className="push primary" disabled={busy||!draft.goal.trim()} onClick={()=>act(async()=>show({...await api("/harness/preview",draft),key:crypto.randomUUID()}))}>预演计划<Icon name="right" size={16}/></button>
        </div>
      </div>
      {draft.mode!=="local"&&<p>{home.modes[draft.mode]}</p>}
      {draft.mode==="external"&&<label>会话受托人 ID<input value={draft.principal||""} onChange={e=>update({principal:e.target.value})}/></label>}
      {draft.mode==="deepseek"&&<div>{!home.configured&&<p role="alert">本机服务未配置 DEEPSEEK_API_KEY</p>}
        <label><input type="checkbox" checked={!!draft.transmit} onChange={e=>update({transmit:e.target.checked})}/> 允许向 DeepSeek 发送澄江市练习的匿名计数、相容性和区间</label>
        <label>上限（微美元）<input type="number" value={draft.budget} onChange={e=>update({budget:+e.target.value})}/></label></div>}
      <details className="hd-config"><summary>研究依据、扩展与执行上限</summary>
        <div className="hd-form">
          <label>引用版本<select value={draft.reference||""} onChange={e=>update({reference:e.target.value})}><option value="">不附引文</option>
            {assets.filter(a=>a.mime).map(a=><option key={a.id} value={a.id}>{a.title} · V{a.version}</option>)}</select></label>
          {draft.reference&&<label>引用位置<input value={draft.location||""} placeholder="第 3 页，表 2" onChange={e=>update({location:e.target.value})}/></label>}
          <label>附加分析<select value={draft.plugin||""} onChange={e=>update({plugin:e.target.value})}><option value="">不使用统计扩展</option>
            {home.plugins.filter(a=>a.enabled&&a.manifest.tool!=="prove").map(({manifest:m})=><option key={m.id} value={m.id}>{m.name} · {m.version}</option>)}</select></label>
          {Object.entries({parallel:"并行上限",seconds:"总时限（秒）",attempts:"每项尝试上限"}).map(([k,t])=><label key={k}>{t}<input type="number" value={draft[k]??fresh[k]} onChange={e=>update({[k]:+e.target.value})}/></label>)}
          <label><input type="checkbox" checked={!!draft.lean} onChange={e=>update({lean:e.target.checked})}/> Lean 4 形式证明</label>
        </div>
      </details>
      {preview?<section className="hd-plan">
        <h2>核对研究路径</h2><p>{preview.plan.spec.config.title} · {preview.plan.spec.config.synthetic?"虚构":"公开"} · {preview.plan.spec.config.mode} · {preview.plan.site}</p>
        <p>{Object.keys(preview.plan.dag).map(title).join("　/　")}</p>
        <p>{preview.plan.rules.validation}。{preview.plan.rules.transfer}。{preview.plan.rules.stop}。</p>
        {preview.plan.reference&&<p>本机引用　{preview.plan.reference.title} · V{preview.plan.reference.version} · {preview.plan.reference.location}</p>}
        <p>{draft.parallel??3} 路并行，{draft.seconds??600} 秒内完成，每项最多 {draft.attempts??2} 次。{preview.plan.provider?preview.plan.provider.model+"，限两次，最高 "+draft.budget/1e6+" 美元。":"不使用计费 API。"}不揭示留出答案，不接纳结论。</p>
        <details><summary>检查版本、样本、规则与交付物</summary><pre>{JSON.stringify(preview.plan,null,2)}</pre></details>
        <button className="primary" disabled={busy} onClick={()=>act(async()=>{
          const r=await api("/harness",{action:"approve",request:draft,expected:preview.expected},"POST",preview.key);
          choose(r.id);await refresh()
        })}>批准整条路径</button>
      </section>:<><div className="hd-example"><Icon name="branch" size={16}/><button onClick={()=>begin({...fresh,goal:example})}>试用虚构样例 · 地方政策组合</button></div>
        <h2>最近研究</h2>
        {!home.runs.length&&<p>研究获批后，可在这里查看进程和证据。</p>}
        {home.runs.map(r=><button key={r.id} className="hd-row" onClick={()=>choose(r.id)}>
          <Icon name="branch" size={18}/><b>{r.goal}</b><span>{modes[r.mode]}</span><time>{stamp(r.date)}</time><span>{states[r.phase]}</span><Icon name="next" size={16}/></button>)}
      </>}
    </>}
  </div>
}
