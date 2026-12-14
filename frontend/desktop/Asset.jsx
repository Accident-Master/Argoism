import React,{useEffect,useLayoutEffect,useRef,useState} from "react";
import {Comparison,keyId,rowKey,label,show} from "./Comparison.jsx";
import {Icon} from "./icons.jsx";
import {useRows,validCandidate,confirmPublication} from "./data.js";
import {ImpactSummary} from "../research.jsx";

function Quality({table:t,rows,locate,preview,cell,draft}){
  const {fields,keys,total,missing}=t;
  const cells=total*fields.length, empty=missing.reduce((a,b)=>a+b,0);
  const validatedCount=preview&&draft?cells-empty+Number(cell.old===null)-Number(draft.value===null):null;
  const first=t.first_missing.findIndex(i=>i!==null), i=t.first_missing[first];
  const compact=total<=4&&fields.length<=6;
  const keyText=row=>keys.map(k=>row.values[fields.indexOf(k)]).join(" / ");
  const ratio=cells?Number(((cells-empty)*100/cells).toFixed(2)):"—";
  return <section className="quality">
    <div className="card-title"><h2>数据完整度</h2><small>{validatedCount!==null?"原版 "+(cells-empty)+"/"+cells+" · 草稿 "+validatedCount+"/"+cells:t.scope==="grant"?"仅授权范围":compact?"按字段定位":"全表 · 按列统计"}</small></div>
    <div className="quality-body"><div><strong>{ratio}<small> %</small></strong>
      <p>{cells} 个单元格中有 {cells-empty} 个非空</p>
      {first>=0&&<button className="locate" onClick={()=>locate(i,first)}>定位缺失值 <span>{rows[i]?keyText(rows[i]).replaceAll(" / "," · "):label(fields[first])}</span><Icon name="next" size={14}/></button>}
    </div>
    {compact?<div className="matrix" style={{gridTemplateColumns:"minmax(80px,1.32fr) repeat("+fields.length+", minmax(32px,1fr))"}}>
      <span/>{fields.map(f=><span key={f} title={f}>{label(f)}</span>)}
      {t.rows.map((r,n)=><React.Fragment key={n}><span title={keyText(r)}>{keyText(r)}</span>
        {fields.map((f,j)=>r.missing.includes(j)?<button key={f} className="hole" aria-label={"定位 "+keyText(r)+" "+f} onClick={()=>locate(n,j)}/>:<i key={f}/>)}</React.Fragment>)}
    </div>:<div className="counts">{fields.map((f,j)=><button disabled={!missing[j]} key={f} onClick={()=>locate(t.first_missing[j],j)}>
      <span>{label(f)}</span><progress max={total||1} value={total-missing[j]}/>{missing[j]} 缺失</button>)}</div>}
    </div></section>
}

function Versions({history,table,draft,go,open,grant}){
  const [expanded,setExpanded]=useState(false);
  const list=history?.versions||[],past=list.find(v=>v.version<table.version),current=list[0];
  const from=draft?table:past||table,to=draft?null:current;
  const branch=draft||Boolean(to&&from.version!==to.version);
  return <section className="versions"><div className="card-title"><h2>{grant?"授权版本":"版本演进"}</h2>
    {!grant&&<button aria-label="查看版本记录" onClick={()=>setExpanded(!expanded)}><Icon name={expanded?"down":"next"}/></button>}</div>
    <div className="graph"><svg viewBox="0 0 360 90" preserveAspectRatio="none" aria-hidden="true">
      <path d="M20 70H334" stroke="#b8bdc9" strokeWidth="2" fill="none"/>
      {branch&&<><circle cx="334" cy="70" r="4" stroke="#abb0bb" strokeWidth="1.5" fill="white"/>
        <path d="M82 70C150 70 140 18 205 18H334" fill="none" stroke="currentColor" strokeWidth="2.3"/></>}
      {[[20,70],...(branch?[[334,18]]:[])].map(([x,y])=><g key={x}><circle cx={x} cy={y} r="8.5" fill="white" stroke="currentColor" strokeWidth="2.3"/><circle cx={x} cy={y} r="3.5" fill="currentColor"/></g>)}
    </svg></div>
    <div className="version-notes"><span>V{from.version}<small>{grant?"当前授权":from.version===table.version&&past&&!draft?"正在查看":"已发布"}</small></span>
    {branch&&<span>{draft?"草稿":"V"+to.version}<small>{draft?"待确认 1 项":to.version===table.version?"当前查看":"最新发布"}</small></span>}</div>
    {expanded&&<div className="archive">{list.map(v=><button key={v.snapshot_id} onClick={()=>open(v.snapshot_id)}>
      V{v.version} · {v.version===table.version?"正在查看":v===current?"当前版本":"历史版本"}</button>)}<button onClick={()=>go(1)}>字典与恢复候选</button></div>}
  </section>
}

