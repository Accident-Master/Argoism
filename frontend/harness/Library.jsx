import React,{useState,useEffect} from "react";
import {Icon} from "../desktop/icons.jsx";

const types=["访谈","录音","图像","视频","文献","论文","理论","代码","文本"];
const actions={enable:"启用",disable:"停用",remove:"卸载",rollback:"回退"};
export function Extensions({home,api,busy,act,refresh}){
  const [file,set]=useState();
  async function submit(plugin){
    await api("/harness",{action:"plugin",plugin});await refresh()
  }
  return <>
    <div className="hd-head"><h1>扩展中心</h1><span>本机 · SDK 2</span></div>
    <div className="hd-bar">
      <input type="file" accept=".json" aria-label="插件清单" onChange={e=>set(e.target.files[0])}/>
      <button className="primary" disabled={busy||!file} onClick={()=>act(async()=>{
        const manifest=JSON.parse(await file.text()),id=manifest.id;
        await submit({action:"install",manifest,id,expected:home.plugins.find(p=>p.manifest.id===id)?.expected||home.empty})
      })}>安装或升级</button>
    </div>
    <p>本地扩展仅读取计划允许的目标分数。安装时校验依赖，研究获批后锁定版本。</p>
    {home.plugins.map(({manifest:m,enabled,removed,expected})=><section className="hd-extension" key={m.id}>
      <div className="hd-bar"><Icon name={m.tool==="prove"?"book":"grid"}/><h2>{m.name}</h2><small>v{m.version}</small>
        <span className="push">{removed?"已卸载":enabled?"已启用":"已停用"}</span>
        {(removed?(m.tool==="prove"?["enable"]:[]):[enabled?"disable":"enable",...(m.tool==="prove"?[]:["rollback"]),"remove"]).map(action=>
          <button disabled={busy} key={action} onClick={()=>act(()=>submit({id:m.id,expected,action}))}>{actions[action]}</button>)}
      </div>
      <details><summary>{m.id} · {m.permissions.join(", ")} · 依赖与证据</summary><pre>{JSON.stringify(m,null,2)}</pre></details>
    </section>)}
  </>
}

function Preview({item}){
  const [url,set]=useState("");
  useEffect(()=>{
    const u=URL.createObjectURL(new Blob([Uint8Array.from(atob(item.content),c=>c.charCodeAt(0))],{type:item.mime}));
    set(u);return ()=>URL.revokeObjectURL(u)
  },[item]);
  return <div className="hd-preview">
    {item.mime==="text/plain"?<pre>{new TextDecoder().decode(Uint8Array.from(atob(item.content),c=>c.charCodeAt(0)))}</pre>:
      item.mime.startsWith("image")?<img alt={item.title} src={url}/>:item.mime.startsWith("audio")?<audio src={url} controls/>:
      item.mime.startsWith("video")?<video src={url} controls/>:<iframe title={item.title} src={url}/>}
    <a href={url} download={item.title}>保存原件</a>
  </div>
}

