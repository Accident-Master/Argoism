import React,{useRef,useEffect,useLayoutEffect,useState,useMemo} from "react";
import {flushSync} from "react-dom";
import {Icon} from "./icons.jsx";

export const label=f=>({city_id:"城市",year:"年份",population:"人口",gdp:"GDP"}[f] || f);
export const show=v=>v===null?"缺失":v===""?"空串":v===undefined?"未加载":String(v);
export const rowKey=(table,row)=>Object.fromEntries(table.keys.map(k=>[k,row.values[table.fields.indexOf(k)]]));
export const keyId=(keys,key)=>JSON.stringify(keys.map(k=>String(key[k])));
const clamp=n=>Math.min(100,Math.max(0,n));

export function Segments({value,select,disabled}){
  return <div className="segments" role="group" aria-label="数据版本">
    {[[100,"原版"],[50,"对照"],[0,"草稿"]].map(([n,text])=>
      <button key={n} disabled={disabled&&n!==100} aria-pressed={value===n||(n===50&&value>0&&value<100)}
        onClick={()=>select(n)}>{n===50&&<Icon name="cut" size={16}/>}{text}</button>)}
  </div>
}

// Writes only the mask and handle during a gesture. The table is never measured per move.
function useDivider(active,initial){
  const root=useRef(), handle=useRef(), frame=useRef(), drag=useRef(), last=useRef(100);
  const [mode,setMode]=useState(100);
  function paint(n){
    const p=clamp(n);
    last.current=p;
    root.current.style.setProperty("--split",p+"%");
    handle.current?.setAttribute("aria-valuenow",String(Math.round(p)));
    handle.current?.setAttribute("aria-valuetext","原版可见 "+Math.round(p)+"%");
  }
  function select(n){
    if(drag.current)return;
    root.current.classList.add("switching");
    paint(n);setMode(n);
  }
  useLayoutEffect(()=>{select(active?initial:100)},[active,initial]);
  function finish(event,rollback){
    const d=drag.current;
    if(!d||event.pointerId!=null&&event.pointerId!==d.id)return;
    drag.current=null;
    cancelAnimationFrame(frame.current);
    const end=rollback?d.start:clamp(d.start+(event.clientX-d.x)*100/d.width);
    paint(end);setMode(end);
    root.current.classList.remove("dragging");
    if(handle.current.hasPointerCapture(d.id))handle.current.releasePointerCapture(d.id);
  }
  useEffect(()=>{
    const cancel=e=>{if(e.key==="Escape")finish(e,true)};
    window.addEventListener("keydown",cancel);
    return ()=>{window.removeEventListener("keydown",cancel);cancelAnimationFrame(frame.current)};
  },[]);
  const props={ref:handle, role:"slider",tabIndex:0,"aria-label":"原版可见比例","aria-valuemin":0,"aria-valuemax":100,
    onPointerDown:e=>{
      if(e.button!==0||!e.isPrimary||drag.current)return;
      const box=root.current.getBoundingClientRect();
      const start=clamp((handle.current.getBoundingClientRect().x+16-box.x)*100/box.width);
      root.current.classList.remove("switching");paint(start);
      drag.current={start,x:e.clientX,width:box.width,id:e.pointerId};
      handle.current.setPointerCapture(e.pointerId);
      root.current.classList.add("dragging");
    },
    onPointerMove:e=>{
      const d=drag.current;
      if(!d||e.pointerId!==d.id)return;
      cancelAnimationFrame(frame.current);
      const n=d.start+(e.clientX-d.x)*100/d.width;
      frame.current=requestAnimationFrame(()=>paint(n));
    },
    onPointerUp:e=>finish(e,false),onPointerCancel:e=>finish(e,true),onLostPointerCapture:e=>finish(e,true),
    onKeyDown:e=>{
      if(drag.current)return;
      const step=e.shiftKey?10:2;
      const n={ArrowLeft:last.current-step,ArrowRight:last.current+step,Home:0,End:100}[e.key];
      if(n===undefined)return;
      e.preventDefault();root.current.classList.remove("switching");paint(n);setMode(clamp(n));
    }};
  return {root,props,mode,select};
}

