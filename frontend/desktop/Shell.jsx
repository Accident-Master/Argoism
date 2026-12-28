import React,{useState,useEffect,useRef} from "react";
import {Icon,Logo} from "./icons.jsx";
import {roles} from "../team/service.js";
import "./system.css";
import "./asset.css";
import "./table.css";
import "./motion.css";
import "./window.css";

export const pages=["资产目录","资产字典","变更发布","会话与委托","运行与回执","CDA 对齐","多格式导入","研究主库","混合研究","团队协作","数据资产","工作台","研究项目","研究空间","研究资产库","扩展中心"];
export const grouped=[0,1,2,5,6,10];

export function WindowControls({maximized,active,onAction}){
  return <div className={`win-controls${active?"":" is-inactive"}`} role="group" aria-label="窗口控制">
    <button type="button" className="win-btn" aria-label="最小化" title="最小化" onClick={()=>onAction("minimize")}>
      <svg aria-hidden="true" width="10" height="10" viewBox="0 0 10 10"><path d="M0 5h10" stroke="currentColor" strokeWidth="1"/></svg>
    </button>
    <button type="button" className="win-btn" aria-label={maximized?"还原":"最大化"} title={maximized?"还原":"最大化"} onClick={()=>onAction("toggle_maximize")}>
      {maximized
        ?<svg aria-hidden="true" width="10" height="10" viewBox="0 0 10 10" fill="none" stroke="currentColor" strokeWidth="1"><path d="M2.5 2.5V.5h7v7h-2"/><rect x=".5" y="2.5" width="7" height="7"/></svg>
        :<svg aria-hidden="true" width="10" height="10" viewBox="0 0 10 10" fill="none" stroke="currentColor" strokeWidth="1"><rect x=".5" y=".5" width="9" height="9"/></svg>}
    </button>
    <button type="button" className="win-btn is-close" aria-label="关闭" title="关闭" onClick={()=>onAction("close")}>
      <svg aria-hidden="true" width="10" height="10" viewBox="0 0 10 10" stroke="currentColor" strokeWidth="1.1"><path d="M.5.5l9 9M9.5.5l-9 9"/></svg>
    </button>
  </div>;
}

