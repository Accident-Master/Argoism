import React,{useState} from "react";

// The pilot exposes serial stages and one optional fan-out. No task ids,
// commands or run state from the independent econometrics graph enter here.
export function useLiveMap(){
  const [view,set]=useState(()=>{
    try{return localStorage.getItem("argo.live.view")==="list"?"list":"map"}catch{return "map"}
  });
  function choose(next){
    set(next);
    try{localStorage.setItem("argo.live.view",next)}catch{}
  }
  const switcher=<div className="live-switch" role="group" aria-label="进程视图">
    {["map","list"].map((key,i)=><button type="button" key={key}
      aria-pressed={view===key} onClick={()=>choose(key)}>{i?"列表":"分叉图"}</button>)}
  </div>;
  return {view,switcher};
}

export function LiveMap({view,children}){
  function move(e){
    if(!["ArrowDown","ArrowRight","ArrowUp","ArrowLeft","Home","End"].includes(e.key))return;
    const nodes=Array.from(e.currentTarget.querySelectorAll("button[data-node-key]"));
    const i=nodes.indexOf(e.target);
    if(i<0)return;
    const next={Home:0,End:nodes.length-1,ArrowDown:i+1,ArrowRight:i+1,ArrowUp:i-1,ArrowLeft:i-1};
    e.preventDefault();nodes[next[e.key]]?.focus();
  }
  return <div className={"lv-timeline"+(view==="map"?" live-map":"")} role="group"
    aria-label="研究执行流程" onKeyDown={move}>{children}</div>
}

export function Junction({join=false}){
  return <svg className="live-junction" aria-hidden="true" viewBox="0 0 100 20" preserveAspectRatio="none">
    <path transform={join?"translate(0 20) scale(1 -1)":undefined} d="M50 0C50 13 25 5 25 20M50 0C50 13 75 5 75 20"
      stroke="currentColor" fill="none" vectorEffect="non-scaling-stroke"/>
  </svg>
}
