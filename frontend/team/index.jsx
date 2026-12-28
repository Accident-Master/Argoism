import React,{useState} from "react";
import {roles,states,service} from "./service.js";
import "./team.css";

import {Scoped} from "./Scoped.jsx";
function Roles({value,change}) {
  return <select aria-label="成员角色" value={value} onChange={e=>change(e.target.value)}>
    {["researcher","assistant","reviewer"].map(r=><option key={r} value={r}>{roles[r]}</option>)}
  </select>
}

function Manage({members,post}) {
  const [name,setName]=useState(""),[role,setRole]=useState("researcher");
  return <section className="panel"><h2>成员管理</h2>
    <div className="actions"><label>新成员姓名<input value={name} onChange={e=>setName(e.target.value)}/></label>
      <Roles value={role} change={setRole}/><button disabled={!name.trim()} onClick={()=>post({action:"invite",name,role})}>创建成员</button></div>
    <p>变更角色、重发凭证或撤销成员都会终止该成员当前任务及委托。变更角色采用上方选择。</p>
    {members.map(m=><article key={m.id}><b>{m.display_name} · {roles[m.role]}</b>
      {m.state==="active"?<div className="actions">{[["role","变更角色"],["rotate","重发凭证"],["revoke","撤销成员"]].map(([a,title])=>
        <button key={a} onClick={()=>confirm(title+"并终止 "+m.display_name+" 的现有任务？")&&post({action:a,target:m.id,role})}>{title}</button>)}</div>:" 已撤销"}</article>)}
  </section>
}

function Assignment({members,sessions,post,run,api}) {
  const [pr,setPr]=useState(false);
  const [who,setWho]=useState(""),[title,setTitle]=useState(""),[sid,setSid]=useState("");
  const [dest,node]=useState(""),[cols,fields]=useState(""),[admin,restrict]=useState(false);
  const [shares,setShares]=useState([]),[hours,setHours]=useState(24);
  const select=id=>run(async()=>{
    const s=sessions.find(x=>x.session_id===id);
    const data=s?await Promise.all(s.bindings.map(async b=>{
      const d=await api("/snapshots/"+b.snapshot_id);
      return {snapshot_id:b.snapshot_id,capability:"",name:d.name||b.dataset_id,
        columns:d.columns.map(c=>c.physical_name).join(","),filters:"[]",purpose:s.purpose}
    })):[];
    setShares(data);setSid(id);
  });
  const patch=(i,key,value)=>setShares(shares.map((s,n)=>i===n?{...s,[key]:value}:s));
  return <section className="panel"><h2>分派研究任务</h2>
    <p>请先在「会话与委托」创建研究会话。默认不共享数据，只能接收另行分配的编码单元。每项权限需单独选择。</p>
    <div className="actions"><label>任务名称<input value={title} onChange={e=>setTitle(e.target.value)}/></label>
    <label>任务成员<select aria-label="任务成员" value={who} onChange={e=>{setWho(e.target.value);setPr(false)}}><option value="">选择成员</option>
      {members.filter(m=>m.state==="active").map(m=><option key={m.id} value={m.id}>{m.display_name} · {roles[m.role]}</option>)}</select></label>
    <label>会话用途<select aria-label="会话用途" value={sid} onChange={e=>select(e.target.value)}><option value="">选择用途</option>
      {sessions.map(s=><option key={s.workspace_id} value={s.session_id}>{s.purpose} · {s.session_id.slice(0,8)}</option>)}</select></label>
    <label>有效小时<input type="number" min="1" max="8760" value={hours} onChange={e=>setHours(+e.target.value)}/></label></div>
    {members.find(m=>m.id===who)?.role==="assistant"&&<label>
      <input type="checkbox" checked={pr} onChange={e=>setPr(e.target.checked)}/>允许助理在本任务提出 Data PR（含其 Agent）</label>}
    {shares.map((s,i)=><article key={i}><b>{s.name}</b> · {s.snapshot_id}
      <label>共享权限<select aria-label="共享权限" value={s.capability} onChange={e=>patch(i,"capability",e.target.value)}>
        <option value="">不共享</option><option value="describe">字典</option><option value="compute">计算</option><option value="download">下载</option></select></label>
      {s.capability&&<><label>授权列（含键，逗号分隔）<input value={s.columns} onChange={e=>patch(i,"columns",e.target.value)}/></label>
        <label>键筛选 JSON，空数组表示全部行<input value={s.filters} onChange={e=>patch(i,"filters",e.target.value)}/></label>
        <button onClick={()=>setShares([...shares,{...s,capability:""}])}>另加权限</button></>}</article>)}
    <details><summary>由指定计算节点自动完成</summary>
    <label>配对目的地<input placeholder="node:…" value={dest} onChange={e=>node(e.target.value.trim())}/></label>
    <label>汇总一列或分析两列相关性<input placeholder="字段名，英文逗号分隔" value={cols} onChange={e=>fields(e.target.value)}/></label>
    <label><input type="checkbox" checked={admin} onChange={e=>restrict(e.target.checked)}/>仅管理员查看结果</label>
    </details>
    <button disabled={!title.trim()||!who||!sid||hours<=0} onClick={()=>run(async()=>{
      const selected=shares.filter(s=>s.capability).map(s=>({snapshot_id:s.snapshot_id,capability:s.capability,
        selector:{destination:dest||"local",purpose:s.purpose,columns:s.columns.split(",").map(x=>x.trim()),key_filters:JSON.parse(s.filters)}}));
      const names=cols.split(",").map(x=>x.trim()).filter(Boolean);
      if((names.length||admin)&&!dest)throw Error("请先指定已配对的节点");
      if(dest&&(!names.length||names.length>2))throw Error("请指定一至两列");
      const auto=dest?{programs:[[names.length===1?"summary":"correlation",names]],results:admin?"admin":"member"}:{};
      await post({action:"assign",...auto,member:who,title,session:sid,assistant_pr:pr,expires_at:new Date(Date.now()+hours*3600000).toISOString(),shares:selected},true);
      setTitle("");setPr(false);node("");fields("");restrict(false);
    })}>分派任务</button></section>
}