export function Shell({page,go,settings,toggle,mode,meta,open,team,owner,api,children,notice,error,busy}){
  const [collapsed,fold]=useState(false),[query,search]=useState(""),[results,setResults]=useState(null);
  const [menu,setMenu]=useState(false);
  const [toolsOpen,setToolsOpen]=useState(false);
  const [hostState,setHostState]=useState(()=>({
    native:typeof window!=="undefined"&&window.__argoHost?.kind==="webview2",
    maximized:false,active:true,
  }));
  const input=useRef(),panel=useRef();
  const detail=page===10, role=team?.role;
  const restricted=role&&role!=="owner";
  const asset=grouped.includes(page), title=detail?meta?.name:pages[page];
  const [expanded,expand]=useState(!detail);
  useEffect(()=>{
    if(typeof window==="undefined"||window.__argoHost?.kind!=="webview2")return;
    setHostState(s=>({...s,native:true}));
    document.documentElement.classList.add("argo-native-host");
    if(typeof window.__argoHostCall!=="function"){
      window.__argoHostCall=payload=>{try{window.chrome?.webview?.postMessage(payload);}catch{}};
    }
    document.documentElement.style.setProperty("--host-controls-w","138px");
    document.documentElement.style.setProperty("--host-top-h","50px");
    const wv=window.chrome?.webview;
    const onMsg=ev=>{
      const d=ev?.data;
      if(d&&d.type==="host_state"){
        setHostState({native:true,maximized:Boolean(d.maximized),active:d.active!==false});
      }
    };
    wv?.addEventListener?.("message",onMsg);
    try{window.__argoHostCall?.({type:"ui_ready"});}catch{}
    return ()=>wv?.removeEventListener?.("message",onMsg);
  },[]);
  const sendWinAction=action=>{try{window.__argoHostCall?.({type:"window_control",action});}catch{}};
  useEffect(()=>{expand(!detail);panel.current.scrollTop=0;search("");setMenu(false)},[page,meta?.snapshot_id]);
  useEffect(()=>{
    const main=panel.current;
    if(!main)return;
    let timer;
    const show=()=>{main.classList.add("is-scrolling");clearTimeout(timer);timer=setTimeout(()=>main.classList.remove("is-scrolling"),900);};
    main.addEventListener("scroll",show,{passive:true});
    return ()=>{main.removeEventListener("scroll",show);clearTimeout(timer);main.classList.remove("is-scrolling")};
  },[]);
  useEffect(()=>{
    const listen=e=>{
      if(e.key==="/"&&!e.ctrlKey&&!e.metaKey&&!/INPUT|TEXTAREA|SELECT/.test(e.target.tagName)){
        e.preventDefault();fold(false);requestAnimationFrame(()=>input.current?.focus());
      }
      if(e.key==="Escape"){
        if(e.target.closest(".space-menu"))document.querySelector(".sidebar .space")?.focus();
        if(e.target.closest(".hits"))input.current?.focus();
        setMenu(false);search("");
      }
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
  const priorScroll=useRef(0);
  useEffect(()=>{
    const main=panel.current;
    if(settings){priorScroll.current=main.scrollTop;main.scrollTop=0}
    else if(priorScroll.current){main.scrollTop=priorScroll.current;priorScroll.current=0}
  },[settings]);
  const moveFocus=e=>{
    if(!["ArrowDown","ArrowUp","Home","End"].includes(e.key))return;
    const buttons=[...e.currentTarget.querySelectorAll("button:not(:disabled)")].filter(b=>b.offsetWidth);
    if(!buttons.length)return;
    e.preventDefault();
    const i=buttons.indexOf(document.activeElement);
    buttons[e.key==="Home"?0:e.key==="End"?buttons.length-1:(i+(e.key==="ArrowUp"?-1:1)+buttons.length)%buttons.length].focus();
  };
  const navigate=i=>{search("");go(i)};
  const choices=(restricted?items:[...items,1,2,6,5,3,...(desk?[13,14,15]:[])]).filter(i=>pages[i].includes(query)||names[i]?.includes(query));
  function entry(i,sub=false){
    const current=sub?page===i:i===0?asset:i===page;
    const text=desk&&i===12?"手动研究项目":sub?pages[i]:names[i]||pages[i];
    return <button key={i} title={text} aria-label={i===4||i===12?pages[i]:text} aria-current={!settings&&current?"page":undefined}
      onClick={()=>i===0&&!sub&&!restricted?asset?expand(!expanded):navigate(0):navigate(i)}>
      {!sub&&<Icon name={icon[i]}/>}<span>{text}</span>{i===0&&!sub&&!restricted&&<Icon name="down" size={15}/>}
    </button>
  }
  return <div className={"v3"+(collapsed?" folded":"")+(hostState.native?" is-native":"")}>
    <a href="#main" className="skip">跳到正文</a>
    <aside className="sidebar">
      <div className="wordmark">
        <Logo/>
        <button aria-label={collapsed?"展开侧栏":"收起侧栏"} aria-expanded={!collapsed}
          title={collapsed?"展开侧栏":"收起侧栏"} onClick={()=>fold(!collapsed)}>
          {collapsed?<Logo compact/>:<Icon name="sidebar" size={18}/>}
        </button>
      </div>
      <div className="quick" onKeyDown={e=>{if(query&&["ArrowDown","ArrowUp"].includes(e.key))moveFocus(e)}}><Icon name="search" size={18}/><input placeholder="搜索" aria-label="搜索资产或功能" ref={input}
        value={query} onChange={e=>search(e.target.value)}/><kbd>/</kbd>
        {query&&<div className="hits">{choices.map(i=><button key={i} onClick={()=>navigate(i)}>{pages[i]}</button>)}
          {results?.map(m=><button key={m.snapshot_id} onClick={()=>{search("");open(m.snapshot_id)}}>{m.name}</button>)}
          {!choices.length&&!results?.length&&<small>{owner&&!results?"正在查找…":"未找到结果"}</small>}</div>}</div>
      <nav aria-label="主导航" onKeyDown={moveFocus}>{desk?<>{entry(13)}
        <div className="children">{[12,11,4].map(i=>entry(i,true))}</div>
        {entry(14)}
        <div className="children">
          <button key={0} aria-current={!settings&&page===0?"page":undefined} aria-expanded={toolsOpen} aria-controls="asset-tools"
            onClick={()=>{if(page===0&&toolsOpen)setToolsOpen(false);else{navigate(0);setToolsOpen(true);}}}>
            <span>数据资产</span><Icon name="down" size={15}/>
          </button>
          {toolsOpen&&<div className="children asset-tools" id="asset-tools" role="group" aria-label="资产工具">
            {[6,1,2,5].map(i=>entry(i,true))}
          </div>}
          {entry(7,true)}{entry(8,true)}
        </div>
        {entry(15)}
        </>:<><small>研究空间</small>
        {items.map(i=><React.Fragment key={i}>{entry(i)}
          {i===0&&expanded&&!restricted&&<div className="children">{[0,6,1,2,5].map(j=>entry(j,true))}</div>}</React.Fragment>)}</>}
        {meta&&!restricted&&<div className="anchor">
          <small>当前资产</small><button title={meta.name} onClick={()=>go(10)}><Icon name="table"/><span>{meta.name}</span></button>
          <div className="children"><button onClick={()=>go(1)}>数据字典</button><button onClick={()=>go(1,true)}>版本记录</button></div></div>}
        <div className="lower">{!restricted&&(desk?<div className="children">{entry(3,true)}</div>:entry(3))}
          <button aria-current={settings?"page":undefined} aria-expanded={settings} title="设置与备份" onClick={toggle}><Icon name="settings"/><span>{desk?"设置":"设置与备份"}</span></button></div>
      </nav>
      <button className="space" onClick={()=>setMenu(!menu)} aria-expanded={menu}>
        <b>{mode?"组":"A"}</b><span>{mode?"团队空间":"个人空间"}<small>{role?roles[role]:owner?"本地模式":"本机服务"}</small></span><Icon name="down" size={15}/></button>
      {menu&&<div className="space-menu" onKeyDown={moveFocus}><small>当前实例 · {mode?"PostgreSQL":"SQLite"}</small>
        <button onClick={()=>{setMenu(false);toggle(true)}}>连接与身份设置</button>
        {mode&&<button onClick={()=>navigate(9)}>团队协作</button>}</div>}
    </aside>
    {hostState.native&&<div className="win-rail" aria-label="窗口标题栏"><WindowControls maximized={hostState.maximized} active={hostState.active} onAction={sendWinAction}/></div>}
    <main ref={panel} id="main" tabIndex="-1">
      <header className="crumb" onContextMenu={hostState.native?e=>{if(!e.target.closest("button,a,input,select,textarea")){e.preventDefault();sendWinAction("system_menu");}}:undefined}>
        <Icon name={asset?"folder":icon[page]||"grid"} size={17}/>
        {!settings&&asset&&!restricted&&<><button onClick={()=>navigate(0)}>数据资产</button><Icon name="next" size={15}/></>}
        <span>{settings?"设置与备份":restricted?names[page]||title:title}</span>
        <small>{meta&&asset?(meta.synthetic?"虚构数据演示":"A0 公开资料"):role?roles[role]:"A0 研究空间"}</small>
      </header>
      <div className={"workspace"+(settings&&!restricted?" settings-view":"")} data-page={page}>
        {!settings&&page<13&&!detail&&!(page===12&&owner)&&<h1>{restricted?names[page]||title:title}</h1>}
        {notice&&(settings||!detail&&page<13||error||busy)&&<div className={error?"notice danger":"notice"} role={error?"alert":"status"}>{notice}</div>}
        {children}
      </div>
    </main>
  </div>
}
