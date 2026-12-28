import React,{useRef,useState} from "react";
const date=t=>new Date(t).toLocaleString();
function Modal({label,children,secondary}){
 const ref=useRef();
 return <><button className={secondary?"renew-secondary":"primary"} onClick={()=>ref.current.showModal()}>{label}</button>
 <dialog className="rd-modal" ref={ref}><header><h2>{label}</h2><button onClick={()=>ref.current.close()}>关闭</button></header>{children}</dialog></>
}
function impact(b,preview,k,v){
 const s=b.state[k];
 if(b.unknown.includes(k))return "需人工对账";
 if(v==="planned"||v==="claimed"){
   if(s.blocked)return s.blocked;
   if(preview.dispatch!=="auto")return "等待手动领取";
   const queue=Object.keys(preview.impact).filter(i=>["planned","claimed"].includes(preview.impact[i])&&!b.state[i].blocked);
   const slots=b.limits.concurrency-Object.values(preview.impact).filter(x=>x==="running").length;
   return queue.indexOf(k)<slots?"续期后自动执行":"排队等待";
 }
 return ({done:"已完成",reused:"已复用",failed:"需修复",blocked:"需人工核对",waiting:"等待答复",running:"正在执行",cancelled:"已取消",skipped:"已跳过"})[v]||"需人工核对";
}
export function Review({b,send,call,catalog,busy,err,secondary}){
 const [confirmed,confirm]=useState(false),[auto,setAuto]=useState(true),[note,write]=useState(""),[preview,set]=useState(null),[error,fail]=useState("");
 const p=b.pending?.plan,c=b.clock;
 const missing=b.missing?.join("、");
 if(!b.until)return null;
 const limits=<p>{b.name}　{b.rows} 行 · {b.engines.join(" / ")} · 仅本机 · 费用 0<br/>{b.scope} · {b.flexible?"允许探索修正":"程序冻结"}<br/>
 执行 {b.limits.seconds} 秒 · 调用 {b.spent}/{b.limits.calls} · 并发 {b.limits.concurrency} · 单次 {b.limits.per_call} 秒 · 重试 {b.limits.retries} 次<br/>计算许可截止 {date(c.data_until)}。超出许可、预算或改变口径时停止。</p>;
 if(p&&b.phase==="review"&&!b.blocked)return <Modal label="审阅并批准">
  <h3>{b.goal}</h3>{limits}<p>批准后最晚执行至 {date(c.started||!c.proposal_until?b.until:Math.min(Date.parse(c.data_until),Date.parse(c.server)+1000*b.limits.seconds))}</p>
  <strong>研究目标</strong><p>{p.target}</p>
  <details open={p.assumptions.length<=220}><summary>关键假设 · 展开核对全文</summary>
    {p.assumptions.split(/\n+|(?<=。)/).filter(Boolean).map((s,i)=><p key={i}>{s}</p>)}</details>
  <strong>本次变更</strong><p>沿用 {Object.keys(p.nodes).filter(k=>!b.pending.changed.includes(k)&&["done","reused"].includes(b.state[k]?.status)).join("、")||"无"}　移除 {b.pending.removed.join("、")||"无"}　追加预算 0</p><p>{b.pending.reason} · {b.pending.changed.concat(b.pending.removed).join("、")}</p>
  {Object.entries(p.nodes).map(([id,n])=><details key={id}><summary>{n.title} · {n.engine} · {n.seconds} 秒</summary>
  <p>{n.question} · {n.success}</p><pre>{n.source||JSON.stringify(n.deps)}</pre></details>)}
  <details><summary>完整程序差异、协议与预算</summary><pre>{JSON.stringify(b.pending,null,2)}</pre></details>
  {missing&&<p>协议尚缺 · {missing}</p>}
  <label><input type="checkbox" checked={auto} onChange={e=>setAuto(e.target.checked)}/>批准后由本机自动执行，Agent 离线时继续</label>
  <footer>{err&&<p role="alert">{err}</p>}<label><input type="checkbox" checked={confirmed} onChange={e=>confirm(e.target.checked)}/>已核对 R{b.revision+1} 的范围、程序、假设与预算</label>
  <div className="rd-actions"><input value={note} onChange={e=>write(e.target.value)} placeholder="退回原因"/>
  <button disabled={!note.trim()||busy} onClick={()=>send("reject",{note})}>退回修改</button>
  <button disabled={!confirmed||busy} className="primary" onClick={()=>send("approve",{confirm:true,digest:b.proposal,auto})}>{auto?"批准并执行":"仅批准"}</button></div></footer>
 </Modal>;
 if(["stopped","archived","revoked"].includes(b.phase)||!b.can_read)return null;
 return <Modal secondary={secondary} label={b.blocked?"重新授权":"延长授权"}>
 {limits}<p>当前截止 {date(b.until)} · {b.clients?.map(x=>x.alias+" "+x.id.slice(0,8)).join("、")}</p>
 <form onChange={()=>set(null)} onSubmit={async e=>{
   e.preventDefault();const f=new FormData(e.target);fail("");
   try{set(await call("renew_preview",{id:b.id,seconds:Number(f.get("seconds")),reason:f.get("reason"),grant:f.get("grant"),dispatch:f.has("auto")?"auto":"manual"}))}
   catch(ex){fail(ex.message)}
 }}>
 <label>追加秒数 <input required type="number" name="seconds" defaultValue={3600} min={1} max={86400}/></label>
 <input required name="reason" placeholder="续期原因"/>
 <select name="grant"><option value="">沿用当前许可</option>{catalog.sources?.filter(x=>x.snapshot_id===b.asset.snapshot_id).map(x=><option value={x.grant_id} key={x.grant_id}>{x.dataset_name} · {x.grant_id.slice(0,8)} · {date(x.expires_at)}</option>)}</select>
 {["active","approved"].includes(b.phase)&&<label><input type="checkbox" name="auto"/>续期并自动推进剩余任务</label>}
 <button>预演影响</button></form>
 {b.pending&&<p>请先退回待审方案。</p>}
 {preview&&<><p>新期限 {date(preview.until)} · {preview.dispatch==="auto"?"自动继续":"手动领取"}，不增加次数</p>
 {Object.entries(preview.impact).map(([k,v])=><p key={k}>{b.plan.nodes[k].title}　{impact(b,preview,k,v)}</p>)}
 <button className="primary" disabled={busy} onClick={()=>send("renew",{seconds:preview.seconds,grant:preview.asset.grant_id,issued:preview.issued,reason:preview.reason,
 digest:preview.digest,generation:preview.generation,expected_revision:preview.revision,confirm:true,dispatch:preview.dispatch})}>确认续期</button></>}
 <p role="alert">{error||err}</p></Modal>
}