// Measure the rendered strings, including signs and decimal points. Never parse a research value.
function fitReviewValues(delta){
  const values=[...delta.querySelectorAll(".review-value")];
  function fit(stacked){
    delta.classList.toggle("stacked",stacked);
    for(const el of values){
      el.style.removeProperty("font-size");
      el.parentElement.classList.remove("scrollable");
      el.parentElement.removeAttribute("tabindex");
    }
    for(const el of values){
      const box=el.parentElement;
      const range=document.createRange();
      range.selectNodeContents(el);
      const width=box.getBoundingClientRect().width-4;
      const size=parseFloat(getComputedStyle(el).fontSize);
      const textWidth=range.getBoundingClientRect().width;
      if(textWidth<=width)continue;
      const fitted=Math.floor(size*width/textWidth);
      if(!stacked&&fitted<20)return false;
      el.style.fontSize=Math.max(20,fitted)+"px";
      if(range.getBoundingClientRect().width>width+2){
        if(!stacked)return false;
        box.classList.add("scrollable");
        box.tabIndex=0;
      }
    }
    return true;
  }
  if(!fit(false))fit(true);
}

function scrollReviewValue(event){
  const box=event.target.closest(".scrollable");
  if(!box||!["Home","End","ArrowLeft","ArrowRight"].includes(event.key))return;
  event.preventDefault();
  if(event.key==="Home")box.scrollLeft=0;
  else if(event.key==="End")box.scrollLeft=box.scrollWidth;
  else box.scrollLeft+=event.key==="ArrowLeft"?-60:60;
}

