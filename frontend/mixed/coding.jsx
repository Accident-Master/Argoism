import React,{useState} from "react";
import {Act,Input,Select,Raw,expires,latest,last,labels,short} from "./common.jsx";

const choices=["missing","yes","no"].map(k=>[k,labels[k]]);

export function CodingDesk({round}){
  const [token,setToken]=useState(""),[task,setTask]=useState(null),[votes,setVotes]=useState({});
  const [notice,setNotice]=useState(""),[busy,setBusy]=useState(false);
  async function request(submit){
    setBusy(true);
    try{
      const headers={Authorization:"Bearer "+token.trim()};
      const opts={headers};
      if(submit){
        headers["Content-Type"]="application/json";
        headers["Idempotency-Key"]=crypto.randomUUID();
        opts.method="POST";
        opts.body=JSON.stringify({kind:"ballot",round,votes});
      }
      const response=await fetch("/api/v1/mixed/"+(submit?"records":"tasks/"+encodeURIComponent(round)),opts);
      const data=await response.json();
      if(!response.ok)throw Error(data.message);
      if(submit){setToken("");setTask(null);setVotes({});setNotice("独立判断已封存");}
      else {setTask(data);setNotice(data.submitted?"本轮已提交":"请独立编码，未填写的单元将标记为未编码。");}
    }catch(e){setNotice(e.message);}
    finally{setBusy(false);}
  }
  return <main className="mix mix-desk"><h1>独立编码</h1>
    <p>仅可查看本轮分配的引文。提交后无法覆盖原始判断。</p>
    <Input name="编码凭证" type="password" autoComplete="off" value={token} set={v=>{setToken(v);setTask(null);setVotes({});}}/>
    <button disabled={busy||!token} onClick={()=>request(false)}>读取分配单元</button>
    <p role="status">{notice}</p>
    {task&&!task.submitted && <><h2>{task.code}</h2><p>{task.definition}</p>
      {task.units.map(({anchor,quote},i)=>{
        const vote=votes[anchor]||{value:"missing",boundary:true,note:""};
        const change=p=>setVotes({...votes,[anchor]:{...vote,...p}});
        return <section className="mix-card" key={anchor}><blockquote>{i+1} · {quote}</blockquote>
          <div className="mix-grid">
            <Select name={"判断 "+(i+1)} value={vote.value} set={value=>change({value})} options={choices}/>
            <Select name={"边界 "+(i+1)} value={vote.boundary?"ok":"disagree"} set={v=>change({boundary:v==="ok"})}
              options={[["ok","同意单元边界"],["disagree","边界不一致"]]}/>
            <Input name={"备注 "+(i+1)} value={vote.note} set={note=>change({note})}/>
          </div></section>;
      })}
      <button className="primary" disabled={busy} onClick={()=>request(true)}>封存独立判断</button></>}
  </main>;
}

function Consensus({ctx,r}){
  const {comparison:c}=r;
  const prior=last(ctx.rows("consensus").filter(x=>x.stream===r.id));
  const [why,setWhy]=useState(""),[overrides,setOverrides]=useState({});
  if(!c.complete)return <p>已收到 {c.submitted}/2 份判断。双方提交前不展示编码结果。</p>;
  const m=c.metrics;
  const fmt=x=>x==null?"不适用":x.toFixed(6);
  const results={};
  return <>
    <h3>裁决前信度</h3>
    <p>可比 {m.comparable}/{m.total} 个单元 · {m.ratings} 次判断 · 排除 {Object.keys(m.excluded).length} 个</p>
    <div className="mix-grid">{[["实际一致率",m.agreement],["机会一致率",m.chance],["Cohen’s κ",m.kappa],["名义 α",m.alpha]]
      .map(([name,n])=><div className="mix-stat" key={name}>{name}<strong>{fmt(n)}</strong></div>)}</div>
    <p>双方肯定 {m.counts["yes/yes"]} · 仅 A {m.counts["yes/no"]} · 仅 B {m.counts["no/yes"]} · 双方否定 {m.counts["no/no"]}　{m.reason}</p>
    <table><thead><tr><th>单元</th><th>A</th><th>B</th><th>裁决</th></tr></thead>
      <tbody>{r.body.anchors.map((id,i)=>{
        const [a,b]=c.pairs[id],excluded=m.excluded[id];
        const agreed=a.value===b.value;
        results[id]=overrides[id]??prior?.body.choices[id]??(excluded?"missing":agreed?a.value:"");
        return <tr key={id} className={!agreed?"disputed":""}>
          <td>{i+1} · {ctx.get(id).body.quote}{excluded && <small>{excluded==="missing"?"未编码":"边界不同"}，已排除</small>}</td>
          {[a,b].map((v,k)=><td key={k}>{labels[v.value]}<small>{v.note}</small></td>)}
          <td><Select name={"最终判断 "+(i+1)} disabled={!!excluded} value={results[id]}
            set={v=>setOverrides({...overrides,[id]:v})} options={[["","请选择"],...choices]}/></td></tr>;
      })}</tbody></table>
    <Input name="裁决理由" value={why} set={setWhy}/>
    <Act ctx={ctx} primary disabled={!why.trim()||Object.values(results).includes("")} success="裁决已封存" action={async()=>{
      await ctx.write("consensus",{round:r.id,choices:results,reason:why,previous:prior?.id||null});await ctx.reload();setWhy("");
    }}>{prior?"发布裁决修订":"发布共识裁决"}</Act>
    {ctx.rows("consensus").filter(x=>x.stream===r.id).map(x=><Raw key={x.id} name={"裁决 V"+x.version+" · "+x.body.reason} value={x}/>)}
  </>;
}

