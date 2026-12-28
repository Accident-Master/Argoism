import React,{useEffect,useRef,useState} from "react";
import "./researchDesk.css";

const labels={blocked:"核验受阻",unknown:"待对账",unpaired:"待配对",planning:"等待方案",draft:"草案",review:"待审阅",approved:"已批准",active:"执行阶段",paused:"已暂停",human:"人工接管",stopped:"已停止",archived:"已归档",revoked:"已撤销",planned:"计划中",claimed:"已领取",running:"计算中",waiting:"等待答复",done:"已执行",failed:"失败",cancelled:"已取消",skipped:"已跳过",reused:"已复用",pending:"待取",read:"已读",working:"处理中",completed:"已完成",rejected:"已拒绝"};
function phaseName(study){
 if(study.phase==="unpaired"&&(study.proposed||study.draft))return "待核对方案";
 if(study.phase==="active"&&study.completed)return "计算完成 · 待复审";
 return labels[study.phase];
}
function InstructionState({item}){
 const change=item.approved_revision,done=item.resolved_revision;
 const status=item.gate&&item.state==="completed"&&!done?"历史记录 · 未核实关联":
   item.gate&&change&&item.state==="working"?"变更获批 · 等待恢复":labels[item.state]||"已被替代";
 return <>{status}{item.gate&&done&&" · 采纳 R"+done}{item.resumed_revision&&" · R"+item.resumed_revision+" 恢复"}
 {item.gate&&item.revisions?.length>0&&<details><summary>修订轨迹</summary>
 {item.revisions.map(v=><div key={v.revision}>R{v.revision} · {v.adopted?"批准节点变更":!v.after?"移除":v.after===item.baseline?"撤回变更":"未关联"} · {v.submitter.slice(0,8)}</div>)}</details>}</>;
}
const verbs={goal:"收到研究目标",bind:"已委托拟案",plan:"更新方案",claim:"已领取",start:"已启动",run:"提交执行",request:"申请审批",approve:"已批准",done:"取得回执",heartbeat:"保持连接",progress:"进度更新",answer:"已答复",ack:"收到指令",ask:"待答复",failed:"执行异常"};
const engineName=e=>e==="join"?"汇合":e;
import {Papers,Bridge,Decision} from "./Bridge62.jsx";
import ResearchMap from "./ResearchMap.jsx";
import {Review,Publication} from "./Review61.jsx";

function Facts({a}){
 if(!a?.result||a.engine==="join")return null;
 const fact=x=>x===true?"成功":x===false?"失败":"未知";
 const issues=a.consistency?.errors||[];
 return <><p>进程{fact(a.process_ok)} · 结构{fact(a.structure_ok)} · {a.self_check==="blocked"?"程序自检阻断":a.self_check==="reported"?"程序自报通过":"自检未知"}</p>
 {issues.length>0&&<div role="status"><strong>统计一致性矛盾 · 仅供审计</strong><p>{issues[0]}</p></div>}
 {a.consistency?.status==="unverified"&&<p>统计依据不全 · 未核验</p>}</>
}
function frozen(b,revision){
 return b.changes?.find(c=>c.version===revision)?.plan;
}
function Results({b,pick}){
 const records=b.attempts||[],byReceipt=new Map(records.filter(t=>t.receipt).map(t=>[t.receipt,t]));
 const title=(rev,k)=>"R"+rev+" · "+(frozen(b,rev)?.nodes[k]?.title||k);
 return <>
 {b.instructions.map(i=>{
   const origin=byReceipt.get(i.receipt)?.revision??i.execution_revision??i.revision;
   return <div key={i.id}>{title(origin,i.node)} {i.receipt&&" · 结果 "+i.receipt.slice(0,8)}　{i.text} · <InstructionState item={i}/> {i.reason}</div>
 })}
 {records.length>0&&<div className="rd-results">
 <h2 tabIndex={-1} id="review-results">结果与限制</h2>
 {b.pending&&<p>拟议 R{b.revision+1} 尚未执行。以下仅展示已批准版本的记录。</p>}
 {records.filter(a=>!a.consistency?.errors.length&&!a.table&&b.state[a.node]?.attempt===a.id&&a.status==="done"&&a.engine!=="join"&&a.result).map(a=>{
   const plan=frozen(b,a.revision),caption=title(a.revision,a.node);
   return <section className="rd-result" key={a.id} data-revision={a.revision}>
    {b.pending?<strong>{caption}</strong>:<button onClick={()=>pick(a.node)}>{caption}</button>}
    <p>{Object.entries(a.result.payload).slice(0,6).map(([name,value])=>name+"　"+(typeof value==="object"?"见产物":String(value).length>80?"展开核对":String(value))).join("　·　")}</p>
    <small>执行口径 · {plan?.target}　{plan?.assumptions}　回执 {a.receipt.slice(0,8)}</small>
   </section>
 })}
 {Object.entries(b.released||{}).map(([ref,text])=>{
   const a=byReceipt.get(ref);
   return <p className="rd-release" key={ref}>已披露 · {a?title(a.revision,a.node):"来源待核对"} · {ref.slice(0,8)}　{text}</p>
 })}
 <p>投影 {b.rows} 行，实际样本与不确定性请核对各程序产物。未独立核验、未证明、未接纳，不能推断因果。</p>
 <h3>历次执行</h3>
 {records.map(a=>{
   const plan=frozen(b,a.revision);
   return <details key={a.id} className="rd-history"><summary>{title(a.revision,a.node)} · {labels[a.status]}　{a.receipt?.slice(0,8)}</summary>
    <Facts a={a}/><p>{plan?.target} · {plan?.assumptions}</p>
    <pre>{plan?.nodes[a.node]?.source||JSON.stringify(plan?.nodes[a.node]?.deps)}</pre>
    <pre>{JSON.stringify(a,null,2)}</pre></details>
 })}
 </div>}
 </>
}

