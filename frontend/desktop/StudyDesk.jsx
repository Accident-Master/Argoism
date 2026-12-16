import React,{useState,useEffect,useRef} from "react";
import {Icon} from "./icons.jsx";
import {Grid} from "./StudyDesign.jsx";

export function Dialog({name,close,children}){
  const ref=useRef();
  React.useLayoutEffect(()=>{
    const d=ref.current;
    d.showModal();
    return ()=>d.close();
  },[]);
  return <dialog ref={ref} className="research-dialog" aria-label={name} onCancel={close}
    onClick={e=>{if(e.target===ref.current)close()}}>
    <div><div className="study-title"><h2>{name}</h2><button className="quiet" aria-label="关闭" title="关闭 (Esc)" onClick={close}><Icon name="close"/></button></div>
    {children}</div>
  </dialog>
}

const groups=[
  ["基础练习",{demo:"从两次取舍推断权重，再核对留出预测。",unknown:"观察缺少可行性证据怎样放宽区间。",conflict:"定位两条无法同时满足的选择限制。",firm:"用工序选择研究质量与速度的权衡。"}],
  ["真实资料",{public:"查阅湘潭获批记录，检查为何不能识别。",archive:"核对评审与实施时点，查看排除原因。"}],
  ["理论与计量",{theory:"单独编译内置命题，无需导入数据。",ols:"用六个事件练习 Stata 聚类回归。"}]
];
export const states={queued:"排队中",running:"正在计算",cancelling:"取消中",cancelled:"已取消",interrupted:"中断",failed:"失败",completed:"完成",succeeded:"通过",timeout:"超时"};
function summary(d){
  const last=d.records.at(-1);
  const task=d.records.findLast(r=>r.kind==="v1_attempt"&&r.body.revision===d.current)?.body;
  const state=task?.state;
  const spec=d.records.find(r=>r.id===d.current).body.spec;
  const origin=spec.config.theory_only?"纯理论":spec.binding?.dataset?"资产快照":spec.config.synthetic?"虚构练习":"公开资料";
  const count=spec.data?.constraints?.length;
  return {description:origin+(spec.config.theory_only||count==null?"":" · "+count+" 条比较"),
    time:last.created_at,status:d.stale?"已过期":states[state]||(d.confirmed?"已批准":"已冻结"),
    next:d.stale?"核对依赖":state==="completed"?"查看结果":state?"检查运行":d.confirmed?"执行计划":"审阅计划"};
}
export function Library({api,index,examples,fresh,open}){
  const [show,toggle]=useState(false),[query,search]=useState(""),[info,set]=useState({});
  useEffect(()=>{
    let live=true;
    const queue=index.projects.slice().reverse(),batch={};
    let finished=0;
    async function read(){
      while(live&&queue.length){
        const {id}=queue.shift();
        let row;
        try{row=summary(await api("/studies/"+id))}
        catch{row={status:"需重新读取",next:"打开检查"}}
        batch[id]=row;
        finished++;
        if(live&&(finished===index.projects.length||finished%20===0))set({...batch});
      }
    }
    read();read();
    return ()=>{live=false}
  },[index]);
  const projects=index.projects.map(p=>({...p,...info[p.id]})).sort((a,b)=>(b.time||"").localeCompare(a.time||""));
  const list=projects.filter(p=>[p.title,p.status,"R"+p.version].join(" ").toLowerCase().includes(query.trim().toLowerCase()));
  const create=<button className="primary" aria-haspopup="dialog" onClick={()=>toggle(true)}><Icon name="plus" size={17}/>新建研究</button>;
  return <>
    <div className="study-title"><h1>研究项目</h1>{!!projects.length&&<>
      <div className="project-search"><Icon name="search" size={17}/><input type="search" aria-label="搜索项目" placeholder="搜索名称、修订或状态…" value={query} onChange={e=>search(e.target.value)}/></div>
      {create}</>}</div>
    {!projects.length?<section className="panel first-study">
      <div><h2>从一组决策开始</h2><p>谁做了选择？当时还有哪些可行方案？用两个目标建立第一个模型，核对每次选择对权重的限制。</p>
      {create}<p className="muted">可从双目标练习开始，或导入自己的 A0 决策表。</p></div>
      <div className="first-guide">{[["table","准备资料","登记实选、备选和信息时点"],["settings","配置模型","定义目标，核对假设并预演"],["branch","检查证据","追溯区间、预测与原始行"]].map(([icon,t,s])=>
        <div key={t}><Icon name={icon}/><div><b>{t}</b><small>{s}</small></div></div>)}</div>
    </section>:<section className="panel study-list"><div className="list-title"><h2>最近活动</h2><span aria-live="polite">{list.length} 项</span><span>更新于</span><span>状态</span><span>继续研究</span></div>
    {list.map(p=><button className="project-row" key={p.id} aria-label={p.title+" · R"+p.version} onClick={()=>open(p.id)}>
      <Icon name="folder"/><span className="project-identity"><b>{p.title}</b><small>R{p.version}　{p.description}　{p.id.slice(0,8)}</small></span><time>{p.time&&new Date(p.time).toLocaleString("zh-CN",{hour12:false})}</time>
      <span className="status">{p.status||"读取中…"}</span><span>{p.next||"继续研究"}</span><Icon name="next" size={16}/></button>)}
      {!list.length&&<p>没有匹配的研究。<button className="quiet" onClick={()=>search("")}>清除搜索</button></p>}
    </section>}
    {show&&<Dialog name="新建研究" close={()=>toggle(false)}>
      {groups.map(([title,items])=><section key={title}><h3>{title}</h3>{Object.entries(items).map(([k,t])=>
        index.templates[k]&&<button key={k} className="template-row" aria-label={examples[k]} onClick={()=>fresh(k)}>
          <b>{examples[k]}</b><span>{t}</span><small>{k==="theory"?"理论":index.templates[k].synthetic?"虚构":"公开"}</small><Icon name="next" size={15}/></button>)}</section>)}
    </Dialog>}
  </>
}
export function Steps({step,move,max}){
  function key(e){
    const i={ArrowRight:Math.min(step+1,max),ArrowLeft:Math.max(step-1,0),Home:0,End:max}[e.key];
    if(i==null)return;
    e.preventDefault();move(i);e.currentTarget.children[i].focus()
  }
  return <nav aria-label="研究进度" className="flow" onKeyDown={key}>
    {["准备资料","核对假设","预演批准","检查结果","验证导出"].map((t,i)=>
      <button key={t} aria-label={t} disabled={i>max} aria-current={step===i?"step":undefined} onClick={()=>move(i)}>
        <span aria-hidden="true">{i+1}</span>{t}</button>)}
  </nav>
}

