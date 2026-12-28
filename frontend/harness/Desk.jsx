import {Studio} from "./Studio63.jsx";
import React,{useState,useEffect,useRef} from "react";
import {Icon} from "../desktop/icons.jsx";
import {Graph,Results,Timeline,title,states} from "./Graph.jsx";
import {Library,Extensions} from "./Library.jsx";
import "./desk.css";
import {ResearchTab,tabName} from "./Methods.jsx";
import {R3Workbench} from "./R3Workbench.jsx";
import {R4Workbench} from "./R4Workbench.jsx";
import {ResearchDesk} from "./ResearchDesk.jsx";
import {LiveResearchPanel} from "./LiveResearchPanel.jsx";

const modes={local:"本机自动",managed:"托管规则客户端",model:"本地模型 · Qwen",external:"外部 MCP",deepseek:"DeepSeek"};
const samples={policy:"澄江市 · 政策组合",demo:"海与松 · 双目标",unknown:"可行性未知",conflict:"偏好冲突",firm:"企业工序",public:"湘潭 · 制度记录"};
const fresh={goal:"",template:"policy",mode:"local",parallel:3,seconds:600,attempts:2,budget:0};
const example="澄江市的政策选择如何权衡减排、就业与可达性？";
export const stamp=v=>new Date(v).toLocaleString("zh-CN",{hour12:false});

