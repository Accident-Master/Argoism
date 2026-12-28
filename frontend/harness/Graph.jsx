import React,{useState,useRef,useEffect} from "react";
import {Icon} from "../desktop/icons.jsx";

const roles={computation:"计算",model:"模型代理",rules:"托管规则",delegate:"受托客户端",provider:"外部模型",human:"负责人",archive:"归档",merge:"汇合"};
export const states={revision:"需新修订",active:"进行中",complete:"已归档",revoked:"已撤销",expired:"已停止",waiting:"等待依赖",running:"执行中",done:"已完成",external:"等待委托",pausing:"请求暂停",paused:"已暂停",cancelled:"已取消",cancelling:"请求取消",unknown:"待对账",blocked:"需要判断",failed:"失败"};
const names={root:"研究调度",synthesis:"诊断汇合","probe:menu":"菜单诊断","probe:scale":"尺度诊断","probe:quality":"质量诊断",dispatch:"任务分派",summary:"模型解读",metrics:"统计扩展",finite:"有限排序","weights:0":"权重识别",python:"独立回代",lean:"Lean 证明",report:"报告归档",review:"口径核对",ols:"回归分析"};
export const title=k=>names[k]||(k.startsWith("weights:")?"误差 "+k.slice(8):k.startsWith("scenario:")?"情景 "+(+k.slice(9)+1):k);
const icon=k=>({root:"branch",report:"book",metrics:"grid",python:"check",lean:"check",finite:"layers",review:"edit"}[k]||"table");
const verbs={tool_selected:"调用工具",direct:"指定操作",resolve:"负责人决定",preview_verified:"核对预演",approved:"批准",frozen:"冻结",claimed:"领取任务",auto_retry:"自动重试",guide:"追加指令",pause:"请求暂停",cancel:"请求取消",resume:"继续",reconcile:"重启对账",spawn:"启动进程",exit:"进程退出",client:"客户端",retry:"重试",dispatch:"外部提交",stream:"模型回复",stopped:"停止",twfe_evaluated:"双引擎核对"};
const value=x=>String(x).split("/").reduce((a,b)=>a/Number(b));
const issues=["revision","blocked","unknown","failed","cancelled","paused"];

export function Timeline({run,node}){
  return <ol className="hd-time">{run.events.filter(e=>!node||node==="root"||node===e.node).map(e=>
    <li key={e.seq}><small>#{e.seq}</small><time>{e.at.slice(11,23)} UTC</time><b>{title(e.node||"root")}</b>
      <span>{verbs[e.verb]||states[e.verb]||e.verb}　{e.note}</span></li>)}</ol>
}

