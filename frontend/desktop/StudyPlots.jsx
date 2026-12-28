import React,{useState} from "react";
import {Grid} from "./StudyDesign.jsx";
import {Icon} from "./icons.jsx";

// Convert only the display position. Avoid Infinity/Infinity for long rational witnesses.
const pct=x=>{
  const [n,d="1"]=String(x).split("/");
  if(/^\d+$/.test(n)&&/^\d+$/.test(d)&&BigInt(d)>0n)return Number(BigInt(n)*10000000000n/BigInt(d))/100000000;
  return Number(n)/Number(d)*100;
};
const percent=x=>pct(x).toLocaleString("zh-CN",{maximumFractionDigits:3})+"%";
const title=k=>k==="weights:0"?"基准":k.startsWith("scenario:")?"情景 "+(Number(k.slice(9))+1):"拟合容差 "+k.slice(8);
const label=(k,c)=>{
  if(!k.startsWith("scenario:"))return title(k);
  const s=c.scenarios?.[Number(k.slice(9))];
  return !s?title(k):title(k)+"　"+s.kind+" · "+(s.field||s.event)+" "+(s.value||"排除 "+s.other);
};
function Constraints({rows,onTrace,conflict}){
  const [q,set]=useState("");
  const hits=rows.filter(r=>[r.event,r.chosen,r.other,...(r.sources||[])].join(" ").toLowerCase().includes(q.toLowerCase()));
  return <div className={conflict?"clash":"checks"}>
    {conflict?<><h3>这些限制不能同时成立</h3><p>按目标顺序读取差值。每一行的加权和都须大于等于负拟合容差。点击事件核对实选与替代。</p></>:
    <input type="search" aria-label="搜索比较" placeholder="搜索事件、方案或来源…" value={q} onChange={e=>set(e.target.value)}/>}
    <div className="constraints">{hits.slice(0,100).map((r,i)=><button key={i} onClick={()=>onTrace([r])} aria-label={(conflict?"冲突 · ":"比较 · ")+r.event}>
      <b>{r.event}</b><span>{r.chosen} ≥ {r.other}</span><span>Δ ({r.delta.join(", ")}){conflict&&<small>{r.delta.map((d,j)=><React.Fragment key={j}>{j?" + ":""}({d})w<sub>{j+1}</sub></React.Fragment>)} ≥ {conflict==="0"?"0":"−"+conflict}</small>}</span><span>原表 {r.rows.join("、")} 行</span><Icon name="next" size={15}/></button>)}</div>
    {!hits.length&&<p>没有匹配的比较</p>}
    {hits.length>100&&<p>前 100 条，共 {hits.length} 条。缩小搜索范围或查看全部来源。</p>}
  </div>
}
export function Weights({task,spec,onTrace}){
  const [item,choose]=useState("weights:0"),[pick,set]=useState([0,0,0]);
  const models=spec.items.filter(k=>k.startsWith("weights:")||k.startsWith("scenario:"));
  const result=task.results[item],cfg=spec.config;
  const tracks=Array.from(new Set(["weights:0",item])).filter(k=>task.results[k]?.bounds?.length);
  const [index,track,end]=pick;
  const selected=tracks[track]||tracks[0],b=task.results[selected]?.bounds[index];
  const pos=end?"high":"low",joint=b?.[end?"right":"left"];
  const key=item.startsWith("scenario:")?cfg.scenarios?.[Number(item.slice(9))]:null;
  return <>
    <div className="actions">{models.map(k=><button key={k} aria-pressed={item===k} disabled={!task.results[k]&&k!==item}
      onClick={()=>{choose(k);set([0,k==="weights:0"?0:1,0])}}>{title(k)}</button>)}</div>
    {!result?<p role="status">{task.error||"尚无可核验结果。请查看任务记录。"}</p>:<>
      <div className="study-title"><h3>{result.status}</h3><small>{key?label(item,cfg)+"　":""}{result.arithmetic}　拟合容差 {result.tolerance}</small></div>
      {key?.kind==="尺度"&&<p className="study-warning">尺度改变会改变权重含义，请核对单位与新尺度。</p>}
      {result.conflict?.length>0&&<Constraints rows={result.conflict} onTrace={onTrace} conflict={String(result.tolerance)}/>}
      {tracks.length>0&&<div className="plot-layout">
        <div className="intervals">
          <div className="range-row"><span>目标与模型</span><div className="ticks">{["0","0.25","0.5","0.75","1"].map(t=><span key={t}>{t}</span>)}</div><span>识别区间</span></div>
          {cfg.goals.map((g,i)=><div key={i} className="range-group">{tracks.map((k,j)=>{
            const r=task.results[k].bounds[i];
            return <div className="range-row" key={k}>
              <div>{!j&&<b>{g.field}</b>}<small>{title(k)}</small></div>
              <div className="track">
                <svg width="100%" height="100%" aria-hidden="true">{[0,25,50,75,100].map(x=><line key={x} x1={x+"%"} x2={x+"%"} y1="0" y2="100%" stroke="var(--edge)"/>)}
                <line x1={pct(r.low)+"%"} x2={pct(r.high)+"%"} y1="50%" y2="50%" stroke="currentColor" strokeWidth="6" strokeLinecap="round" strokeDasharray={j?"6 7":undefined}/></svg>
                {["low","high"].map((side,n)=>{
                  const tip=[g.field,title(k),n?"上界":"下界",r[side],percent(r[side])].join(" ");
                  return <button key={n} title={tip} aria-label={tip} aria-pressed={selected===k&&index===i&&end===n}
                    style={{left:pct(r[side])+"%",translate:n?"0 -50%":"-100% -50%"}} onClick={()=>set([i,j,n])}/>
                })}
              </div>
              <button className="quiet" onClick={()=>set([i,j,0])}>[{r.low}, {r.high}]</button>
            </div>
          })}</div>)}
          <small>同一标尺。选端点查看联合权重，各维界限不能任意拼接。</small>
        </div>
        {b&&<aside className="witness" aria-live="polite">
          <div>{cfg.goals[index].field} · {title(selected)}</div>
          <div className="switch">{["下界","上界"].map((s,n)=><button key={s} aria-pressed={end===n} onClick={()=>set([index,tracks.indexOf(selected),n])}>{s}</button>)}</div>
          <div className="endpoint-readout"><strong key={selected+index+end}>{b[pos]}</strong><span>约 {percent(b[pos])}</span></div>
          <h3>对应联合解</h3>
          {joint.map((v,i)=><div className="pair" key={i}><span>{cfg.goals[i].field}</span><b>{v}</b></div>)}
          <button className="quiet" onClick={()=>onTrace(task.results[selected].constraints)} disabled={!task.results[selected].constraints.length}>追溯约束与来源</button>
        </aside>}
      </div>}
      <p className="muted">识别区间不表示置信水平。权重不代表因果效应或社会福利。</p>
      {!!tracks.length&&<details><summary>精确区间与联合解表</summary><Grid records={tracks.flatMap(k=>task.results[k].bounds.map((r,i)=>({模型:label(k,cfg),目标:cfg.goals[i].field,下界:r.low,下界比例:percent(r.low),上界:r.high,上界比例:percent(r.high),下界联合:r.left,上界联合:r.right})))}/></details>}
      <details><summary>比较与原始约束（{result.constraints.length}）</summary><Constraints rows={result.constraints} onTrace={onTrace}/></details>
      {result.prior_only&&<p>以下预测仅由先验和菜单推出。</p>}
      {Object.entries(result.counter||{}).map(([e,r])=><details key={e}><summary>反事实 · {e}　{r.robust||r.possible.join(" / ")}</summary><Grid records={r.differences}/></details>)}
      <Predictions result={result} spec={spec} onTrace={onTrace}/>
    </>}
  </>
}