function Work({board,post,run,task}) {
  const [note,setNote]=useState(""),[target,setTarget]=useState(""),[kind,setKind]=useState("change");
  const [draft,setDraft]=useState(""),[preview,setPreview]=useState(null);
  return <section className="panel"><h2>研究成果与审批</h2>
    {task&&board.role!=="reviewer"&&<><details><summary>交接 Python 代码</summary>
      <label>选择已检查的 Python 文件<input type="file" multiple accept=".py" onChange={event=>{
        const chosen=Array.from(event.target.files);
        if(chosen.length)run(async()=>{
          const files=Object.fromEntries(await Promise.all(chosen.map(async f=>[f.name,await f.text()])));
          const cp=await service(task.token)("/team/checkpoints",{files});
          setKind("handoff");setTarget(cp.checkpoint_id)
        })
      }}/></label><p>自动冻结为独立检查点。填写提交说明后提交成果。</p></details>
      <details><summary>提出 Data PR</summary>
      <label>变更请求 JSON<textarea rows={6} value={draft} onChange={e=>{setDraft(e.target.value);setPreview(null);setTarget("")}}/></label>
      <button onClick={()=>run(async()=>{
        const api=service(task.token),body=JSON.parse(draft);
        const item=await api("/changes",body);
        setPreview(await api("/changes/"+item.candidate_id+"/preview",{}));
        setKind(body.kind==="script"?"script":"change");setTarget(item.candidate_id)
      })}>创建并预演</button>
      {preview&&<pre>{JSON.stringify(preview,null,2)}</pre>}</details>
      <label>提交类型<select aria-label="提交类型" value={kind} onChange={e=>setKind(e.target.value)}>
        {Object.entries({change:"数据变更",script:"构造配方",run:"运行回执",handoff:"工作区交接",access:"申请扩大范围（滞后、邻接等）"}).map(([k,n])=><option key={k} value={k}>{n}</option>)}
      </select></label><label>成果 ID 或申请范围<input value={target} onChange={e=>setTarget(e.target.value)}/></label></>}
    <label>提交说明或审核意见<input value={note} onChange={e=>setNote(e.target.value)}/></label>
    {task&&board.role!=="reviewer"&&<button disabled={!target||!note} onClick={()=>run(async()=>{
      await service(task.token)("/team",{action:"submit",kind,target,note});await post(null,true)
    })}>提交成果</button>}
    {board.work.map(w=><article key={w.id}><b>{w.kind} · {states[w.decision]||states[w.state]}</b><p>{w.note} {w.reason}</p>
      <code>{w.target}</code>
      {w.preview&&<><details><summary>查看送审内容与摘要</summary><pre>{JSON.stringify(w.preview,null,2)}</pre><code>{w.bound_hash}</code></details>
      <div className="actions">{["approved","rejected"].map(decision=><button key={decision} disabled={!note}
        onClick={()=>post({action:"review",submission:w.id,bound_hash:w.bound_hash,decision,reason:note})}>{decision==="approved"?"审核同意":"退回修改"}</button>)}</div></>}
      {w.stale&&" 预演已失效"}
    </article>)}
    <p>审核同意后，由负责人在原「变更发布」「研究主库」或「运行与回执」页面核对并最终确认。新增权限须重新分派。</p>
  </section>
}