function Detail({run,k,command,busy,close}){
  const [note,set]=useState("");
  const n=run.state.nodes[k],a=run.results[k],s=n?.state;
  const action=(verb,label)=><button disabled={busy} onClick={()=>command(verb,k)}>{label}</button>;
  return <aside className="hd-detail" aria-label="分支详情">
    <div className="hd-bar"><h3>{title(k)}</h3><button aria-label="关闭详情" className="push" onClick={close}><Icon name="close" size={16}/></button></div>
    {n&&<>
      <p>{roles[n.kind]} · {states[s]} · 已尝试 {n.attempt} / {run.plan.limits.attempts} 次
        {n.end&&" · "+(Date.parse(n.end)-Date.parse(n.start))+" ms"}</p>
      {n.error&&<p className="hd-warning">{n.error}</p>}
      <p>依赖　{n.deps.map(title).join("、")||"已批准计划"}</p>
      {n.paid&&<p>调用已预留费用，不能安全暂停或重投。结果未知须先对账。</p>}
      {s==="revision"&&<p>关闭详情后选择「基于此计划修订」重新预演。</p>}
      {run.state.phase==="active"&&!n.paid&&s!=="revision"&&<>
        <div className="hd-bar">
          {!(run.plan.protocol===3&&k==="lean")&&["waiting","running","blocked"].includes(s)&&action("pause","暂停")}
          {s==="paused"&&action("resume","继续")}
          {run.plan.protocol!==3&&["failed","cancelled"].includes(s)&&n.attempt<run.plan.limits.attempts&&action("retry","重试")}
          {run.plan.protocol!==3&&["waiting","running","blocked","paused"].includes(s)&&action("cancel","取消分支")}
        </div>
        {s!=="done"&&s!=="unknown"&&<><textarea aria-label="分支指令" placeholder="写下批注或核对理由" value={note} onChange={e=>set(e.target.value)}/>
          <div className="hd-bar">
            <button disabled={busy||!note.trim()} onClick={()=>{command("guide",k,note);set("")}}>保存批注</button>
            {s==="blocked"&&<>
              <button className="primary" disabled={busy||!note.trim()} onClick={()=>command("resolve",k,note,"retain")}>确认保留排除</button>
              <button disabled={busy||!note.trim()} onClick={()=>command("resolve",k,note,"revise")}>要求改口径</button>
            </>}
          </div>
          {s==="blocked"&&<details><summary>本次待核对的排除记录</summary><pre>{JSON.stringify(run.plan.spec.data.excluded,null,2)}</pre></details>}
          {["waiting","paused"].includes(s)&&run.plan.directives?.[k]?.includes("vertices")&&
            <button disabled={busy||!!n.direction} onClick={()=>command("direct",k,"","vertices")}>{n.direction?"将核验全部返回顶点":"追加全部顶点核验"}</button>}
          {["waiting","paused"].includes(s)&&run.plan.directives?.[k]?.includes("appendix")&&
            <button disabled={busy||!!n.direction} onClick={()=>command("direct",k,"","appendix")}>{n.direction?"将生成核验附录":"追加核验附录"}</button>}
          </>}
      </>}
      {n.instructions.map((v,i)=><p key={i}>批注 · {v}</p>)}
      {n.decision&&<p>决定 · {n.decision.choice==="retain"?"保留排除":"另建修订"} · {n.decision.reason}</p>}
      {a?<details open><summary>产物与用量</summary><pre>{JSON.stringify(a,null,2)}</pre></details>:<p>尚无工具产物</p>}
    </>}
    <details><summary>输入、身份与锁</summary><pre>{JSON.stringify({node:n,binding:run.plan.spec.binding,engine:run.plan.engine,environment:run.plan.spec.environment,limits:run.plan.limits},null,2)}</pre></details>
    <Timeline run={run} node={k}/>
  </aside>
}

