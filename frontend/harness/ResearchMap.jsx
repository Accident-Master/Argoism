import React,{useState,useMemo,useRef} from "react";
import dagre from "@dagrejs/dagre";

function route(points){
 let path="M"+points[0].join(",");
 for(let i=1;i<points.length-1;i++){
   const [x,y]=points[i],toward=([a,b])=>{
    const f=Math.min(.48,12/(Math.hypot(a-x,b-y)||1));
    return (x+(a-x)*f)+","+(y+(b-y)*f)
   };
   path+=" L"+toward(points[i-1])+" Q"+x+","+y+" "+toward(points[i+1])
 }
 return path+" L"+points.at(-1).join(",")
}
export function layout(nodes,fold){
 const g=new dagre.graphlib.Graph().setGraph({rankdir:"LR",marginx:25,marginy:25,nodesep:24,ranksep:66,edgesep:18}).setDefaultEdgeLabel(()=>({}));
 for(const [k,n] of Object.entries(nodes)){
   g.setNode(k,{width:fold?152:Math.min(214,Math.max(162,n.title.length*13+48)),height:fold?48:n.title.length>10?90:74})
 }
 for(const [k,n] of Object.entries(nodes))for(const d in n.deps)g.setEdge(d,k);
 dagre.layout(g);
 const ranks=[...new Set(g.nodes().map(k=>g.node(k).x))].sort((a,b)=>a-b);
 const edges=g.edges().map(({v,w})=>{
   const a=g.node(v),b=g.node(w),p=g.edge(v,w).points;
   // Route through Dagre dummy ranks, with turns in the gaps between columns.
   const via=ranks.filter(x=>x>a.x&&x<b.x).map(x=>[x,p.reduce((m,q)=>Math.abs(q.x-x)<Math.abs(m.x-x)?q:m).y]);
   const source=[a.x+a.width/2,a.y],target=[b.x-b.width/2-5,b.y];
   const line=[source];
   for(const end of [...via,target]){
     const [x,y]=line.at(-1);
     const rank=ranks.find(r=>r>=end[0]);
     const half=Math.max(...g.nodes().filter(k=>g.node(k).x===rank).map(k=>g.node(k).width/2));
     const mid=rank-half-30;
     if(end[1]!==y)line.push([mid,y],[mid,end[1]]);
     line.push(end)
   }
   return {v,w,path:route(line)}
 });
 return {g,edges,...g.graph()}
}
export default function ResearchMap({nodes,state,selected,pick,labels,live,revision}){
 const [fold,setFold]=useState(false),[list,mode]=useState(false),[zoom,scale]=useState(()=>Number(localStorage.getItem("map62"+revision))||null),[flow,toggle]=useState(true);
 React.useEffect(()=>{localStorage.setItem("map62"+revision,zoom||"")},[zoom,revision]);
 const area=useRef(),screen=useRef(),[size,resize]=useState([780,450]);
 const {g,edges,width,height}=useMemo(()=>layout(nodes,fold),[revision,fold]);
 React.useLayoutEffect(()=>{
    const ob=new ResizeObserver(([e])=>resize([e.contentRect.width,e.contentRect.height]));
    ob.observe(area.current);return ()=>ob.disconnect()
 },[]);
 const fit=Math.min(1,(size[0]-4)/width,(size[1]-5)/height);
 const z=zoom??Math.max(.78,fit);
 const linked=new Set();
 for(const dir of ["predecessors","successors"]){
   const seen=new Set(),trace=k=>{if(!k||seen.has(k))return;seen.add(k);linked.add(k);for(const d of g[dir](k)||[])trace(d)};
   trace(selected)
 }
 const btn=(k)=>{
   const n=nodes[k],a=g.node(k),s=state[k],status=s?.status,ok=["done","reused"].includes(status);
   const text=status==="planned"&&s.blocked?(s.blocked.includes("研究员暂停")?"后续已暂停":"等待依赖或额度"):labels[status]||status||"拟议";
   return <button key={k} title={n.title+" · "+(s?.blocked||text)} aria-label={n.title+" "+text} aria-pressed={selected===k}
     onClick={()=>pick(k)} data-state={status} data-linked={linked.has(k)} style={list?{}:{left:a.x-a.width/2,top:a.y-a.height/2,width:a.width,height:a.height}}>
      <span>{n.title}</span>{(!fold||list)&&<small>{ok?"✓":status==="running"?"▶":status==="failed"?"!":"○"}　{text}　{n.engine==="join"?"汇合":n.engine}</small>}
   </button>
 };
 return <section ref={screen} className="rd-map">
  <div className="rd-tools"><button onClick={()=>mode(!list)}>{list?"分叉图":"列表"}</button>
  {!list&&<><button onClick={()=>setFold(!fold)}>{fold?"展开":"精简"}</button>
  <button aria-label="缩小" onClick={()=>scale(Math.max(.15,z-.15))}>−</button>
  <button onClick={()=>scale(fit)}>适配</button>
  <button aria-label="放大" onClick={()=>scale(Math.min(2,z+.15))}>＋</button>
  <button onClick={()=>toggle(!flow)}>{flow?"关闭流动":"开启流动"}</button></>}
  <button onClick={()=>document.fullscreenElement?document.exitFullscreen():screen.current.requestFullscreen()}>全屏</button></div>
  <div className="rd-canvas" ref={area}>
  {list?<div className="rd-list">{g.nodes().map(btn)}</div>:<div style={{width:width*z,height:height*z,margin:"auto",overflow:"hidden"}}>
   <div className="rd-board" style={{width,height,transform:"scale("+z+")"}}>
    <svg width={width} height={height} aria-hidden="true"><defs><marker id="rd-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path fill="#66839b" d="M0,0L10,5L0,10Z"/></marker></defs>
    {edges.map(({v,w,path})=><path key={v+":"+w} data-dep={v+":"+w} markerEnd="url(#rd-arrow)" d={path} fill="none" strokeWidth="1.6"
       stroke={linked.has(v)&&linked.has(w)?"#6788a1":"#becad2"} className={flow&&live&&state[w]?.status==="running"?"rd-flow":""}/>)}</svg>
    {g.nodes().map(btn)}
   </div></div>}
  </div>
 </section>
}