function Review({cell,editing,setEditing,change,discard,draft,preview,table,submit,busy,error,rebase,receipt,open,go,compare}){
  const input=useRef(),delta=useRef(),full=useRef();
  useLayoutEffect(()=>{
    const node=delta.current;
    if(!node)return;
    const fit=()=>fitReviewValues(node);
    fit();
    const observer=new ResizeObserver(fit);
    observer.observe(node);
    return ()=>observer.disconnect();
  },[cell?.old,cell?.value,editing,preview]);
  useEffect(()=>{if(editing)input.current?.focus()},[editing,cell?.id,cell?.field]);
  const target=table.version+1;
  const value=cell?.value;
  const before=cell?.old;
  const after=value===""?null:value;
  const summary=before===null?"仅补齐 1 个单元格":"仅修改 1 个单元格";
  return <section className="review">
    <div className="card-title"><h2>{receipt?"发布完成":preview?"变更明细":table.editable?"待确认的变更":"版本详情"}</h2>
      {(draft||receipt)&&<small className="badge">{receipt?"已发布":preview?"已预演":"草稿"}</small>}</div>
    {receipt?<div className="review-body"><h2>已发布 V{receipt.version}</h2><p>保留原版 V{receipt.version-1}，可随时回看。</p>
      <details><summary>查看发布回执</summary><pre>{JSON.stringify(receipt,null,2)}</pre></details>
      <div className="review-actions"><button onClick={()=>open(receipt.base)}>查看原版</button><button className="primary" onClick={()=>go(3)}>继续研究<Icon name="right"/></button></div></div>:
    !cell?<div className="review-body"><h3>V{table.version} · {table.scope==="grant"?"授权范围":"已发布"}</h3>
      <p>{table.editable?"选择表格里的非主键单元格，或从下方定位缺失值。":table.scope==="grant"?"此处只显示获准下载的行列。":"本版本仅供查阅，请通过相应的变更流程创建候选。"}</p>
      {error&&<p role="alert">{error}</p>}
      <div className="review-actions">{table.scope==="grant"?<button onClick={()=>go(9)}>返回任务</button>:<>
        <button onClick={()=>go(2)}>变更发布</button><button onClick={()=>go(3)} className="primary">继续研究<Icon name="right"/></button></>}</div></div>:
    <div className="review-body">
      <div className="key-label">{Object.entries(cell.key).map(([k,v])=><React.Fragment key={k}><span>{v}{k==="year"?" 年":""}</span><i>/</i></React.Fragment>)}<b>{label(cell.field)}</b>
        <button aria-label={editing?"完成编辑":"编辑草稿"} disabled={busy==="publish"} onClick={()=>setEditing(!editing)}><Icon name={editing?"check":"edit"}/></button></div>
      <div className="delta" ref={delta} onKeyDown={scrollReviewValue}><div><small>{preview?"V"+table.version+" 原值":"原值"}</small>
        <div className="value-window" role="group" aria-label="完整原值">
          <span className={"review-value"+(before===null?" absent":"")}>{show(before)}</span>
        </div></div>
        <svg viewBox="0 0 65 24" aria-hidden="true"><path d="M2 12h59M51 2l10 10-10 10" fill="none" stroke="currentColor" strokeWidth="2"/></svg>
        <div><small>{preview?"草稿值":before===null?"拟补入":"拟改为"}</small>
          {editing?<input ref={input} aria-label="草稿值" value={value} placeholder="缺失" onChange={e=>change(e.target.value)}
            onKeyDown={e=>{if(e.key==="Enter")setEditing(false);if(e.key==="Escape")discard()}}/>:
          <div className="value-window" role="group" aria-label="完整草稿值">
            <button className="review-value" disabled={busy==="publish"} onClick={()=>setEditing(true)}>{show(after)}</button>
          </div>}
        </div></div>
      <button className="inspect-values" onClick={()=>full.current.showModal()}>核对完整数值</button>
      <dialog ref={full} className="full-values" aria-label="核对完整数值">
        <h2>核对完整数值</h2>
        <p>V{table.version} 原值</p><code tabIndex={0}>{show(before)}</code>
        <p>草稿值</p><code tabIndex={0}>{show(after)}</code>
        <button onClick={()=>full.current.close()}>关闭核对</button>
      </dialog>
      <div className="review-copy">{preview?<><b><Icon name="branch" size={17}/>发布后生成 V{target}，保留 V{table.version}。</b><p>滑动只改变视图，不会修改或发布数据。</p></>:
        <><b>{draft?summary:"尚未修改"}</b><p>{editing?"留空表示缺失。按 Enter 完成编辑。":"预览不会改动已发布的 V"+table.version+"。"}</p></>}
        {preview&&<details><summary>影响与修订依据 · {preview.research_impact?"查看影响":"尚未核实"}</summary>
          <ImpactSummary report={preview.research_impact}/><code>{preview.bound_hash}</code></details>}
        {error&&<p className="danger" role="alert">{error}</p>}
      </div>
      <div className="review-actions">
        {(editing||preview||compare)&&<button disabled={busy==="publish"} onClick={preview?()=>{change(value);setEditing(true)}:discard}>{preview?"返回":"取消"}</button>}
        {rebase?<button onClick={rebase} className="primary">核对新基线</button>:
          <button className="primary" disabled={!draft||!!busy} onClick={submit}>
            {busy?"正在处理…":preview?"确认发布为 V"+target:"查看变更预览"}<Icon name={preview?"check":"right"}/></button>}
      </div>
    </div>}
  </section>
}