export function Formula({goals}){
  return <div className="formula"><div aria-label="加权效用"><i>U</i> =
    {goals.map((g,i)=><span key={i}>{Number(g.sign)===-1?"−":i?"+":""} <i>w<sub>{i+1}</sub></i> ×
      <span className="fraction"><span>{g.field||"待选字段"}</span><span>{g.scale||"待填尺度"}</span></span></span>)}</div>
    <small>各权重 ≥ 0，合计为 1。成本项取负，尺度须大于零。</small></div>
}

// Display only. Validation and all comparison counts come from Hub preview.
function readCSV(text){
  const rows=[],input=text.replace(/^\uFEFF/,"").replace(/\r\n?/g,"\n")+"\n";
  let field="",line=[],quoted=false;
  for(let i=0;i<input.length&&rows.length<=2000;i++){
    const c=input[i];
    if(c==='"'){
      if(quoted&&input[i+1]==='"'){field+=c;i++}else quoted=!quoted;
    }else if(!quoted&&(c===","||c==="\n")){
      line.push(field);field="";
      if(c==="\n"){if(line.length>1||line[0])rows.push(line);line=[]}
    }else field+=c;
  }
  const keys=rows.shift()||[];
  if(quoted||new Set(keys).size!==keys.length||rows.some(r=>r.length!==keys.length))return null;
  return rows.map((r,i)=>Object.fromEntries([["行号",i+2],...keys.map((k,j)=>[k,r[j]])]))
}
export function Draft({csv,goals}){
  const rows=React.useMemo(()=>readCSV(csv||""),[csv]);
  return rows?<><p className="muted">原表预览 · {rows.length} 行　有效比较与排除原因以预演为准</p>
    <Grid records={rows} goals={goals}/></>:<p role="alert">请检查重复列、引号或列数，再预演定位。</p>
}

export function Counts({data,goals}){
  const [tab,set]=useState(0);
  const rows=data.rows.map((r,i)=>({...r,行号:i+2}));
  const list=[["事件",new Set(rows.map(r=>r.事件)).size,rows],["有效比较",data.constraints.length,data.constraints.map(r=>({事件:r.event,实选:r.chosen,备选:r.other,原表行:r.rows,目标差:r.delta}))],
    ["排除说明",data.excluded.length,data.excluded],["留出事件",Object.keys(data.menus).length,rows.filter(r=>Object.hasOwn(data.menus,r.事件))]];
  return <><div className="study-counts" role="group" aria-label="预演资料分类">{list.map(([title,n],i)=><button key={title} aria-pressed={i===tab} onClick={()=>set(i)}>{title} <b>{n}</b></button>)}</div>
    <Grid key={tab} records={list[tab][2]} goals={goals}/></>
}