export function Predictions({result,spec,onTrace,validation}){
  const rows=Object.entries(result?.predictions||{});
  if(!rows.length)return null;
  return <div className="predictions"><h3>留出预测</h3>
    {validation&&<Grid records={rows.map(([e,r])=>{
      const v=validation.rows.find(x=>x.event===e);
      return {事件:e,预测集:r.possible,实选:v?.label,全菜单:Object.keys(spec.data.menus[e]),结果:v?(v.unique_correct?"唯一正确":v.covered?"覆盖但有歧义":"未覆盖"):"未计分"}
    })}/>}
    {rows.map(([e,r])=>{
      const v=validation?.rows.find(x=>x.event===e);
      const menu=Object.keys(spec.data.menus[e]);
      return <details key={e}><summary>{e}　{r.robust?"稳健支持 "+r.robust:"无法唯一判定 · "+r.possible.join(" / ")}
        {v&&<span>　实选 {v.label}　{v.unique_correct?"唯一正确":v.covered?"覆盖但有歧义":"未覆盖"}</span>}</summary>
        <p>全菜单基线　{menu.join(" / ")}　预测集　{r.possible.join(" / ")}</p>
        <Grid records={r.differences}/>
        <button className="quiet" onClick={()=>onTrace([{rows:spec.data.rows.flatMap((row,i)=>row.事件===e?[i+2]:[])}])}>查看 {e} 原始决策</button>
      </details>
    })}
  </div>
}
