import React,{useState} from "react";
import {Act,Input,Select,short} from "./common.jsx";
import {Materials} from "./materials.jsx";
import {Coding} from "./coding.jsx";
import {Geography,Joint} from "./linking.jsx";
import {Results} from "./results.jsx";
import "./mixed.css";

const sections=["案例与引文","独立编码","实体映射","联合方案","分析与追溯"];
export function Mixed({api,act,busy}){
  const [step,setStep]=useState(0),[data,setData]=useState(null),[panel,setPanel]=useState("");
  const [sid,setSid]=useState(""),[purpose,setPurpose]=useState("城市政策落实情况研究");
  const [credentials,setCredentials]=useState([]);
  const [sessions,setSessions]=useState([]),[matches,setMatches]=useState([]);
  async function reload(wanted=panel,sessionId=sid){
    const state=await api("/mixed/records");
    const picked=state.panels.find(p=>p.snapshot_id===wanted)||state.panels[0];
    const active=(await api("/sessions")).sessions.filter(s=>s.bindings.some(b=>b.snapshot_id===picked?.snapshot_id));
    const id=(active.find(s=>s.session_id===sessionId)||active[0])?.session_id||"";
    const offers=id?(await api("/mixed/discover/"+id+"/"+picked.snapshot_id)).matches:[];
    setData(state);setSessions(active);setPanel(picked?.snapshot_id||"");setSid(id);setMatches(offers);
  }
  const session=sessions.find(s=>s.session_id===sid);
  const ctx={api,busy,act,data,panel,session,sid,credentials,setCredentials,matches,reload,
    get:id=>data.records.find(r=>r.id===id),rows:kind=>data.records.filter(r=>r.kind===kind),
    write:(kind,body)=>api("/mixed/records",{kind,...body})};
  const Component=[Materials,Coding,Geography,Joint,Results][step];
  return <div className="mix">
    <section className="panel">
      <h2>从访谈到城市年度面板</h2>
      <p>仅限合法公开或虚构的 A0 资料。禁止上传真实敏感访谈。J2 未启用。</p>
      <Act primary ctx={ctx} success="已读取研究记录" action={()=>reload()}>读取研究记录</Act>
      {data && <>
        {!data.panels.length?<p>请在资产目录导入 D1 城市年度面板。</p>:<>
          <div className="mix-grid">
            <Select name="研究面板" value={panel} set={id=>act(()=>reload(id,""))}
              options={data.panels.map(p=>[p.snapshot_id,p.name+" · "+short(p.snapshot_id)])}/>
            <Input name="新会话用途" value={purpose} set={setPurpose}/>
          </div>
          <Act ctx={ctx} success="已绑定面板" action={async()=>{
            const binding=data.panels.find(p=>p.snapshot_id===panel);
            const value=await api("/sessions",{purpose,bindings:[{snapshot_id:panel,dataset_id:binding.dataset_id}]});
            await reload(panel,value.session_id);
          }}>新建会话并绑定面板</Act>
          {session && <Select name="混合研究会话" value={sid} set={id=>act(()=>reload(panel,id))}
            options={sessions.map(s=>[s.session_id,s.purpose+" · "+short(s.session_id)])}/>}
        </>}
      </>}
    </section>
    {data && <>
      <div className="actions mix-steps">{sections.map((name,i)=><button disabled={busy} key={name} className={i===step?"primary":""}
        onClick={()=>setStep(i)}>{name}</button>)}</div>
      <section className="panel"><Component key={sid+"/"+panel} ctx={ctx}/></section>
    </>}
  </div>;
}
