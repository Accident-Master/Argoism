import React,{useState} from "react";
import {Act,Input,Select,Raw,latest,last,short} from "./common.jsx";

export function Geography({ctx}){
  const [city,setCity]=useState("C01"),[name,setName]=useState(""),[aliases,setAliases]=useState("");
  const [since,setSince]=useState("2000"),[until,setUntil]=useState("2030"),[event,setEvent]=useState("stable");
  const [prior,setPrior]=useState([]),[caseId,setCase]=useState(""),[target,setTarget]=useState(""),[alias,setAlias]=useState(""),[reason,setReason]=useState("");
  const versions=ctx.rows("city"),heads=latest(versions),previous=heads.find(c=>c.stream===city);
  const cases=ctx.rows("case").filter(c=>c.body.policy==="J1"),item=ctx.get(caseId)||cases[0];
  const selected=ctx.get(target)||last(heads);
  const mapping=last(ctx.rows("mapping").filter(m=>m.stream===item?.id));
  return <>
    <h2>城市与区划版本</h2>
    <div className="mix-grid">
      <Input name="稳定城市编号" value={city} set={setCity}/>
      <Input name="城市名称" value={name} set={setName}/>
      <Input name="别名（逗号分隔）" value={aliases} set={setAliases}/>
      <Input name="有效起年" type="number" value={since} set={setSince}/>
      <Input name="有效止年" type="number" value={until} set={setUntil}/>
      <Select name="区划事件" value={event} set={setEvent} options={[["stable","稳定"],["split","拆分"],["merge","撤并"],["uncertain","边界不确定"]]}/>
    </div>
    {event!=="stable" && <details open><summary>选择前身版本</summary>{versions.map(c=>
      <label className="mix-check" key={c.id}><input type="checkbox" checked={prior.includes(c.id)}
        onChange={e=>setPrior(e.target.checked?[...prior,c.id]:prior.filter(i=>i!==c.id))}/>{c.stream} · {c.body.name} V{c.version}</label>)}</details>}
    <Act ctx={ctx} success="区划版本已登记" action={async()=>{
      const cityRecord=await ctx.write("city",{city_id:city,name,since:+since,until:+until,event,previous:previous?.id||null,
        aliases:aliases.split(/[,，]/).map(s=>s.trim()).filter(Boolean),predecessors:event==="stable"?[]:prior});
      setTarget(cityRecord.id);setAlias(city);setReason("");setPrior([]);await ctx.reload();
    }}>{previous?"更新区划版本":"登记城市"}</Act>
    <h3>案例与城市的对应关系</h3>
    <p>这里只列出 J1 案例。重名、区划变化或边界不确定时，核实后填写人工判断依据。</p>
    {item && selected && <>
      <div className="mix-grid">
        <Select name="映射案例" value={item.id} set={setCase} options={cases.map(c=>[c.id,c.body.title+" · "+c.body.year])}/>
        <Select name="对应城市" value={selected.id} set={setTarget} options={heads.map(c=>[c.id,c.stream+" · "+c.body.name+" V"+c.version])}/>
        <Input name="材料中的地名" value={alias} set={setAlias}/>
        <Input name="人工判断依据" value={reason} set={setReason}/>
      </div>
      <Act primary ctx={ctx} success="映射版本已保存" action={async()=>{
        await ctx.write("mapping",{case:item.id,city:selected.id,alias,previous:mapping?.id||null,reason:reason||null});
        setReason("");await ctx.reload();
      }}>{mapping?"修订映射":"确认城市映射"}</Act>
    </>}
    <table><thead><tr><th>案例</th><th>对应城市</th><th>年份</th><th>映射版本</th></tr></thead>
      <tbody>{ctx.rows("mapping").map(m=><tr key={m.id}><td>{ctx.get(m.body.case).body.title}</td><td>{m.body.city_id}</td><td>{m.body.year}</td><td>V{m.version} · {m.body.reason||"唯一匹配"}</td></tr>)}</tbody></table>
    <Raw name="城市历史、别名与前身" value={versions}/>
  </>;
}