export function ResearchDesk({api,initial,r5Bundle}){
 const [pilot,route]=useState(false),[agent,assign]=useState(""),[tab,switchTab]=useState("进展");
 const storage="rd62:"+new URLSearchParams(location.search).get("instance");
 const [id,open]=useState(initial||""),[catalog,set]=useState({}),[study,show]=useState(),
 [goal,edit]=useState(""),[note,write]=useState(""),[focus,pick]=useState(""),[busy,wait]=useState(false),
 [err,fail]=useState(""),[expanded,expand]=useState(""),[scope,limit]=useState(""),[confirmed,confirm]=useState(false);
 const [hide,collapse]=useState(false);
 const seq=useRef(0),lock=useRef(false);
 const call=(op,args={})=>api("/r6",{schema:"research.v1",op,...args});
 useEffect(()=>{open(initial||localStorage.getItem(storage)||"");route(false)},[initial]);
 function select(value){localStorage.setItem(storage,value);open(value);route(false)}
 useEffect(()=>{if(study?.id===id&&study?.plan&&!study.pending){
   const saved=localStorage.getItem(storage+id+study.revision);
   if(saved&&study.plan.nodes[saved])pick(saved)
 }},[id,study?.revision,study?.proposal]);
 useEffect(()=>{
   show(null);limit("");expand("");pick("");write("");fail("");confirm(false);
   let alive=true,timer,lastVersion=-1,tick=0,lastBlock;
   async function poll(){
     const v=++seq.current;
     try{
       if(lock.current){timer=setTimeout(poll,600);return}
       const full=!id||lastVersion<0||tick++%12===0;
       const cat=full?await call("discover"):null;
       const brief=!id||lastVersion<0?null:await call("brief",{id,after:lastVersion});
       const data=id&&(!brief||brief.version!==lastVersion||brief.blocked!==lastBlock)?await call("status",{id}):null;
       if(alive&&seq.current===v&&!lock.current){
         if(cat)set(cat);
         if(data){lastVersion=data.version;lastBlock=data.blocked;show(data)}
         else if(brief)show(s=>s?.version===brief.version?{...s,clock:brief.clock,clients:brief.clients,timing:brief.timing,unknown:brief.unknown}:s)
       }
     }catch(e){if(alive&&seq.current===v){lastVersion=-1;show(null);fail(e.message)}}
     if(alive)timer=setTimeout(poll,id?650:1800)
   }
   poll();return ()=>{alive=false;clearTimeout(timer)}
 },[id]);
 React.useLayoutEffect(()=>{confirm(false);write("");pick("")},[id,study?.proposal,study?.blocked]);
 React.useLayoutEffect(()=>{
    confirm(false);write("");
    if(study?.changes?.at(-1)?.changed.includes(focus)||!study?.plan?.nodes[focus])pick("");
 },[study?.revision]);
 async function send(op,args={}){
   if(lock.current)return;
   lock.current=true;wait(true);fail("");seq.current++;
   try{
    const result=await call(op,{id,version:study?.version||0,key:crypto.randomUUID(),...args});
    seq.current++;show(result);select(result.id);write("");confirm(false)
   }catch(e){fail(e.message)}finally{wait(false);lock.current=false}
 }
 const b=study?.id===id?study:null,p=b?.pending?.plan||b?.plan,nodes=p?.nodes||{},state=b?.pending?{}:b?.state||{};
 const keys=Object.keys(nodes),running=keys.filter(k=>state[k]?.status==="running"),
 k=nodes[focus]?focus:running[0]||b?.ready[0]||keys[0],n=nodes[k],st=state[k];
 const attempt=b?.attempts?.find(t=>t.id===st?.attempt);
 React.useLayoutEffect(()=>{write("");confirm(false)},[k,st?.attempt,st?.decision?.id]);
 const questions=Object.entries(b?.questions||{}),question=questions.find(([,z])=>!z.deferred)||questions[0];
 const [qk,q]=question||[],last=b?.events.filter(e=>!e.node||e.node===k).at(-1);
 const complete=!!b&&!b.pending&&keys.length>0&&keys.every(i=>["done","reused"].includes(state[i]?.status));
 const [paperBinding,readyPaper]=useState("");
 const paperId=b?[b.id,b.revision,b.clock?.generation].join(":"):"";
 const hasPaper=complete&&paperBinding===paperId&&b.delivery?.materials&&b.export_mode==="results";
 function jump(id){
    const el=document.getElementById(id);
    el?.scrollIntoView({block:"start"});el?.focus({preventScroll:true})
 }
 const active=b&&!b.blocked&&!["archived","revoked","stopped"].includes(b.phase);
 const btn=(name,op,data={},disabled=false)=><button disabled={busy||disabled} onClick={()=>send(op,{...data,expected_revision:b.revision})}>{name}</button>;
 if(pilot)return <section className="rd"><button onClick={()=>route(false)}>‹ 返回协同研究</button><Bridge {...{api,r5Bundle}}/></section>;
 return <section className="rd">
 <div className="hd-bar r1-bar">{id?<button onClick={()=>select("")}>‹ 返回研究列表</button>:<h1>协同研究</h1>}<button onClick={()=>route(true)}>受控面板试验</button><select aria-label="选择协同研究" disabled={busy} value={id} onChange={e=>select(e.target.value)}>
 <option value="">新建研究</option>{catalog.studies?.map(s=><option key={s.id} value={s.id}>{s.goal} · {s.id===id&&b?phaseName({...b,completed:complete}):phaseName(s)}</option>)}</select></div>
 {err&&<p role="alert">{err}</p>}
 {!id?<><div className="continue62"><h2>继续研究</h2>{catalog.studies?.slice(0,6).map(s=><button key={s.id} onClick={()=>select(s.id)}><span>{s.goal}</span><small>{phaseName(s)}　›</small></button>)}</div>
 {!catalog.studies?.length&&<p className="muted">可从受控面板试验开始，或指定一个已信任的拟案客户端。</p>}
 <h2>发起新研究</h2><select aria-label="拟案客户端" value={agent} onChange={e=>assign(e.target.value)}><option value="">自行委托</option>{catalog.clients?.filter(c=>c.trusted).map(c=><option key={c.id} value={c.id}>{c.alias}</option>)}</select><textarea placeholder="希望 Agent 研究什么？" value={goal} onChange={e=>edit(e.target.value)}/>
 <button className="primary" disabled={!goal.trim()||busy} onClick={()=>send("goal",{goal,agent})}>发起研究</button></>:!b?<p>读取研究…</p>:<>
 <div className="rd-intro"><div><h2 title={b.goal}>{b.goal.length>32?"研究 "+b.id.slice(0,8):b.goal}</h2>{b.goal.length>32&&<details><summary>研究目标全文</summary>{b.goal}</details>}
 <p role="status">{b.blocked&&b.phase!=="unpaired"?b.blocked:b.draft?"待核对方案":q?"等待答复":b.unknown?.length?"执行待对账":phaseName({...b,completed:complete})}
 {b.until&&<>　{b.pending?"方案预览":keys.filter(x=>["done","reused"].includes(state[x]?.status)).length+" / "+keys.length+" 已执行"}　剩 {b.limits.calls-b.spent} 次　{b.clock.remaining>0?"剩 "+Math.ceil(b.clock.remaining/60)+" 分钟":"已到期"}</>}</p></div>
 <div className="review-controls">
 {complete&&!b.blocked&&<button className="primary" onClick={()=>jump(hasPaper?"study-paper":"review-results")}>{hasPaper?"查看材料":"复核结果"}</button>}
 <Review secondary={complete&&!b.blocked} key={[id,b.proposal,b.revision,b.clock?.generation,b.blocked].join("-")} {...{b,call,send,catalog,busy,err}}/></div></div>
 {b.until&&<p className="rd-sub">{b.clock.mode==="auto"?"本机自动推进":"手动调度"}　{b.clients?.map(c=>c.alias+(c.recent?" 刚联络":" 未见近期请求")).join("、")}　{running.map(i=>nodes[i].title).join(" / ")}
 {b.clock.proposal_until&&!b.clock.started?"　拟案期 · 批准后计时 "+b.limits.seconds+" 秒":""}
 {b.clock.limited&&"　受计算许可截止时间限制"}{b.clock.remaining>0&&b.clock.remaining<=120&&"　即将到期，请核对续期"}</p>}
 {b.pending&&b.blocked&&btn("退回过期方案","reject",{note:"授权过期"})}
 {b.phase==="unpaired"&&b.draft&&<Decision key={id+b.version} {...{b,catalog,call,send,busy}}/>}
  {b.phase==="unpaired"&&!b.draft&&<form onSubmit={e=>{
    e.preventDefault();const f=new FormData(e.target);
    send("bind",{split:true,proposal_seconds:Number(f.get("proposal")),grant:f.get("grant"),agents:f.getAll("agents"),engines:f.getAll("engines"),scope,flexible:f.has("flexible"),
      methods:f.getAll("methods"),limits:Object.fromEntries(["seconds","calls","concurrency","retries","per_call"].map(x=>[x,Number(f.get(x))]))})
 }}>
 <h3>选择委托与数据</h3>
 {!catalog.clients?.length&&<p>待连接 · 在本机 research.v1 客户端执行 connect</p>}
 {catalog.clients?.map(c=><label key={c.id}><input type="checkbox" name="agents" value={c.id} defaultChecked={catalog.clients.length===1}/>{c.alias} · {c.id.slice(0,10)}</label>)}
 <select name="grant" required defaultValue={catalog.sources?.length===1?catalog.sources[0].grant_id:""}><option value="">选择已有计算许可</option>{catalog.sources?.map(a=><option value={a.grant_id} key={a.grant_id}>{a.dataset_name} V{a.version} · {a.allowed_columns.join("、")}</option>)}</select>
 <input required placeholder="研究范围、对象和验收要求" value={scope} onChange={e=>limit(e.target.value)}/>
 {["Python","Stata"].map(x=><label key={x}><input type="checkbox" name="engines" value={x}/>{x}</label>)}
 <label><input type="checkbox" name="flexible"/>允许探索中修改失败程序、追加检查</label>
 <div className="rd-actions">{Object.entries({proposal:["提案秒数",1800],seconds:["计算秒数",3600],calls:["调用次数",8],concurrency:["并发",2],retries:["重试",1],per_call:["单次秒数",60]}).map(([key,[t,v]])=><label key={key}>{t}<input name={key} type="number" required defaultValue={v}/></label>)}</div>
 <details><summary>可选方法指导</summary>{catalog.methods?.map(m=><label key={m.id}><input name="methods" type="checkbox" value={m.id}/>{m.name}</label>)}</details>
 <p>仅本机计算 · 费用上限 0 · 委托只读元数据和人工披露摘要</p><button disabled={busy} className="primary">委托拟案</button>
 </form>}
 {active&&q&&<section className="rd-card"><h3>{q.text}</h3>{q.deferred&&expanded!==q.id?<button onClick={()=>expand(q.id)}>继续处理</button>:<>
 <p>{q.impact} · 建议 {q.recommendation}</p>
 {["保留方案","要求修订","拒绝"].map((t,i)=><React.Fragment key={t}>{btn(t,"answer",{question:q.id,node:qk,choice:["keep","revise","reject"][i]})}</React.Fragment>)}
 <button onClick={()=>{expand("");send("defer",{question:q.id,node:qk})}}>稍后处理</button></>}</section>}
 {b.scope&&<details><summary>计划全文与执行许可</summary><p>{b.goal}</p><p>{p?.target}</p><p>{p?.assumptions}</p><p>{b.scope} · {b.engines.join(" / ")} · 仅限本机 · {new Date(b.until).toLocaleString()} 到期</p>
 {b.timing&&<p>首轮拟案 {b.timing.proposal??"—"} 秒 · 等待审批 {b.timing.review??"—"} 秒 · 首次排队 {b.timing.queue??"—"} 秒 · 已结算计算（并行去重）{b.timing.engine_wall} 秒 · 总历时 {b.timing.wall} 秒</p>}
 <pre>{JSON.stringify({clock:b.clock,protocol:p?.protocol,proof:b.proof,renewals:b.renewals,fields:b.fields,methods:b.methods,budget:b.limits},null,2)}</pre></details>}
 {p&&<>
 <div id="study-map" tabIndex={-1} className={"rd-grid"+(hide?" rd-hide":"")}>
 <ResearchMap nodes={nodes} state={state} selected={k} pick={x=>{pick(x);localStorage.setItem(storage+id+b.revision,x);collapse(false);if(matchMedia("(max-width:1180px)").matches&&!document.fullscreenElement)requestAnimationFrame(()=>jump("study-side"))}} labels={labels} revision={id+":"+b.revision+":"+b.proposal} live={b.phase==="active"&&!b.blocked}/>
 <button className="rd-side" onClick={()=>collapse(!hide)}>{hide?"显示详情":"收起详情"}</button>
  <aside tabIndex={-1} id="study-side"><button className="back-map" onClick={()=>jump("study-map")}>↑ 返回分叉图</button><div className="tabs62">{["进展","对话","证据"].map(t=><button aria-pressed={tab===t} key={t} onClick={()=>switchTab(t)}>{t}</button>)}</div>
 {tab==="对话"?<><p>最近回应　{b.events.filter(e=>b.agents.includes(e.actor)&&["ack","plan","draft","ask"].includes(e.action)).at(-1)?.at?.slice(11,19)||"暂无"}</p>
 {b.instructions.map(i=><div className="instruction" key={i.id}>R{i.revision}　{i.node||"全局"} · <InstructionState item={i}/><br/>{i.text} {i.reason}</div>)}
 {active&&!b.pending&&<><input value={note} placeholder="研究意见" onChange={e=>write(e.target.value)}/>{btn("发给研究","instruct",{note},!note)}{btn("发给节点","instruct",{note,node:k},!note)}</>}</>:tab==="证据"?<><Facts a={attempt}/><details><summary>当前代码与回执</summary><pre>{JSON.stringify({source:n?.source,receipt:attempt?.receipt,revision:attempt?.revision},null,2)}</pre></details></>:n&&<><h2>{n.title}</h2><p>{b.unknown?.includes(k)?"状态未知，请先对账":st?.blocked||attempt?.diagnostic||labels[st?.status]}　{n.engine}</p>
 <Facts a={attempt}/>
 {active&&b.phase==="active"&&!b.pending&&<section>
 <details><summary>查看影响</summary>{Object.keys(nodes).filter(i=>{const uses=j=>j===k||Object.keys(nodes[j].deps).some(uses);return uses(i)}).map(i=>nodes[i].title).join(" → ")}</details>
 {b.holds?.[k]?btn("恢复分支","resume_branch",{node:k}):btn("暂停后续","hold",{node:k})}
 {b.holds?.[k]&&<p>{st?.status==="running"?"已请求 · 等待在途回执":"后续已暂停"}</p>}
 <details><summary>提议修改</summary><textarea placeholder="调整要求" value={note} onChange={e=>write(e.target.value)}/>{btn("暂停并发送","revise",{node:k,note},!note)}</details></section>}
 <details><summary>任务与判据</summary><p>{n.question} · {n.success}</p><p>种子 {n.seed}　超时 {n.seconds} 秒</p></details>
 {b.pending?<p>方案预览 · 无执行结果</p>:<p>{last?.note||verbs[last?.action]||labels[last?.action]||last?.action}　{last?.at&&new Date(last.at).toLocaleTimeString()}</p>}
 {st?.worker&&<p>{b.clients?.find(c=>c.id===st.worker)?.alias||"本机执行器"} · {labels[st.status]} {st.obsolete&&" · 上版产物已过期"}</p>}
 {focus&&<button onClick={()=>pick("")}>回到当前</button>}
 <details><summary>程序与输入</summary><pre>{n.source||JSON.stringify(n.deps)}{"\n"}{b.input}</pre></details>
 {st?.blocked&&<p role="status">{st.blocked}</p>}
 {st?.decision&&<div key={st.decision.id}>
 <p>Owner · R{st.decision.revision} · {new Date(st.decision.at).toLocaleString()}</p>
 {active&&st.decision.action!=="reconcile"&&["active","approved"].includes(b.phase)&&<details><summary>恢复已停止的工作</summary>
 <p>恢复后可重新领取，影响范围包括 {st.impact.map(x=>nodes[x].title+" ("+x+")").join("、")}。仍受其他依赖及预算限制。</p>
 <label><input type="checkbox" checked={confirmed} onChange={e=>confirm(e.target.checked)}/>已核对当前程序与影响</label>
 {btn("确认恢复此节点","restore",{node:k,confirm:true,decision:st.decision.id,impact:st.impact},!confirmed)}
 </details>}</div>}
 {b.attempts.filter(a=>a.id===st?.attempt).map(a=><details key={a.id}><summary>R{a.revision} · {frozen(b,a.revision)?.nodes[k]?.title} · {labels[a.status]} · {a.diagnostic}</summary><pre>{JSON.stringify(a,null,2)}</pre>
 {b.candidates?.[a.id]?<p>已登记候选 · {b.candidates[a.id].slice(0,8)}</p>:active&&!b.pending&&a.engine!=="join"&&["done","failed"].includes(a.status)&&btn("保存此尝试为候选方法","candidate",{node:k,attempt:a.id,execution_revision:a.revision,receipt:a.receipt,note},!note)}
 </details>)}
 {active&&n.optional&&st?.status==="planned"&&!b.pending&&btn("跳过","skip",{node:k})}
 {active&&st?.status==="planned"&&!b.pending&&btn("取消未开始节点","cancel",{node:k})}
 {b.unknown?.includes(k)&&!["archived","revoked","stopped"].includes(b.phase)&&<>
 <input value={note} onChange={e=>write(e.target.value)} placeholder="对账记录与依据"/>
 {btn("确认未知并隔离此分支","reconcile",{node:k,note,attempt:st.attempt,confirm:true},!note.trim())}</>}
 </>}</aside></div></>}
 {b.delivery?.materials&&!b.blocked&&!b.pending&&b.export_mode==="results"&&<Papers key={paperId} onReady={ok=>readyPaper(ok?paperId:"")} type="study" {...{api,id}}/>}
 <details><summary>研究控制与批注</summary>{active&&<><div className="rd-actions">
 {b.phase==="active"&&btn("暂停","pause")}{["active","paused"].includes(b.phase)&&btn("接手","take")}
 {["paused","human"].includes(b.phase)&&btn("交回 Agent","return")}
 {b.phase==="active"&&keys.every(x=>["done","reused","cancelled","failed","skipped"].includes(state[x]?.status))&&btn("归档","archive")}
 {btn("停止","stop")}{btn("撤销委托","revoke")}</div>
 {!b.pending&&<><input value={note} onChange={e=>write(e.target.value)} placeholder="研究意见或审核摘要"/>
 {btn("发送研究意见","instruct",{note},!note)}
 {st&&btn("发给当前节点","instruct",{note,node:k},!note)}
 {st?.receipt&&btn("批注此结果","instruct",{note,node:k,receipt:st.receipt,execution_revision:attempt?.revision},!note)}
 {st?.receipt&&btn("披露摘要给委托","release",{node:k,receipt:st.receipt,execution_revision:attempt?.revision,summary:note},!note)}
 </>}

 </>}
 </details><Publication b={b} api={api} fail={fail}/>
 <Results b={b} pick={pick}/>
 <details><summary>版本与事件</summary><pre>{JSON.stringify([b.changes,b.events],null,2)}</pre></details>
 </>}</section>
}