export function Graph({run,command,busy}){
  const nodes=run.state.nodes,keys=Object.keys(nodes);
  const [selection,select]=useState(""),[zoom,scale]=useState(1),[move,pan]=useState([0,0]);
  const [fold,toggle]=useState(keys.length>9),[tree,change]=useState(false);
  const area=useRef(),drag=useRef();
  const [size,resize]=useState(900);
  useEffect(()=>{const observer=new ResizeObserver(entries=>resize(entries[0].contentRect.width));observer.observe(area.current);return ()=>observer.disconnect()},[]);
  const issue=keys.find(k=>issues.includes(nodes[k].state));
  const columns=[["root"]];
  function depth(k){
    return tree?1:1+Math.max(0,...nodes[k].deps.map(depth))
  }
  for(const k of keys){
    const i=depth(k);
    (columns[i]??=[]).push(k)
  }
  const shown=columns.map(group=>fold&&group.length>2?[group.find(k=>issues.includes(nodes[k].state))||group[0]]:group);
  const height=Math.max(size<720?255:320,Math.min(size<800?450:565,Math.max(...shown.map(x=>x.length))*(size<720?68:88)+55));
  const dim=[columns.length*224-50,Math.max(...shown.map(x=>x.length))*88-20];
  const base=Math.max(.72,Math.min(1.1,(size-52)/dim[0],(height-52)/dim[1]));
  const z=base*zoom;
  const positions={};
  shown.forEach((group,i)=>group.forEach((k,j)=>positions[k]=[224*i,(dim[1]-group.length*88+20)/2+j*88]));
  function focus(k){
    const p=positions[k];
    if(p)pan([(dim[0]/2-p[0]-87)*z,(dim[1]/2-p[1]-34)*z]);
  }
  const click=k=>{
    select(k);
    if(size<750)focus(k);
    requestAnimationFrame(()=>area.current?.parentElement.querySelector(".hd-detail button")?.focus({preventScroll:true}))
  };
  const close=()=>{
    select("");
    area.current?.querySelectorAll("button")[Object.keys(positions).indexOf(selection)]?.focus({preventScroll:true})
  };
  const reset=()=>{pan([0,0]);scale(1)};
  return <>
    {issue&&selection!==issue&&<button className="hd-warning" onClick={()=>click(issue)}>{title(issue)} · {states[nodes[issue].state]}　{nodes[issue].error||"打开分支处理"}</button>}
    <section className="hd-map" onKeyDown={e=>{if(e.key==="Escape")close()}}>
      <div className="hd-bar hd-tools">
        <button onClick={()=>{change(!tree);reset()}}><Icon name="branch" size={16}/>{tree?"Agent 层级":"任务依赖"}</button>
        <button disabled={!columns.some(x=>x.length>2)} onClick={()=>{toggle(!fold);reset()}}>{fold?"展开阶段":"折叠阶段"}</button>
        <button className="push" disabled={zoom<=.6} aria-label="缩小" onClick={()=>scale(v=>Math.max(.6,v-.15))}>−</button>
        <button onClick={reset} aria-label="适应画布">{Math.round(zoom*100)}%</button>
        <button disabled={zoom>=2} aria-label="放大" onClick={()=>scale(v=>Math.min(2,v+.15))}><Icon name="plus" size={16}/></button>
        <button aria-label="聚焦选择" onClick={()=>focus(selection||"root")}><Icon name="expand" size={16}/></button>
      </div>
      <div ref={area} className="hd-plane" style={{height}} onPointerDown={e=>{
        if(e.target.closest("button"))return;
        drag.current=[e.clientX-move[0],e.clientY-move[1]];e.currentTarget.setPointerCapture(e.pointerId)
      }} onPointerMove={e=>{if(drag.current)pan([e.clientX-drag.current[0],e.clientY-drag.current[1]])}}
        onLostPointerCapture={()=>drag.current=null} onPointerUp={()=>drag.current=null}
        onKeyDown={e=>{
          if(e.key==="Escape")select("");
          if(!e.key.startsWith("Arrow"))return;
          e.preventDefault();const all=Object.keys(positions),i=all.indexOf(e.target.dataset.task),k=all[(i+(/Right|Down/.test(e.key)?1:-1)+all.length)%all.length];
          area.current.querySelectorAll("button")[all.indexOf(k)].focus({preventScroll:true});focus(k)
        }}>
        <div className="hd-board" style={{transform:"translate("+((size-dim[0]*z)/2+move[0])+"px,"+((height-dim[1]*z)/2+move[1])+"px) scale("+z+")"}}>
          <svg aria-hidden="true" width={dim[0]} height={dim[1]}>
            {Object.entries(positions).flatMap(([k,[x,y]])=>{
              if(k==="root")return [];
              const deps=tree||!nodes[k].deps.length?["root"]:nodes[k].deps;
              // Draw only immediate dependencies. Detail retains the complete frozen DAG.
              const direct=deps.filter(d=>!deps.some(other=>nodes[other]?.deps.includes(d)));
              return [...new Set(direct.map(d=>positions[d]?d:shown[depth(d)][0]))].map(d=>{
                const [u,v]=positions[d];
                const skip=x-u>224;
                const path=skip?"M"+(u+174)+" "+(v+34)+" h9 q7 0 7 -7 V-3 q0 -7 7 -7 H"+(x-23)+" q7 0 7 7 V"+(y+27)+" q0 7 7 7 H"+x:
                  "M"+(u+174)+" "+(v+34)+" C"+(u+205)+" "+(v+34)+" "+(x-31)+" "+(y+34)+" "+x+" "+(y+34);
                return <path key={d+k} d={path} className={selection===k||selection===d?"lit":""}/>
              })
            })}
          </svg>
          {Object.entries(positions).map(([k,[x,y]])=>{
            const state=nodes[k]?.state||run.state.phase,i=k==="root"?0:depth(k),group=columns[i],merged=shown[i].length<group.length;
            return <button key={k} data-task={k} data-state={state} aria-pressed={selection===k} className="hd-node"
              style={{left:x,top:y}} onClick={()=>{if(merged){toggle(false);reset()}else click(k)}}>
              <Icon name={icon(k)} size={21}/><span>{merged?group.length+" 个并行任务":title(k)}
                <small>{merged?group.filter(d=>nodes[d].state==="done").length+" 已完成":(roles[nodes[k]?.kind]?roles[nodes[k].kind]+" · ":"")+states[state]}</small></span>
            </button>
          })}
        </div>
      </div>
      {selection&&<Detail key={selection} {...{run,command,busy}} k={selection} close={close}/>}
    </section>
    <div className="hd-bar hd-index">{keys.map(k=><button key={k} onClick={()=>click(k)}>{title(k)}</button>)}</div>
  </>
}