export function Library({assets,home,open,go,act,api,busy,refresh,choose}){
  const [q,search]=useState(""),[filter,narrow]=useState(""),[folder,group]=useState(""),[item,see]=useState(),[media,load]=useState();
  const [draft,edit]=useState(),[file,set]=useState();
  const rows=assets.filter(a=>(!filter||a.type===filter)&&(!folder||a.collection===folder)&&[a.title,a.origin,a.collection,a.id].join(" ").toLowerCase().includes(q.toLowerCase()));
  const versions=item?assets.filter(a=>a.stream===item.stream):[];
  const impacted=home.runs.filter(r=>versions.some(a=>[r.reference?.id,r.snapshot,r.project].includes(a.id)));
  function show(a){
    see(a);edit(null);load(null);
    if(a.mime)act(async()=>load((await api("/harness/assets/"+a.id)).body))
  }
  function form(fields={}){edit({type:"访谈",title:"",collection:"",origin:"",...fields});set(null);see(null)}
  function field(k,v){edit({...draft,[k]:v})}
  return <>
    <div className="hd-head"><h1>研究资产库</h1><button onClick={()=>go(0)}>导入数据表</button>
      <button className="primary" onClick={()=>form()}><Icon name="plus" size={16}/>登记资料</button></div>
    {draft&&<form className="hd-plan" onSubmit={e=>{e.preventDefault();act(async()=>{
      const content=await new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result.split(",")[1]);reader.onerror=reject;reader.readAsDataURL(file)});
      const mime=["访谈","代码","文本","文献","理论"].includes(draft.type)?"text/plain":file.type.replace("audio/x-wav","audio/wav");
      await api("/harness",{action:"asset",asset:{...draft,content,mime}});
      edit(null);await refresh()
    })}}>
      <h2>{draft.previous?"登记新版本":"登记本机原件"}</h2>
      <div className="hd-form">
        <label>资料类型<select disabled={!!draft.previous} value={draft.type} onChange={e=>field("type",e.target.value)}>{types.map(t=><option key={t}>{t}</option>)}</select></label>
        {Object.entries({title:"名称",collection:"集合",origin:"来源与位置"}).map(([k,v])=><label key={k}>{v}<input required={k!=="collection"} value={draft[k]||""} onChange={e=>field(k,e.target.value)}/></label>)}
        <label>原件 · 6 MB 以内<input key={draft.previous||draft.derived||"new"} type="file" required onChange={e=>set(e.target.files[0])}/></label>
        <label><input type="checkbox" required checked={!!draft.a0} onChange={e=>field("a0",e.target.checked)}/> A0 公开或虚构资料，仅限本机</label>
      </div>
      <div className="hd-bar"><button type="button" onClick={()=>edit(null)}>取消</button><button className="primary" disabled={busy}>保存版本</button></div>
    </form>}
    <div className="hd-bar"><input type="search" value={q} aria-label="搜索资料" placeholder="搜索名称、来源或版本 ID" onChange={e=>search(e.target.value)}/>
      <select value={filter} aria-label="按类型筛选" onChange={e=>narrow(e.target.value)}><option value="">所有类型</option>{[...new Set(assets.map(a=>a.type))].map(k=><option key={k}>{k}</option>)}</select>
      <select value={folder} aria-label="按集合筛选" onChange={e=>group(e.target.value)}><option value="">全部集合</option>{[...new Set(assets.map(a=>a.collection).filter(Boolean))].map(k=><option key={k}>{k}</option>)}</select>
    </div>
    <div className="hd-library">
      <div><p>{rows.length} 条版本记录</p>{rows.map(a=><button className="hd-row" key={a.id} aria-pressed={a.id===item?.id} disabled={busy} onClick={()=>show(a)}>
        <Icon name={a.type==="数据表"?"table":"book"} size={17}/><b>{a.title}</b><span>{a.type}</span><span>V{a.version}</span><Icon name="next" size={15}/></button>)}</div>
      {item&&<aside>
        <div className="hd-bar"><h2>{item.title}</h2><button className="push" aria-label="收起详情" onClick={()=>see(null)}><Icon name="close" size={16}/></button></div>
        <p>{item.run?"自动研究":item.origin} · {item.collection||item.type}</p>
        <div className="hd-bar">{versions.map(a=><button disabled={busy} key={a.id} aria-pressed={item.id===a.id} onClick={()=>show(a)}>V{a.version}</button>)}
          {item.type==="数据表"?<button onClick={()=>open(item.id)}>打开表格</button>:item.type==="项目"?<button onClick={()=>go(12)}>研究项目管理</button>:item.type==="质性资料"?<button onClick={()=>go(8)}>查看混合研究</button>:item.run?<button onClick={()=>choose(item.run)}>查看研究证据</button>:<>
            <button disabled={versions.some(v=>v.version>item.version)} onClick={()=>form({previous:item.id,title:item.title,origin:item.origin,collection:item.collection,type:item.type})}>新增版本</button>
            <button onClick={()=>form({derived:item.id,type:"文本",origin:item.title+" V"+item.version})}>登记派生文本</button></>}
        </div>
        {media&&<Preview item={media}/>}
        <h3>引用与更新影响</h3>
        {impacted.length?impacted.map(r=><button key={r.id} onClick={()=>choose(r.id)}>{r.goal} · V{versions.find(a=>[r.reference?.id,r.snapshot,r.project].includes(a.id)).version} {r.reference?.location}</button>):<p>暂无自动研究引用</p>}
        {assets.filter(a=>a.derived===item.id||a.id===item.derived).map(a=><button key={a.id} onClick={()=>show(a)}>来源或派生 · {a.title}</button>)}
        <details><summary>版本与校验值</summary><pre>{item.id}{"\n"}{item.hash}</pre></details>
      </aside>}
    </div>
  </>
}