// Only reorder the view. Editing, locating and draft comparisons use source indices.
function columnLayout({fields,keys,types,total},freeze,expanded){
  const names=new Set(keys);
  for(const name of ["城市","区县","省份"]){
    if(keys.includes(name+"代码")&&fields.includes(name))names.add(name);
  }
  if(keys.includes("city_id")&&fields.includes("city_name"))names.add("city_name");
  const indices=fields.map((_,i)=>i);
  const fixed=indices.filter(i=>names.has(fields[i]));
  const order=freeze?[...fixed,...indices.filter(i=>!names.has(fields[i]))]:indices;
  const gutter=total>=10000?66:52;
  const widths=fields.map((field,i)=>{
    const base=types[i]==="string"?136:104;
    // Leave room for two lines of long indicator names in the expanded view.
    return expanded&&!names.has(field)?Math.max(base,Math.min(220,32+field.length*8)):base;
  });
  const compact=fields.length===4&&!freeze;
  const pinWidth=freeze?fixed.reduce((w,i)=>w+widths[i],gutter):0;
  // Reserve horizontal space for scrolling metrics even in a narrow pane.
  const size=w=>pinWidth?"min("+w+"px,"+(w*65/pinWidth)+"cqw)":w+"px";
  const tracks=[size(gutter)],pins={};
  let offset=gutter,scrollWidth=0;
  for(const i of order){
    const w=widths[i];
    if(freeze&&names.has(fields[i])){
      pins[i]={style:{left:size(offset)},"data-pin":i===fixed.at(-1)?"last":""};
      tracks.push(size(w));offset+=w;
    }else{
      tracks.push("minmax("+w+"px,1fr)");scrollWidth+=w;
    }
  }
  return {order,pins,compact,tracks:compact?"9.5% 21.5% 17.5% 22% 29.5%":tracks.join(" "),
    min:compact?480:"calc("+size(offset)+" + "+scrollWidth+"px)",padding:size(pinWidth),names:fixed.map(i=>fields[i]).join("、")};
}