export function Publication({b,api,fail}){
 const [chart,toggle]=useState(false),[style,choose]=useState("academic"),[busy,wait]=useState(false);
 const tables=b.attempts?.filter(a=>a.table&&b.state[a.node]?.attempt===a.id&&["done","reused"].includes(b.state[a.node].status))||[];
 const audit=b.export_mode==="audit";
 if((!tables.length&&!audit)||b.pending)return null;
 async function download(){
   wait(true);
   try{
     const r=await api("/r6/package",{id:b.id,version:b.version,revision:b.revision,confirm:true,style});
     const a=document.createElement("a");
     a.href=URL.createObjectURL(new Blob([Uint8Array.from(atob(r.data),c=>c.charCodeAt(0))],{type:"application/zip"}));
     a.download=r.name;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),30000)
   }catch(e){fail(e.message)}finally{wait(false)}
 }
 return <section className="rd-pub"><div className="rd-actions"><h2>{audit?"不完整研究 · 仅供审计":"研究材料"}</h2>
 {tables.length>0&&<button onClick={()=>toggle(!chart)}>{chart?"查看表格":"查看图形"}</button>}<select value={style} onChange={e=>choose(e.target.value)}>
 <option value="academic">通用学术</option><option value="journal">工业技术经济 · 参考稿</option></select>
 <button disabled={busy||!!b.blocked||!b.export_mode||b.delivery&&!b.delivery.export} onClick={download}>{audit?"导出本机审计包":"导出本机复审包"}</button></div>
 {audit&&<p>{tables.length?"仅含可核对的部分图表。":"无合格图表。"}保留各节点状态、来源和受阻原因。</p>}
 {tables.map(a=>{
 const t=a.table, cols=[...new Set(t.rows.flatMap(row=>Object.keys(row)))],lo=Math.min(0,...t.points.map(x=>x[2]??x[1])),hi=Math.max(0,...t.points.map(x=>x[3]??x[1])),x=v=>200+420*(v-lo)/(hi-lo||1);
 return <article key={a.id}><strong>{t.title}（{t.unit}）</strong><p>{String(t.context["可审阅摘要"]||"").length>80?t.points.length+" 项结果，完整说明见核验依据":String(t.context["可审阅摘要"]||"")}</p><details><summary>样本与核验依据</summary><pre>{JSON.stringify(t.context,null,2)}</pre></details>
 {chart?<svg viewBox={"0 0 760 "+(60+t.points.length*34)}>{t.points.map(([label,v,l,h],i)=><g key={i} transform={"translate(0,"+(i*34+20)+")"}>
 <text x="0" y="4"><title>{label}</title>{label.length>12?"表中第 "+(i+1)+" 项":label}</text>{l!=null&&<line x1={x(l)} x2={x(h)} stroke="#425c77" strokeWidth="2"/>}<circle cx={x(v)} r="4" fill="#425c77"/><text x="645" y="4">{v.toPrecision(5)}</text></g>)}
 <text x="200" y={t.points.length*34+30}>{lo.toPrecision(4)}</text><text x="610" y={t.points.length*34+30}>{hi.toPrecision(4)}</text></svg>:
 <div style={{overflow:"auto"}}><table><thead><tr>{cols.map(c=><th key={c}>{c}</th>)}</tr></thead><tbody>{t.rows.map((row,i)=><tr key={i}>{cols.map(c=><td key={c}>{typeof row[c]==="object"?JSON.stringify(row[c]):String(row[c]??"")}</td>)}</tr>)}</tbody></table></div>}
 <p>{t.note}　R{a.revision} · {a.node} · 回执 {a.receipt.slice(0,12)}</p></article>
 })}</section>
}