export function Harness({page,api,go,open,research,selectResearch,bundle,r3Bundle,r4Bundle,r5Bundle,v3Bridge,liveParams,liveFocusTick,settings}){
  const [section,sectionSet]=useState(()=>Boolean(v3Bridge?.state?.openSection));
  const [deskTab,setDeskTab]=useState(()=>{
    if(liveParams?.live)return liveParams.study||liveParams.intent==="home"?"studio":"live";
    if(v3Bridge?.state?.openSection===true)return "r2";
    if(v3Bridge?.state?.v2RunId&&v3Bridge.state.openSection===false)return "v2";
    return "studio";
  });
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
  useEffect(()=>{
    if(page===13&&v3Bridge?.state?.openSection!=null){
      sectionSet(Boolean(v3Bridge.state.openSection));
      setDeskTab(v3Bridge.state.openSection?"r2":"v2");
    }
    if(page===13&&v3Bridge?.state?.v2RunId&&v3Bridge.state.openSection===false){
      setDeskTab("v2");
      choose(v3Bridge.state.v2RunId);
    }
  },[page,v3Bridge?.state?.openSection,v3Bridge?.state?.v2RunId]);
  useEffect(()=>{
    if(liveParams?.live&&liveFocusTick)setDeskTab(liveParams.study||liveParams.intent==="home"?"studio":"live");
  },[liveFocusTick]);
  function choose(r){selectResearch(r);create(false);show(null);if(page!==13)go(13)}
  const common={home,assets,api,go,open,choose,refresh,act,busy,v3Bridge};
  const update=diff=>{edit({...draft,...diff});show(null);warn("")};
  const previewPlan=()=>act(async()=>{
    show(null);
    const response=await api("/harness/preview",draft);
    show({...response,draft,key:crypto.randomUUID()})
  });
  const begin=(v=fresh)=>{edit(v);show(null);create(true)};
  return <div className="hd">
    {page===13&&<div className="nav63">
      {deskTab!=="studio"&&<button onClick={()=>setDeskTab("studio")}>‹ 研究</button>}
      <select aria-label="更多研究工具" value={deskTab} onChange={e=>setDeskTab(e.target.value)}>
      <option value="studio">{deskTab==="studio"?"更多工具":"研究"}</option>
      <option value="r6">协同与历史研究</option><option value="live">实时监看</option>
      <option value="r4">项目与来源</option><option value="r3">自主研究</option><option value="r2">计量研究</option>
      <option value="v2">研究路径</option></select></div>}
    {page===13&&deskTab==="studio"&&<Studio r5Bundle={r5Bundle} api={api} key={liveParams?.study} initial={liveParams?.study} instance={liveParams?.instanceId} legacy={()=>setDeskTab("r6")}/>}
    {page===14&&<div className="hd-bar tabs"><button aria-pressed={!section} onClick={()=>sectionSet(false)}>资产目录</button><button aria-pressed={section} onClick={()=>sectionSet(true)}>{tabName(page)}</button></div>}
    {error&&<p role="alert" className="hd-warning">{error}</p>}
    {page===13&&deskTab==="studio"?null:page===15?<Extensions {...common}/>:page===13&&deskTab==="r6"?<ResearchDesk r5Bundle={r5Bundle} api={api} initial={liveParams?.study}/>:page===13&&deskTab==="live"?<LiveResearchPanel key={liveParams?.req} obscured={settings} api={api} liveParams={liveParams} onSwitchTab={setDeskTab} onGo={go}/>:page===13&&deskTab==="r4"?<R4Workbench {...{api,r4Bundle,r5Bundle,go}}/>:page===13&&deskTab==="r3"?<R3Workbench {...{api,r3Bundle,go}} onSwitchTab={t=>setDeskTab(t)}/>:(page===13?deskTab==="r2":section)?<ResearchTab key={page} {...{api,act,page,busy,home,refresh,v3Bridge,go}}/>:!home?<p role="status">正在读取工作区…</p>:page===14?<Library {...common}/>:id?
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
          {tab==="进程图"?<Graph {...{run,busy}} command={(action,node,note,choice)=>act(()=>api("/harness",{action,run:id,node,note,choice,
            lock:run.lock,target:run.state.nodes[node].id,issue:run.state.nodes[node].issue}))}/>:tab==="时间线"?<Timeline run={run}/>:null}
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
        <textarea aria-label="研究目标" placeholder="例如，估计三目标权重" value={draft.goal} maxLength={500} onChange={e=>update({goal:e.target.value})}/>
        <div className="hd-bar">
          <select aria-label="研究输入" value={draft.project||draft.template} onChange={e=>update(e.target.value in samples?{template:e.target.value,project:null}:{project:e.target.value})}>
            <optgroup label="A0 样例">{Object.entries(samples).map(([k,v])=><option key={k} value={k}>{v}</option>)}</optgroup>
            <optgroup label="项目修订">{assets.filter(a=>a.type==="项目").map(a=><option key={a.id} value={a.id}>{a.title} · R{a.version}</option>)}</optgroup>
          </select>
          <select aria-label="执行方式" value={draft.mode} onChange={e=>update({mode:e.target.value,budget:e.target.value==="deepseek"?50000:0,transmit:false})}>
            {Object.entries(modes).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select>
          <button className="push primary" disabled={busy||!draft.goal.trim()} onClick={previewPlan}>预演计划<Icon name="right" size={16}/></button>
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
          <label>附加分析<select value={draft.plugin||""} onChange={e=>update({plugin:e.target.value})}><option value="">按目标匹配扩展</option>
            {home.plugins.filter(a=>a.enabled&&a.manifest.tool!=="prove").map(({manifest:m})=><option key={m.id} value={m.id}>{m.name} · {m.version}</option>)}</select></label>
          {Object.entries({parallel:"并行上限",seconds:"总时限（秒）",attempts:"每项尝试上限"}).map(([k,t])=><label key={k}>{t}<input type="number" value={draft[k]??fresh[k]} onChange={e=>update({[k]:+e.target.value})}/></label>)}
          <label><input type="checkbox" checked={!!draft.lean} onChange={e=>update({lean:e.target.checked})}/> Lean 4 形式证明</label>
        </div>
      </details>
      {preview?.draft===draft?<section className="hd-plan">
        <h2>核对研究路径</h2><p>{preview.plan.spec.config.title} · {preview.plan.spec.config.synthetic?"虚构":"公开"} · {preview.plan.spec.config.mode} · {preview.plan.site}</p>
        <p>计算输入　{preview.plan.input.rows} 行 · {preview.plan.project?"项目修订 "+preview.plan.project.slice(0,8):"内置样例"}</p>
        {preview.plan.input.preference&&<p data-scope="preference"><b>权重识别</b>　{preview.plan.input.preference.fields.join("、")} · 原始 {preview.plan.input.preference.rows} 行 · {preview.plan.input.preference.scope}</p>}
        {preview.plan.input.metrics&&<p data-scope="metrics"><b>列统计</b>　{preview.plan.input.metrics.fields.map((f,i)=>
          f+"（有效 "+preview.plan.input.metrics.counts[i]+"，略去 "+preview.plan.input.metrics.omitted[i]+"）").join("、")} · {preview.plan.input.metrics.rows} 行 · {preview.plan.input.metrics.scope} · {preview.plan.input.metrics.missing}</p>}
        {Object.values(preview.plan.plugins).map(m=><p key={m.id}>{preview.plan.intent.selection==="median"&&preview.plan.intent.plugin===m.id?"自动匹配":"已选择"}　{m.name} · {m.id} v{m.version}</p>)}
        <p>{Object.keys(preview.plan.dag).map(title).join("　/　")}</p>
        <p>{preview.plan.rules.validation}。{preview.plan.rules.transfer}。{preview.plan.rules.stop}。</p>
        {preview.plan.reference&&<p>仅作引文，不参与计算　{preview.plan.reference.title} · V{preview.plan.reference.version} · {preview.plan.reference.location}</p>}
        <p>{draft.parallel??3} 路并行，{draft.seconds??600} 秒内完成，每项最多 {draft.attempts??2} 次。{preview.plan.provider?preview.plan.provider.model+"，限两次，最高 "+draft.budget/1e6+" 美元。":"不使用计费 API。"}{preview.plan.directives.python&&"可在回代前追加全部顶点核验。"}可在归档前追加核验附录。不揭示留出答案，不接纳结论。</p>
        <details><summary>检查版本、样本、规则与交付物</summary><pre>{JSON.stringify(preview.plan,null,2)}</pre></details>
        <button className="primary" disabled={busy} onClick={()=>act(async()=>{
          const r=await api("/harness",{action:"approve",request:draft,expected:preview.expected},"POST",preview.key);
          choose(r.id);await refresh()
        })}>批准整条路径</button>
      </section>:<><div className="hd-example"><Icon name="branch" size={16}/><button onClick={()=>begin({...fresh,goal:example})}>试用虚构样例 · 地方政策组合</button></div>
        <h2>最近研究</h2>
        {!home.runs.length&&<p>获批后显示进程与证据。</p>}
        {home.runs.map(r=><button key={r.id} className="hd-row" onClick={()=>choose(r.id)}>
          <Icon name="branch" size={18}/><b>{r.goal}</b><span>{modes[r.mode]}</span><time>{stamp(r.date)}</time><span>{states[r.phase]}</span><Icon name="next" size={16}/></button>)}
      </>}
    </>}
  </div>
}