export function Coding({ctx}){
  const [title,setTitle]=useState("政策执行"),[code,setCode]=useState("落实"),[meaning,setMeaning]=useState("明确描述政策已执行的具体行动");
  const [bookId,setBook]=useState(""),[roundId,setRound]=useState("");
  const [who,setWho]=useState(["",""]),[excluded,setExcluded]=useState([]),[chosen,setChosen]=useState("");
  const books=ctx.rows("book"),book=ctx.get(bookId)||last(books);
  const rounds=ctx.rows("round").filter(r=>r.body.session===ctx.sid);
  const round=rounds.find(r=>r.id===roundId)||last(rounds);
  const team=ctx.data.team_coders;
  const assigned=(team||ctx.credentials).filter(c=>c.session===ctx.sid);
  const units=latest(ctx.rows("anchor"));
  const defs=Object.keys(book?.body.codes||{});
  const codeName=defs.includes(chosen)?chosen:defs[0];
  async function save(update){
    const codes={...(update?book.body.codes:{}),[code]:meaning};
    const record=await ctx.write("book",{title,codes,previous:update?book.id:null});
    setBook(record.id);setChosen(code);await ctx.reload();
  }
  async function open(revise){
    const r=await ctx.write("round",{book:book.id,code:codeName,anchors:units.filter(u=>!excluded.includes(u.id)).map(u=>u.id),
      coders:who,session:ctx.sid,previous:revise?round.id:null});
    setRound(r.id);await ctx.reload();
  }
  return <>
    <h2>编码手册</h2>
    <div className="mix-grid">
      <Input name="手册名称" value={title} set={setTitle}/>
      <Input name="代码" value={code} set={setCode}/>
      <Input name="代码定义" value={meaning} set={setMeaning}/>
    </div>
    <div className="actions">
      <Act ctx={ctx} action={()=>save(false)} success="手册已建立">建立手册</Act>
      {book && <Act ctx={ctx} action={()=>save(true)}>增订所选手册</Act>}
    </div>
    {book && <>
      <div className="mix-grid">
        <Select name="手册版本" value={book.id} set={setBook} options={books.map(b=>[b.id,b.body.title+" V"+b.version+" · "+short(b.id)])}/>
        <Select name="本轮代码" value={codeName} set={setChosen} options={defs.map(k=>[k,k])}/>
      </div>
      <p>{book.body.codes[codeName]}</p>
      <h3>分配独立编码</h3>
      {team?<p>请两位成员分别在「团队协作」进入本会话的任务，然后重新读取研究记录。仅列出有效的人工身份，由成员保管各自的任务凭证。</p>:
        <p>请只把所选引文分配给获准者。每人使用单独凭证，有效期 8 小时。离开页面后无法找回明文。</p>}
      <div className="mix-grid">{["A","B"].map((role,k)=>{
        const current=assigned.find(c=>c.principal_id===who[k]);
        return <div key={role}>
          {!team&&<Act ctx={ctx} disabled={!ctx.sid} success={"已签发编码凭证 "+role} action={async()=>{
            const member=await ctx.api("/sessions/"+ctx.sid+"/delegations",{requested_scope:["catalog"],expires_at:expires()});
            ctx.setCredentials([...ctx.credentials,{...member,session:ctx.sid}]);
            setWho(who.map((x,i)=>i===k?member.principal_id:x));
          }}>{"签发凭证 "+role}</Act>}
          <Select name={"编码者 "+role} value={who[k]} set={v=>setWho(who.map((x,i)=>i===k?v:x))}
            options={[["","请选择"],...assigned.map(c=>[c.principal_id,c.display_name?c.display_name+" · "+short(c.principal_id):short(c.principal_id)])]}/>
          {current?.delegate_token && <label className="field">{"一次性显示凭证 "+role}
            <input type="password" readOnly value={current.delegate_token} onFocus={e=>e.target.select()}/></label>}
        </div>;
      })}</div>
      <details open><summary>编码单元 · 已选 {units.filter(u=>!excluded.includes(u.id)).length}</summary>
        {units.map(u=><label key={u.id} className="mix-check"><input type="checkbox" checked={!excluded.includes(u.id)}
          onChange={e=>setExcluded(e.target.checked?excluded.filter(x=>x!==u.id):[...excluded,u.id])}/>
          {ctx.get(u.body.case).body.title} · {u.body.quote}</label>)}</details>
      <div className="actions">
        <Act ctx={ctx} primary disabled={!who[0]||!who[1]||!ctx.sid} success="编码轮次已建立" action={()=>open(false)}>建立独立编码轮次</Act>
        {round && <Act ctx={ctx} disabled={!who[0]||!who[1]} action={()=>open(true)}>另开修订轮次</Act>}
      </div>
    </>}
    {round && <>
      <Select name="查看轮次" value={round.id} set={setRound} options={rounds.map(r=>[r.id,r.body.code+" · "+short(r.id)+" V"+r.version])}/>
      <div className="actions">
        <a target="_blank" rel="noreferrer" href={"?coding="+round.id}>打开独立编码页</a>
        <Act ctx={ctx} action={()=>ctx.reload()} success="判断状态已更新">读取双方判断</Act>
      </div>
      <Consensus key={round.id} ctx={ctx} r={round}/>
    </>}
  </>;
}