function Decisions({ctx,plan}){
  const [reason,setReason]=useState(""),[candidate,setCandidate]=useState(null);
  const find=kind=>ctx.rows(kind).find(r=>r.stream===plan.id);
  const authorization=find("authorize"),disclosure=find("disclose"),revoked=find("revoke");
  const state=plan.body,s=state.scope;
  const finished=ctx.data.masters.find(m=>m.approval_id===disclosure?.id);
  const rows=disclosure?.body.rows;
  const known=rows?.filter(r=>r.mentioned!=null);
  async function decide(kind){
    await ctx.write(kind,{plan:plan.id,expected_hash:plan.fingerprint,reason});
    setReason("");await ctx.reload();
  }
  return <div className="mix-card">
    <h3>{state.code} · {state.definition}</h3>
    <p>{s.purpose} · {s.since}–{s.until} · 按{{case:"案例",respondent:"受访者",segment:"片段"}[s.unit]}计数 · 城市年度 1:1 · 仅本机 Owner</p>
    <p>抽样范围　{s.sampling}</p><p>{state.rule}</p><p>{state.limit}</p>
    {rows ? <><p data-testid="mix-coverage">原面板 {rows.length} 行 · 可判定 {known.length} 行 · 未知 {rows.length-known.length} 行</p>
    <table><thead><tr><th>城市</th><th>年份</th><th>肯定数</th><th>已判定</th><th>选入</th></tr></thead><tbody>
      {rows.filter(r=>r.sample_n!==null).map(row=><tr key={row.city_id+row.year}>
        <td>{row.city_id}</td><td>{row.year}</td><td>{row.mentioned??"未知"}</td><td>{row.coded_n}</td><td>{row.sample_n}</td></tr>)}</tbody></table></>:
      <p>仅在联合使用和披露均获批准后计算并显示指标。</p>}
    <p>审批摘要 <code>{plan.fingerprint}</code></p>
    <Raw name="查看原始方案、来源锁及历次决定" value={{plan,authorization,disclosure,revoked}}/>
    {plan.review.length>0 && <p className="danger">停止新用，须复核　{plan.review.join("、")}</p>}
    {!revoked && <>
      <Input name="本次审批意见" value={reason} set={setReason}/>
      <div className="actions">
        {!plan.review.length && (!authorization?
          <Act primary ctx={ctx} action={()=>decide("authorize")} disabled={!reason.trim()} success="已批准本次联合使用">批准联合使用</Act>:
          !disclosure?<Act primary ctx={ctx} action={()=>decide("disclose")} disabled={!reason.trim()} success="披露已批准，指标已封存">批准仅向 Owner 披露</Act>:
          <strong>联合使用与披露已分别批准</strong>)}
        {authorization && <Act ctx={ctx} disabled={!reason.trim()} action={()=>decide("revoke")}>撤回此项授权</Act>}
      </div>
    </>}
    {disclosure && !plan.review.length && !finished && <>
      <Act ctx={ctx} primary action={async()=>{
        const id=(await ctx.api("/changes",disclosure.body.recipe,"POST","mixed-"+plan.id)).candidate_id;
        setCandidate(await ctx.api("/changes/"+id+"/preview",{}));
      }} success="主库预演完成">预演混合主库</Act>
      {candidate && <>
        <p>左联 {candidate.lock.rows} 行 · 匹配 {candidate.report.joins[0].left_matched} 行 · 改变 {candidate.diff.cells.length} 格</p>
        {candidate.research_impact.runs.map(r=><p key={r.run_id}>既有运行 {r.run_id} · {r.impact}</p>)}
        <Raw name="预演差异、研究影响与审批锁" value={candidate}/>
        <Act ctx={ctx} primary action={async()=>{
          await ctx.api("/changes/"+candidate.candidate_id+"/confirm",{expected_base:candidate.base_snapshot_id,
            expected_hash:candidate.bound_hash,accept_loss:false,reason:"Owner 已核对联合锁和主库预演"});
          await ctx.reload();
        }} success="已发布混合主库">Owner 确认发布混合主库</Act>
      </>}
    </>}
    {finished && <p>已发布 V{finished.version} · <code>{finished.snapshot_id}</code></p>}
  </div>;
}

export function Joint({ctx}){
  const [start,setStart]=useState("2022"),[end,setEnd]=useState("2022"),[unit,setUnit]=useState("case");
  const [sampling,setSampling]=useState(""),[cid,setCid]=useState(""),[selected,setSelected]=useState([]);
  const [pid,setPid]=useState(""),[base,setBase]=useState("");
  const choices=latest(ctx.rows("consensus")).filter(c=>ctx.get(c.stream).body.session===ctx.sid);
  const consensus=choices.find(x=>x.id===cid)||last(choices);
  const plans=ctx.rows("plan").filter(r=>r.body.scope.session===ctx.sid);
  const plan=plans.find(x=>x.id===pid)||last(plans);
  return <>
    <h2>J1 联合方案</h2>
    <p>按本会话绑定的面板发现可申请资料。单独读取、联合使用和披露分别审批。</p>
    {ctx.matches.length?ctx.matches.map(m=><label className="mix-check" key={m.mapping}>
      <input type="checkbox" checked={selected.includes(m.mapping)} onChange={e=>setSelected(e.target.checked?[...selected,m.mapping]:selected.filter(x=>x!==m.mapping))}/>
      {m.city_id} / {m.year} · {m.title}</label>):<p>未发现可申请的映射。</p>}
    <div className="mix-grid">
      <Select name="裁决版本" value={consensus?.id} set={setCid} options={choices.map(c=>[c.id,ctx.get(c.stream).body.code+" V"+c.version+" · "+short(c.id)])}/>
      <Select name="计数单位" value={unit} set={setUnit} options={[["case","案例"],["respondent","受访者"],["segment","片段"]]}/>
      <Input name="联合起年" type="number" value={start} set={setStart}/>
      <Input name="联合止年" type="number" value={end} set={setEnd}/>
      <Select name="主库基线" value={base} set={setBase} options={[["","建立新主库"],...ctx.data.masters.map(m=>[m.snapshot_id,"修订 V"+m.version+" · "+short(m.snapshot_id)])]}/>
    </div>
    <Input name="抽样范围与选择依据" value={sampling} set={setSampling}/>
    <Act ctx={ctx} primary disabled={!ctx.sid||!consensus||!sampling.trim()||!selected.length} success="联合方案已冻结" action={async()=>{
      const p=await ctx.write("plan",{session:ctx.sid,panel:ctx.panel,consensus:consensus.id,mappings:selected,
        since:+start,until:+end,purpose:ctx.session.purpose,unit,sampling,audience:"owner",grain:"city_year",cardinality:"1:1",previous_master:base||null});
      setPid(p.id);await ctx.reload();
    }}>冻结联合方案</Act>
    {plan && <>
      <Select name="审阅方案" value={plan.id} set={setPid} options={plans.map(p=>[p.id,short(p.id)+" · "+p.body.scope.sampling])}/>
      <Decisions key={plan.id} ctx={ctx} plan={plan}/>
    </>}
  </>;
}