export function Team({act,busy,onBoard,onReset,initial=""}) {
  const [key,setKey]=useState(initial),[board,setBoard]=useState(null),[issued,setIssued]=useState(null),[sessions,setSessions]=useState([]);
  const [task,setTask]=useState(null),[data,setData]=useState(null);
  const api=service(key);
  const post=(body,inside=false)=>{
    const go=async()=>{
      let active=task;
      if(body){
        const value=await api("/team",body);
        if(value.token)setIssued(value);
        if(body.action==="human"){active=value;setTask(value);setData(null)}
      }
      const result=await api();
      if(result.role==="owner")setSessions((await api("/sessions")).sessions);
      if(["human","agent"].includes(result.role)&&result.tasks.length){
        const t=result.tasks[0];
        active={token:key,session:t.session_id,task:t.id,grants:t.shares,kind:result.role};
        setTask(active);
      }
      setBoard(result);onBoard(result,active,key)
    };
    return inside?go():act(go)
  };
  return <div className="team"><fieldset disabled={busy}>
    <section className="panel"><h2>课题组 · 单 Node</h2>
      <label>团队凭证<input disabled={busy} autoFocus={!!initial} type="password" autoComplete="off" value={key} onChange={e=>{
        onReset(e.target.value);setKey(e.target.value);setBoard(null);setIssued(null);setTask(null);setData(null);setSessions([])
      }}/></label><button disabled={!key.trim()} onClick={()=>post(null)}>读取团队空间</button>
      {board&&<p>当前身份 · {roles[board.role]} {board.role==="owner"&&" · 待同步 "+board.sync_pending}</p>}
      {issued&&<article><label>本次签发凭证<input type="password" readOnly value={issued.token} onFocus={e=>e.target.select()}/></label>
        <p>请现在复制并单独交付。刷新后无法再次显示。</p><code>{issued.principal_id||issued.member}</code>
        <pre>{JSON.stringify(issued.grants,null,2)}</pre>
        <button onClick={()=>setIssued(null)}>收起凭证</button></article>}
    </section>
    {board?.members&&<><Manage members={board.members} post={post}/><Assignment members={board.members} sessions={sessions} api={api} post={post} run={act}/></>}
    {board&&<><section className="panel"><h2>任务与共享资料</h2>
      {board.requests?.map((row,i)=><p key={i}>范围申请　{row.task}　{row.requested.purpose} · {row.requested.fields.join("、")}</p>)}
      {board.tasks.map(t=><article key={t.id}><b>{t.title} · {states[t.state]}</b> · {t.purpose} · 到期 {new Date(t.expires_at).toLocaleString()}
        <p>工作区 {t.workspace_id}{t.assistant_pr?" · 已允许助理提出 Data PR":""}</p><details><summary>查看范围</summary><pre>{JSON.stringify(t.shares,null,2)}</pre></details>
        {!["human","agent"].includes(board.role)&&["open","submitted"].includes(t.state)&&<div className="actions">
          {board.role==="owner"?<><button onClick={()=>post({action:"complete",target:t.id})}>完成任务</button>
          <button onClick={()=>confirm("同时终止本任务的所有委托？")&&post({action:"cancel",target:t.id})}>撤销任务</button></>:
          <><button onClick={()=>post({action:"human",task:t.id})}>进入任务</button>
          {board.role!=="reviewer"&&<button onClick={()=>post({action:"agent",task:t.id})}>委托我的 Agent</button>}</>}</div>}
        {task?.task===t.id&&t.research&&<Scoped key={task.task} task={task} t={t}/>}
        {task?.task===t.id&&task.grants.map((g,i)=><button key={g.grant_id||i} onClick={()=>act(async()=>{
          setData(await service(task.token)("/snapshots/"+g.snapshot_id))
        })}>查看获准版本 {g.snapshot_id.slice(0,8)}</button>)}</article>)}
      {data&&<pre>{JSON.stringify(data,null,2)}</pre>}</section>
      <Work key={board.actor+":"+task?.task} board={board} task={task} post={post} run={act}/>
      {board.audit&&<details className="panel"><summary>最近 50 条操作审计</summary><pre>{JSON.stringify(board.audit,null,2)}</pre></details>}</>}
  </fieldset></div>
}