export function Results({run,full,open}){
  const r=run.results,a=r["weights:0"],spec=run.plan.spec,stats=run.plan.intent?.method==="scores";
  return <section className="hd-results">
    <div className="hd-head"><h2>研究发现</h2><span>{spec.config.synthetic?"虚构练习":"公开资料"} · {stats?spec.data.rows.length+" 行原始分数":spec.data.constraints.length+" 项比较 · "+spec.data.excluded.length+" 条排除"}</span></div>
    {stats?(r.metrics?null:<p>等待列统计返回结果</p>):!a?<p>等待权重识别返回结果</p>:<>
      <p>{a.status}　{r.finite?.status&&"有限排序"+r.finite.status}　{r.python?.status}　{r.lean&&(run.changed?"历史证明":r.lean.status)}</p>
      {a.bounds.map((b,i)=><div className="hd-interval" key={i}><span>{spec.config.goals[i].field}</span>
        <div><i style={{left:100*value(b.low)+"%",width:100*(value(b.high)-value(b.low))+"%"}}/></div>
        <strong>{b.low} – {b.high}</strong></div>)}
      {a.conflict&&<p className="hd-warning">冲突比较　{a.conflict.map(x=>x.event).join("、")}</p>}
      {Object.entries({...a.predictions,...a.counter}).map(([k,item])=><p key={k}>{k} · {a.counter[k]?"反事实":"集合预测"}　{item.possible.join("、")}</p>)}
    </>}
    {r.metrics&&<><h3>{r.metrics.manifest.name}</h3>{r.metrics.values.map((v,i)=><div key={i} className="hd-interval">
      {r.metrics.fields?.[i]||spec.config.goals[i].field}{r.metrics.manifest.view==="bars"?<meter min={Math.min(0,...r.metrics.values.map(value))} max={Math.max(1,...r.metrics.values.map(value))} value={value(v)}/>:<span/>}<strong>{v}</strong></div>)}</>}
    {r.synthesis&&<><h3>本地模型诊断</h3>{Object.keys(r.synthesis.evidence).map(k=><p key={k}>{title("probe:"+k)}　{r["probe:"+k].status}</p>)}</>}
    {a&&<details><summary>对照误差范围与联合解</summary>
      {Object.entries(r).filter(([k])=>k.startsWith("weights:")).map(([k,w])=>
        <div key={k}><h3>{title(k)} · {w.status}</h3>{w.bounds.map((b,i)=>
          <p key={i}>{spec.config.goals[i].field}　[{b.low}, {b.high}]　端点见证　({b.left.join(", ")})　({b.right.join(", ")})</p>)}</div>)}
    </details>}
    {full&&<>
      <h3>研究报告 · 未接纳</h3><pre>{r.report?.text||"等待依赖汇合"}</pre>
      {spec.binding.dataset&&<button onClick={()=>open(spec.binding.snapshot)}>查看原表</button>}
      <details><summary>决策原表与行号</summary><pre>{spec.config.csv.trim().split("\n").map((line,i)=>(i+1)+"　"+line).join("\n")}</pre></details>
      {!stats&&<details><summary>比较依据与排除</summary><pre>{JSON.stringify([spec.data.constraints,spec.data.excluded],null,2)}</pre></details>}
      <details><summary>研究产物、反例与证明代码</summary><pre>{JSON.stringify(r,null,2)}</pre></details>
    </>}
  </section>
}
