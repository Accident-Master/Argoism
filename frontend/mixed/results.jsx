import React,{useRef,useState} from "react";
import {Act,Raw,Select,expires,labels,play,short} from "./common.jsx";

function Result({ctx,master}){
  const [run,setRun]=useState(null),[trace,setTrace]=useState(null),[measure,setMeasure]=useState("");
  const [rebuilt,setRebuilt]=useState(null),audio=useRef(null);
  const snapshot=master.snapshot_id;
  const plan=ctx.get(master.plan);
  const chosen=measure||master.numeric[0];
  const stale=plan.review.length>0;
  async function read(id){
    const result=await ctx.api("/runs/"+id+"/results");
    setTrace(null);setRun(result);
  }
  async function approve(){
    await ctx.api("/runs/"+run.run_id+"/confirm",{expected_input_hash:run.input_manifest_hash,
      expected_code_hash:run.code_hash,expected_env_hash:run.env_hash});
    for(let i=0;i<90;i++){
      const value=await ctx.api("/runs/"+run.run_id+"/results");
      setRun(value);
      if(!["awaiting_owner_confirmation","ready","running"].includes(value.state))break;
      await new Promise(resolve=>setTimeout(resolve,500));
    }
    await ctx.reload();
  }
  return <>
    <p>主库 <code>{snapshot}</code></p>
    <p>{plan.body.scope.purpose} · {plan.body.code} · {plan.body.limit}</p>
    {stale && <div className="danger">上游已变更或授权失效。请复核以下历史运行，重新审阅方案。<p>{plan.review.join("、")}</p></div>}
    <Act ctx={ctx} action={async()=>setRebuilt(await ctx.api("/research/snapshots/"+snapshot+"/reconstruct",{}))}
      success="已核对原始输入锁">按原锁重建混合主库</Act>
    {rebuilt && <p>重建摘要 <code>{rebuilt.content_hash}</code></p>}
    <h3>混合研究描述统计</h3>
    <p>给本机 Owner 授予 8 小时计算权限。只汇总已判定的城市年度，另列未知行数。结果表并列展示定量值与肯定数。</p>
    <Select name="定量指标" value={chosen} set={setMeasure} options={master.numeric.map(n=>[n,n])}/>
    <Act ctx={ctx} disabled={stale||!chosen} success="运行已冻结，等待确认" action={async()=>{
      const pending=await ctx.api("/mixed/summary/"+snapshot,{measure:chosen,expires_at:expires()});
      setTrace(null);setRun(pending);await ctx.reload();
    }}>授权计算并准备正式分析</Act>
    <div className="actions">{master.runs.map(r=><Act ctx={ctx} key={r.id} action={()=>read(r.id)}>读取运行 {short(r.id)} · {r.state}</Act>)}</div>
    {run && <>
      <p>运行 <code>{run.run_id}</code> · {run.state}</p>
      {run.upstream_changed && <p className="danger">来源有更新，旧结果保留供复核。</p>}
      {run.state==="awaiting_owner_confirmation" && <>
        <p>输入 <code>{run.input_manifest_hash}</code><br/>代码 <code>{run.code_hash}</code><br/>环境 <code>{run.env_hash}</code></p>
        {run.script && <Raw name="待执行的 Python 脚本" value={run.script}/>}
        <Act ctx={ctx} primary disabled={stale} action={approve} success="已提交正式分析确认">Owner 确认运行混合分析</Act>
      </>}
      {run.result?.observations instanceof Array && <>
        <p data-testid="mixed-result">总行数 {run.result.rows} · 已知 {run.result.known} · 未知 {run.result.unknown} · 肯定数 {run.result.mentions??"未知"}</p>
        <table><thead><tr><th>城市年度</th><th>{run.input_locks[0].selector.columns.at(-1)}</th><th>肯定 / 已判定</th><th>证据</th></tr></thead>
          <tbody>{run.result.observations.map(r=><tr key={r.city_id+r.year}>
            <td>{r.city_id} / {r.year}</td><td>{r.measure||"缺失"}</td><td>{r.mentions} / {r.coded_n}</td>
            <td><Act ctx={ctx} action={async()=>setTrace(await ctx.api("/mixed/trace/"+snapshot+"/"+encodeURIComponent(r.city_id)+"/"+r.year))}>
              回查 {r.city_id} 引文</Act></td></tr>)}</tbody></table>
        <p>回执 <code>{run.receipt_hash}</code></p>
      </>}
      <Raw name="查看运行、结果与输入锁" value={run}/>
      {trace && <div className="mix-card" data-testid="mixed-trace">
        <h3>{trace.code} · {trace.definition}</h3>
        <p>裁决 {short(trace.consensus)} · {trace.reason} · 手册 {short(trace.book)}</p>
        <audio ref={audio} controls/>
        {trace.quotes.map(q=><section key={q.anchor}><blockquote>{q.quote}</blockquote>
          <p>{labels[q.stage]} V{q.version} · {short(q.document)} · 第 {q.start+1}–{q.end} 字</p>
          <p>A {labels[q.votes[0].value]} · B {labels[q.votes[1].value]} · 裁决 {labels[q.value]}</p>
          <Act ctx={ctx} action={()=>play(ctx.api,q.audio,q.start_ms,q.end_ms,audio)}>试听 {q.start_ms}–{q.end_ms} ms</Act>
        </section>)}
        <Raw name="引用版本、映射和审批记录" value={trace}/>
      </div>}
    </>}
  </>;
}

export function Results({ctx}){
  const [id,setId]=useState("");
  const items=ctx.data.masters;
  const master=items.find(m=>m.snapshot_id===id)||items.at(-1);
  return <><h2>主库、分析与引文</h2>
    {!master?<p>请先在联合方案中完成审批并发布主库。</p>:<>
      <Select name="混合主库版本" value={master.snapshot_id} set={setId} options={items.map(m=>[m.snapshot_id,
        ctx.get(m.plan).body.code+" · V"+m.version+" · "+short(m.snapshot_id)])}/>
      <Result ctx={ctx} key={master.snapshot_id} master={master}/>
    </>}
  </>;
}