export function Comparison({table,rows,select,selected,draft,validated,locate,need,title="数据预览",fallback}){
  const scroll=useRef(), [start,setStart]=useState(0);
  const {keys,fields,types,total,version}=table;
  const index=fields.indexOf(selected?.field);
  const active=Boolean(draft&&!fallback);
  const {root,props,mode,select:switchTo}=useDivider(active,validated?50:100);
  const h=62;
  const [freeze,setFreeze]=useState(fields.length>=20&&keys.length>0);
  const [cell,setCell]=useState(null),[copied,copy]=useState("");
  const viewer=useRef();
  const [expanded,setExpanded]=useState(false);
  const sheet=useRef(),expandButton=useRef(),anchor=useRef(),transition=useRef();
  const header=useRef(),highlight=useRef(),readout=useRef();
  const {order,pins,compact,tracks,min,padding,names}=useMemo(
    ()=>columnLayout(table,freeze,expanded),[table,freeze,expanded]);
  const gutterPin=freeze?{"data-pin":"",style:{left:0}}:{};
  // Keep hover feedback out of the virtual row renderer, even on very wide tables.
  function inspect(cell){
    const next=cell&&header.current.children[cell.dataset.column];
    if(next!==highlight.current){
      highlight.current?.removeAttribute("data-inspected");
      next?.setAttribute("data-inspected","");
      highlight.current=next;
    }
    if(readout.current){
      const button=cell?.firstElementChild;
      readout.current.textContent=button?label(button.dataset.field)+"　"+button.title:"";
    }
  }
  useLayoutEffect(()=>{inspect(null)},[freeze,expanded,mode]);
  useEffect(()=>()=>transition.current?.skipTransition(),[]);
  function toggleSize(){
    const el=scroll.current,edge=el.getBoundingClientRect().left;
    const boundary=el.querySelector(".columns>[data-pin=last]")?.getBoundingClientRect().right??edge;
    const item=[...el.querySelectorAll(".columns>span:not([data-pin])")].find(node=>
      node.getBoundingClientRect().right>boundary+1);
    anchor.current={item,x:item?item.getBoundingClientRect().left-edge:0,
      end:el.scrollLeft>0&&el.scrollWidth-el.clientWidth-el.scrollLeft<1,
      bottom:el.scrollTop>0&&el.scrollHeight-el.clientHeight-el.scrollTop<1};
    transition.current?.skipTransition();
    if(!document.startViewTransition||matchMedia("(prefers-reduced-motion: reduce)").matches){
      setExpanded(!expanded);return;
    }
    // Capture only the two settled layouts. Never resize thousands of live cells per frame.
    const motion=document.startViewTransition(()=>{
      if(sheet.current)flushSync(()=>setExpanded(!expanded));
    });
    transition.current=motion;
    motion.finished.then(()=>{if(transition.current===motion)transition.current=null});
  }
  useLayoutEffect(()=>{
    const el=scroll.current,point=anchor.current;
    if(point){
      if(point.bottom)el.scrollTop=el.scrollHeight;
      if(point.end)el.scrollLeft=el.scrollWidth;
      else if(point.item)el.scrollLeft+=point.item.getBoundingClientRect().left-el.getBoundingClientRect().left-point.x;
      anchor.current=null;
    }
    if(!expanded)return;
    const outside=[];
    for(let node=sheet.current;node&&!node.classList.contains("v3");node=node.parentElement){
      for(const sibling of node.parentElement.children){
        if(sibling!==node&&!sibling.inert){sibling.inert=true;outside.push(sibling)}
      }
    }
    expandButton.current.focus({preventScroll:true});
    const escape=e=>{
      if(e.key==="Escape"&&!viewer.current?.open&&!root.current.classList.contains("dragging"))expandButton.current.click();
    };
    window.addEventListener("keydown",escape);
    return ()=>{window.removeEventListener("keydown",escape);outside.forEach(node=>node.inert=false)};
  },[expanded]);
  const [windowSize,setWindowSize]=useState(12);
  const end=Math.min(start+windowSize,total);
  // Horizontal scrolling is native. Only the comparison mask needs its offset.
  function syncMask(el){
    if(active)root.current.style.setProperty("--dx",el.scrollLeft+"px");
  }
  useLayoutEffect(()=>{
    if(!locate)return;
    scroll.current.scrollTop=Math.max(0,(locate.row-3)*h);
    setStart(Math.max(0,locate.row-4));
  },[locate]);
  useEffect(()=>{
    if(!locate)return;
    const target=locate.field==null?scroll.current.querySelector(".selected-cell"):
      scroll.current.querySelector('[aria-rowindex="'+(locate.row+2)+'"] > [role="cell"]:nth-child('+(order.indexOf(locate.field)+2)+')');
    target?.scrollIntoView({block:"nearest",inline:"nearest"});
  },[locate]);
  useEffect(()=>{if(start<end)need?.(start,end-1)},[start,end]);
  useLayoutEffect(()=>{
    const el=scroll.current;
    const resize=()=>{
      root.current.style.setProperty("--factor", el.clientWidth/Math.max(1,el.scrollWidth));
      // Reserve three rows on either side of the visible window.
      setWindowSize(Math.ceil(el.clientHeight/h)+6);
      syncMask(el);
    };
    const observer=new ResizeObserver(resize);observer.observe(el);resize();
    return ()=>observer.disconnect();
  },[tracks,active]);
  const visible=[];
  for(let i=start;i<end;i++){
    const row=rows[i], id=row?keyId(keys,rowKey(table,row)):"loading"+i;
    const chosen=row&&selected?.id===id;
    visible.push(<div key={id} role="row" aria-rowindex={i+2} style={{top:i*h}} className={"line"+(chosen?" marked":"")}>
      <span role="rowheader" {...gutterPin}>{i+1}</span>
      {order.map((j,n)=>{
        const f=fields[j];
        const editing=chosen&&j===index;
        const located=!table.editable&&locate?.row===i&&locate.field===j;
        const key=keys.includes(f);
        const value=row?.values[j];
        const text=show(value);
        return <div role="cell" key={f} data-column={n+1} {...pins[j]} className={(!key&&types[j]!=="string"?"numeric ":"")+(key?"key-field":"")}
          onClick={expanded&&row?()=>{copy("");setCell({field:f,row:i,value});viewer.current.showModal()}:undefined}
          aria-label={editing&&active?text+"，草稿 "+show(draft.value):undefined}>
          <button disabled={!row||(!expanded&&(key||!table.editable))} title={text} data-row={i} data-field={f}
            onClick={()=>{if(!expanded)select(row,i,j)}} className={editing?"selected-cell":located?"located-cell":""}>
            {editing&&<Icon name="edit" size={16}/>}<span>{text}</span>
          </button>
        </div>;
      })}
      {chosen&&active&&<div className={"mask"+(pins[index]?" pinned-draft":"")} aria-hidden="true">
        <div className="draft-cell" {...pins[index]} style={{...pins[index]?.style,gridColumn:order.indexOf(index)+2}}>
        <span className="selected-cell"><Icon name="check" size={18}/><span>{show(draft.value)}</span></span>
      </div></div>}
    </div>);
  }
  return <section ref={sheet} className={"sheet"+(expanded?" expanded":"")} aria-label={title}
    role={expanded?"dialog":undefined} aria-modal={expanded||undefined}>
    <div className="card-title">
      {expanded&&<span className="sheet-symbol"><Icon name="table" size={21}/></span>}
      <h2 title={table.name}>{expanded?table.name:title}</h2>
      {expanded&&<small className="sheet-meta"><b>V{version}</b>只读预览</small>}
      <dialog ref={viewer} className="r6-cell"><h2>{cell?.field} · 第 {(cell?.row||0)+1} 行</h2>
        <pre>{show(cell?.value)}</pre>
        <button disabled={cell?.value==null} onClick={async()=>{try{await navigator.clipboard.writeText(String(cell.value));copy("已复制")}catch{copy("请选中原文复制")}}}>{copied||"复制原值"}</button>
        <button onClick={()=>viewer.current.close()}>关闭</button>
      </dialog>
      <div className="sheet-tools">
        {expanded&&<select aria-label="跳到列" value="" onChange={e=>{
          const el=scroll.current,next=header.current.children[Number(e.target.value)+1];
          if(!next)return;
          const edge=header.current.querySelector('[data-pin=last]')?.getBoundingClientRect().right||el.getBoundingClientRect().left;
          if(!next.hasAttribute("data-pin"))el.scrollLeft+=next.getBoundingClientRect().left-edge;
          el.focus();
        }}><option value="">跳到列</option>{order.map((j,i)=><option key={j} value={i}>{fields[j]}</option>)}</select>}
        {(!expanded||active)&&<Segments value={mode} select={switchTo} disabled={!active}/>}
        {keys.length>0&&<button className="pin-toggle" aria-pressed={freeze} title={"固定在左侧："+names}
          onClick={()=>setFreeze(v=>!v)} aria-label="冻结主键"><Icon name="pin" size={16}/><span>冻结主键</span></button>}
        <button ref={expandButton} onClick={toggleSize} aria-label={expanded?"退出全屏":"全屏展开"}
          title={expanded?"退出全屏 (Esc)":"全屏展开"}><Icon name={expanded?"shrink":"expand"} size={18}/>
          <span>{expanded?"退出全屏":"全屏"}</span>{expanded&&<kbd aria-hidden="true">Esc</kbd>}</button>
      </div>
    </div>
    <div ref={root} className={"compare "+(mode===0||mode===100?"endpoint":"")} style={{"--tracks":tracks,"--row-height":h+"px"}}>
      <div className={"data-scroll"+(compact?" four-columns":"")} style={{scrollPaddingLeft:padding}} role="table" aria-label="快照行数据" tabIndex={0} ref={scroll} aria-rowcount={total+1}
        onPointerOver={expanded?e=>inspect(e.target.closest('[role="cell"]')):undefined}
        onPointerLeave={()=>inspect(null)}
        onScroll={e=>{if(highlight.current)inspect(null);setStart(Math.max(0,Math.floor(e.currentTarget.scrollTop/h)-3));syncMask(e.currentTarget)}}>
        <div className="table-plane" style={{minWidth:min}}>
          <div role="row" className="columns" ref={header}><span role="columnheader" {...gutterPin}>#</span>
          {order.map(i=>{
            const f=fields[i];
            return <span role="columnheader" title={f} key={f} {...pins[i]} className={keys.includes(f)?"key-heading":types[i]!=="string"?"numeric":""}>
              <span>{label(f)}</span>{keys.includes(f)&&<Icon name="key" size={15}/>}</span>
          })}</div>
          <div role="rowgroup" className="rows" style={{height:total*h}}>{visible}</div>
        </div>
      </div>
      {active&&<div className="divider" {...props}><span><Icon name="drag" size={23}/></span></div>}
      <footer>{active&&mode!==100?<><b>V{version} · 原版</b><div className="rail"><i/></div><b>草稿</b></>:
        <><span title={keys.join(" + ")}><Icon name="key" size={17}/>主键：{keys.map(label).join(" + ")}</span>
          {expanded&&<span className="cell-readout" ref={readout}/>}
          <span>{table.scope==="grant"?"授权范围":"全部"} {expanded?total.toLocaleString("zh-CN"):total} 行{expanded&&" × "+fields.length+" 列"}</span></>}</footer>
    </div>
    {fallback&&<p className="hint">{fallback}</p>}
  </section>
}