export function Asset({api,meta,history,open,go,receipt,grant,saved,dirty}){
  const {rows,table,error,need,load}=useRows(api,meta.snapshot_id,grant);
  const [cell,setCell]=useState(null),[editing,setEditing]=useState(false),[locate,setLocate]=useState();
  const [preview,setPreview]=useState(),[busy,setBusy]=useState(""),[message,setMessage]=useState("");
  const [conflict,setConflict]=useState(false);
  const revision=useRef(0),lock=useRef(false);
  const version=meta.version;
  const head=history?.head_snapshot_id===meta.snapshot_id;
  const draft=cell&&(cell.value===""?null:cell.value)!==cell.old?{value:cell.value===""?null:cell.value}:null;
  const active=Boolean(draft&&!preview);
  useEffect(()=>{
    if(!preview||busy)return;
    let alive=true;
    const check=async()=>{
      try{
        const state=await api("/changes/"+preview.candidate_id);
        if(!alive)return;
        if(!validCandidate(state,meta.snapshot_id)||state.impact_hash!==preview.impact_hash||state.bound_hash!==preview.bound_hash){
          setPreview(null);setConflict(state.head_snapshot_id!==meta.snapshot_id);setMessage("基线、候选或下游影响已更新，请重新核对并预演");
        }
      }catch(e){if(alive){setPreview(null);setMessage(e.message)}}
    };
    window.addEventListener("focus",check);
    return ()=>{alive=false;window.removeEventListener("focus",check)};
  },[preview,busy]);
  useEffect(()=>{
    dirty.current=active||busy==="publish";
    const warn=e=>{if(dirty.current){e.preventDefault();e.returnValue=true}};
    window.addEventListener("beforeunload",warn);
    return ()=>{dirty.current=false;window.removeEventListener("beforeunload",warn)};
  },[active,busy]);
  useEffect(()=>()=>{revision.current++},[]);
  function invalidate(){
    revision.current++;setPreview(null);setBusy("");setMessage("");setConflict(false);lock.current=false;
  }
  function discard(){invalidate();setCell(null);setEditing(false)}
  function change(value){
    const stale=preview||busy||message.includes("内容已改");
    invalidate();if(!head)setConflict(true);setCell({...cell,value});if(stale)setMessage("内容已改，重新预演");
  }
  function pick(row,n,j){
    if(lock.current&&busy==="publish")return;
    if(!table.editable)return;
    const key=rowKey(table,row),id=keyId(table.keys,key),field=table.fields[j];
    if(cell?.id===id&&cell.field===field){setEditing(true);return}
    if(active&&!confirm("放弃尚未保存的草稿，编辑其他单元格？"))return;
    invalidate();
    setCell({key,id,field,old:row.values[j],value:row.values[j]??""});setEditing(true);
    if(!head){setConflict(true);setMessage("这是历史版本。请核对新基线或从版本记录创建恢复候选。")}
  }
  async function find(edit,base,rev){
    const id=keyId(base.keys,edit.key),j=base.fields.indexOf(edit.column);
    if(j<0||base.keys.includes(edit.column))return;
    for(let i=0;i<base.total;i+=128){
      const part=await load(i);
      if(!part||revision.current!==rev)return;
      const at=part.rows.findIndex(row=>keyId(base.keys,rowKey(base,row))===id);
      if(at>=0)return {id,key:edit.key,field:edit.column,old:part.rows[at].values[j],value:edit.value??"",row:i+at};
    }
  }
  useEffect(()=>{
    if(!table||!saved||!saved.patch?.length)return;
    const rev=revision.current;
    find(saved.patch[0],table,rev).then(next=>{
      if(rev!==revision.current)return;
      if(!next){setMessage("主键或字段无法对齐，请返回变更发布核对逐键差异。");return}
      setCell(next);setLocate({row:next.row});
      if(saved.rebased)setMessage("已切换基线，请核对原值后重新预演");
      else if(saved.state==="draft"&&head)setMessage("尚未预演，请核对原值和草稿");
      else if(validCandidate(saved,meta.snapshot_id)&&head)setPreview(saved);
      else{setMessage("基线已更新，请重新核对");setConflict(true)}
    });
  },[table,saved]);
  async function jump(n,j){
    const rev=revision.current;
    const part=await load(n);
    if(part&&rev===revision.current){pick(part.rows[n-part.offset],n,j);setLocate({row:n,field:j})}
  }
  async function submit(){
    if(lock.current||!draft)return;
    lock.current=true;
    const rev=++revision.current;
    setBusy(preview?"publish":"preview");setEditing(false);setMessage("");
    try{
      if(preview){
        const result=await confirmPublication(api,preview);
        if(revision.current===rev){dirty.current=false;await open(result.snapshot_id,null,{...result,base:meta.snapshot_id})}
      }else{
        if(!head)throw Error("NEEDS_REBASE · 基线已更新");
        const body={kind:"patch",dataset_id:meta.dataset_id,base_snapshot_id:meta.snapshot_id,reason:"资产明细修订",
          patch_or_file_token:[{key:cell.key,column:cell.field,value:draft.value}]};
        const created=await api("/changes",body);
        if(rev!==revision.current)return;
        const path="/changes/"+created.candidate_id;
        const check=await api(path+"/preview",{});
        if(rev!==revision.current)return;
        const current=await api(path);
        if(rev!==revision.current)return;
        if(!validCandidate(current,meta.snapshot_id))throw Error("NEEDS_REBASE · 基线已更新，请重新核对");
        if(current.candidate_id!==created.candidate_id||check.bound_hash!==current.bound_hash||
           check.diff_hash!==current.diff_hash||current.patch.length!==1||current.diff.cells.length!==1||
           current.patch[0].column!==cell.field||keyId(table.keys,current.patch[0].key)!==cell.id||
           current.patch[0].value!==draft.value)throw Error("预演未对齐，请在变更发布查看逐键差异");
        setPreview(current);
      }
    }catch(e){
      if(rev!==revision.current)return;
      setMessage(e.message);
      if(/NEEDS_REBASE|IMPACT_CHANGED|PREVIEW_MISMATCH|ACCESS_DENIED/.test(e.message))setPreview(null);
      if(e.message.includes("NEEDS_REBASE"))setConflict(true);
    }finally{if(rev===revision.current){lock.current=false;setBusy("")}}
  }
  async function rebase(){
    try{
      const next=await api("/datasets/"+meta.dataset_id+"/versions");
      await open(next.head_snapshot_id,{rebased:true,patch:[{key:cell.key,column:cell.field,value:cell.value}]});
    }catch(e){setMessage(e.message)}
  }
  const title=<div className="asset-title"><div><div className="title-row"><h1>{meta.name}</h1><span className="badge">V{version}</span></div>
    <div className="facts">{meta.files?.[0]&&!grant&&<code>{meta.files[0].logical_path}</code>}
      {table?.years&&<span>{[...new Set(table.years)].join(" – ")}</span>}
      {table?.cities&&<span>{table.cities} 个城市</span>}
      {table&&<span>{grant?"授权范围 · ":""}{table.total} 行 × {table.fields.length} 列</span>}</div></div>
    {!grant&&<button onClick={()=>go(1)}><Icon name="book"/>数据字典</button>}</div>;
  return <div className="asset">{title}
    {!table?<section className="panel">{error||"正在核验快照…"} {error&&<button onClick={()=>go(grant?9:1)}>{grant?"返回任务":"查看字典与原件"}</button>}</section>:
    <div className="asset-grid">
      <Comparison {...{table,rows,need,locate,draft,validated:!!preview,selected:cell,select:pick}}/>
      <Review {...{table,cell,editing,setEditing,draft,change,discard,preview,submit,busy,error:message,
        rebase:conflict?rebase:null,receipt:cell?null:receipt,open,go}}/>
      <Quality table={table} rows={rows} locate={jump} {...{preview,cell,draft}}/>
      <Versions {...{history,table,draft,go,open,grant}}/>
    </div>}
  </div>
}
