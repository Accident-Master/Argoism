import React,{useState,useEffect,useRef} from "react";
import {Icon,Logo} from "./icons.jsx";
import {roles} from "../team/service.js";
import "./system.css";
import "./asset.css";
import "./table.css";
import "./motion.css";

export const pages=["资产目录","资产字典","变更发布","会话与委托","运行与回执","CDA 对齐","多格式导入","研究主库","混合研究","团队协作","数据资产","工作台","研究项目","研究空间","研究资产库","扩展中心"];
export const grouped=[0,1,2,5,6,10];

export function Shell({page,go,settings,toggle,mode,meta,open,team,owner,api,children,notice,error,busy}){
  const [collapsed,fold]=useState(false),[query,search]=useState(""),[results,setResults]=useState(null);
  const [menu,setMenu]=useState(false);
  const input=useRef(),panel=useRef();
  const detail=page===10, role=team?.role;
  const restricted=role&&role!=="owner";
  const asset=grouped.includes(page), title=detail?meta?.name:pages[page];
  const [expanded,expand]=useState(!detail);
  useEffect(()=>{expand(!detail);panel.current.scrollTop=0;search("");setMenu(false)},[page,meta?.snapshot_id]);
  useEffect(()=>{
    const listen=e=>{
      if(e.key==="/"&&!e.ctrlKey&&!e.metaKey&&!/INPUT|TEXTAREA|SELECT/.test(e.target.tagName)){
        e.preventDefault();fold(false);requestAnimationFrame(()=>input.current?.focus());
      }
      if(e.key==="Escape"){setMenu(false);search("")}
    };
    window.addEventListener("keydown",listen);
    return ()=>window.removeEventListener("keydown",listen);
  },[]);
  useEffect(()=>{
    let current=true;
    setResults(null);
    if(!query.trim()||!owner)return;
    const timer=setTimeout(async()=>{
      try{
        const {matches}=await api("/datasets?query="+encodeURIComponent(query.trim()));
        if(current)setResults([...new Map(matches.map(m=>[m.snapshot_id,m])).values()]);
      }catch{if(current)setResults([])}
    },170);
    return ()=>{current=false;clearTimeout(timer)};
  },[query,owner]);
  const items=restricted?(role==="reviewer"?[9]:[9,0,7,8,4]):[11,0,...(!mode?[12]:[]),7,8,4,...(mode?[9]:[])];
  const names=restricted?{9:role==="reviewer"?"待审内容":"我的任务",0:"获准资料",4:"运行记录"}:{0:"数据资产",4:"运行记录"};
  const desk=!mode&&!restricted;
  const icon={13:"branch",14:"database",15:"grid",12:"layers",11:"grid",0:"database",7:"layers",8:"book",4:"history",9:"users",3:"users"};
  const navigate=i=>{search("");go(i)};
  const choices=(restricted?items:[...items,1,2,6,5,3,...(desk?[13,14,15]:[])]).filter(i=>pages[i].includes(query)||names[i]?.includes(query));
  function entry(i,sub=false){
    const current=sub?page===i:i===0?asset:i===page;
    const text=sub?pages[i]:names[i]||pages[i];
    return <button key={i} title={text} aria-label={i===4?pages[4]:text} aria-current={current?"page":undefined}
      onClick={()=>i===0&&!sub&&!restricted?asset?expand(!expanded):navigate(0):navigate(i)}>
      {!sub&&<Icon name={icon[i]}/>}<span>{text}</span>{i===0&&!sub&&!restricted&&<Icon name="down" size={15}/>}
    </button>
  }
  return <div className={"v3"+(collapsed?" folded":"")}>
    <a href="#main" className="skip">跳到正文</a>
    <aside className="sidebar">
      <div className="wordmark"><Logo/><b>Argoism</b><button aria-label={collapsed?"展开侧栏":"收起侧栏"} onClick={()=>fold(!collapsed)}><Icon name="sidebar"/></button></div>
      <div className="quick"><Icon name="search" size={18}/><input placeholder="搜索" aria-label="搜索资产或功能" ref={input}
        value={query} onChange={e=>search(e.target.value)}/><kbd>/</kbd>
        {query&&<div className="hits">{choices.map(i=><button key={i} onClick={()=>navigate(i)}>{pages[i]}</button>)}
          {results?.map(m=><button key={m.snapshot_id} onClick={()=>{search("");open(m.snapshot_id)}}>{m.name}</button>)}
          {!choices.length&&!results?.length&&<small>{owner&&!results?"正在查找…":"未找到结果"}</small>}</div>}</div>
      <nav aria-label="主导航">{desk?<>{entry(13)}
        <div className="children">{[12,11,4].map(i=>entry(i,true))}</div>
        {entry(14)}
        <div className="children">{[0,7,8].map(i=>i===0?<button key={0} aria-current={asset?"page":undefined} onClick={()=>navigate(0)}>数据资产</button>:entry(i,true))}
          {asset&&page!==10&&[6,1,2,5].map(i=>entry(i,true))}
        </div>
        {entry(15)}
        </>:<><small>研究空间</small>
        {items.map(i=><React.Fragment key={i}>{entry(i)}
          {i===0&&expanded&&!restricted&&<div className="children">{[0,6,1,2,5].map(j=>entry(j,true))}</div>}</React.Fragment>)}</>}
        {meta&&!restricted&&<div className="anchor">
          <small>当前资产</small><button title={meta.name} onClick={()=>go(10)}><Icon name="table"/><span>{meta.name}</span></button>
          <div className="children"><button onClick={()=>go(1)}>数据字典</button><button onClick={()=>go(1,true)}>版本记录</button></div></div>}
        <div className="lower">{!restricted&&(desk?<div className="children">{entry(3,true)}</div>:entry(3))}
          <button aria-expanded={settings} title="设置与备份" onClick={toggle}><Icon name="settings"/><span>{desk?"设置":"设置与备份"}</span></button></div>
      </nav>
      <button className="space" onClick={()=>setMenu(!menu)} aria-expanded={menu}>
        <b>{mode?"组":"A"}</b><span>{mode?"团队空间":"个人空间"}<small>{role?roles[role]:owner?"本地模式":"本机服务"}</small></span><Icon name="down" size={15}/></button>
      {menu&&<div className="space-menu"><small>当前实例 · {mode?"PostgreSQL":"SQLite"}</small>
        <button onClick={()=>{setMenu(false);toggle(true)}}>连接与身份设置</button>
        {mode&&<button onClick={()=>navigate(9)}>团队协作</button>}</div>}
    </aside>
    <main ref={panel} id="main" tabIndex="-1">
      <header className="crumb"><Icon name={asset?"folder":icon[page]||"grid"} size={18}/>
        {asset&&!restricted&&<><button onClick={()=>navigate(0)}>数据资产</button><Icon name="next" size={16}/></>}
        <span>{restricted?names[page]||title:title}</span><small>{meta&&asset?(meta.synthetic?"虚构数据演示":"A0 公开资料"):role?roles[role]:"A0 研究空间"}</small>
      </header>
      <div className="workspace">
        {page<13&&!detail&&!(page===12&&owner)&&<h1>{restricted?names[page]||title:title}</h1>}
        {notice&&(!detail&&page<13||error||busy)&&<div className={error?"notice danger":"notice"} role={error?"alert":"status"}>{notice}</div>}
        {children}
      </div>
    </main>
  </div>
}
