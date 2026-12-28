import React from "react";

const definitions={domain:"集合与可行域",variables:"变量定义",parameter:"参数定义",function:"函数定义"};
const hypothesis={question:"研究问题",mechanism:"理论机制",prediction:"可反驳预测",target:"识别对象",population:"适用主体",sample:"样本口径",restriction:"识别限制"};
const labels={holdout:"当前留出事件",basis:"身份匹配依据",event:"事件",option:"方案",row:"原表行",reason:"原因",a:"方案 A",b:"方案 B",low:"差值下界",high:"差值上界",left:"下界见证",right:"上界见证",field:"字段",symbol:"变量",variable:"变量标识",definition:"字典定义",unit:"单位",sign:"方向",scale:"除以尺度",measurement:"测量依据",time:"时点",dictionary:"字典摘要",label:"实际选择",covered:"集合覆盖",unique_correct:"唯一正确",size:"预测集大小",ambiguous:"非唯一",baseline_size:"基线大小",baseline_covered:"基线覆盖",name:"项",coefficient:"系数",std_error:"标准误",p_value:"原始 p 值",revision:"修订"};
const desc=x=>Array.isArray(x)?x.join(" · "):typeof x==="boolean"?(x?"是":"否"):String(x??"未知");
export function Grid({records,goals=[]}){
  const table=React.useRef(null);
  const [limit,more]=React.useState(60);
  if(!records?.length)return <p>本项没有记录</p>;
  const first=["事件","方案","行号","主体","选择","可行","来源","位置","链接"];
  const fields=Array.from(new Set(records.flatMap(Object.keys)));
  const keys=[...first.filter(k=>fields.includes(k)),...fields.filter(k=>!first.includes(k))];
  return <div className="study-table" ref={table}>
    <button onClick={()=>document.fullscreenElement?document.exitFullscreen():table.current.requestFullscreen()}>展开或退出表格全屏</button>
    <div className="study-scroll" tabIndex={0}><table><thead><tr>{keys.map(k=><th key={k}>{labels[k]||k}{goals.find(g=>g.field===k)?.unit&&"（"+goals.find(g=>g.field===k).unit+"）"}</th>)}</tr></thead>
    <tbody>{records.slice(0,limit).map((r,i)=><tr key={i}>{keys.map(k=><td key={k}>{desc(r[k])}</td>)}</tr>)}</tbody></table></div>
    {limit<records.length&&<button onClick={()=>more(limit+60)}>显示更多（已显示 {limit}/{records.length}）</button>}</div>
}
export function Design({cfg,change}){
  return <details><summary>数学定义与研究假说</summary>{Object.entries({definitions,hypothesis}).map(([key,items])=>
    <div className="study-form" key={key}>{Object.entries(items).map(([k,t])=><label key={k}>{t}
      <textarea value={cfg[key][k]} onChange={e=>change({[key]:{...cfg[key],[k]:e.target.value}})}/></label>)}</div>)}</details>
}
export function Experiments({cfg,change}){
  const model=cfg.analysis;

  const update=x=>change({analysis:{...model,...x}});
  const scenario=(i,x)=>change({scenarios:cfg.scenarios.map((s,n)=>n===i?{...s,...x}:s)});
  const choices=cfg.goals.map(g=><option key={g.field}>{g.field}</option>);
  return <>
    {cfg.lean&&<><h3>必要证明范围</h3><div className="actions">
      {["AF01 整数预算例","AF02 路径有界","AF03 线性等价","AF04 集合收缩","AF05 稳健排序"].map(text=>{
        const id=text.slice(0,4);
        return <label key={id}><input type="checkbox" checked={cfg.scope.includes(id)} onChange={e=>change({scope:e.target.checked?[...cfg.scope,id]:cfg.scope.filter(x=>x!==id)})}/>{text}</label>})}
      {!cfg.theory_only&&<label><input type="checkbox" checked={cfg.certificate} onChange={e=>change({certificate:e.target.checked})}/> 核验端点</label>}</div>
      <small>AF04、AF05 与端点证书需要 AF03。命题文字登记不等于已形式化。</small></>}
    {!cfg.theory_only&&<><h3>分析与敏感性</h3>
      {(cfg.stata||model.python)&&<div className="study-form">
        <label>因变量<select value={model.y||cfg.goals[0].field} onChange={e=>update({y:e.target.value})}>{choices}</select></label>
        <label>解释变量<select value={model.x||cfg.goals[1].field} onChange={e=>update({x:e.target.value})}>{choices}</select></label>
        <label>分析样本<select value={model.sample||"全部比较行"} onChange={e=>update({sample:e.target.value})}><option>全部比较行</option><option>仅实选</option></select></label>
      </div>}
      <div className="actions">
        <select aria-label="添加情景" value="" onChange={e=>{const kind=e.target.value;if(kind)change({scenarios:[...cfg.scenarios,kind==="可行性"?{kind,event:"",other:""}:{kind,field:cfg.goals[0].field,value:"2"}]})}}>
          <option disabled value="">添加情景</option>{["尺度","成本","可行性"].map(kind=><option key={kind} value={kind}>添加{kind}情景</option>)}
        </select></div>
      {cfg.scenarios.map((s,i)=><div key={i} className="study-goal"><strong>{s.kind}</strong>
        {s.kind==="可行性"?<><label>事件<input value={s.event} onChange={e=>scenario(i,{event:e.target.value})}/></label><label>排除替代方案<input value={s.other} onChange={e=>scenario(i,{other:e.target.value})}/></label></>:<>
        <label>对应目标<select value={s.field} onChange={e=>scenario(i,{field:e.target.value})}>{choices}</select></label><label>{s.kind==="成本"?"负向成本倍率":"新尺度"}<input value={s.value} onChange={e=>scenario(i,{value:e.target.value})}/></label></>}
        <button onClick={()=>change({scenarios:cfg.scenarios.filter((_,n)=>i!==n)})}>删除情景</button></div>)}</>}
  </>
}

export function Protocol({spec}){
  const p=spec.policy,a=spec.analysis,c=spec.config;
  if(!p)return <p className="study-warning">旧版执行口径与接触史需复核，不能据此认定独立验证。</p>;
  return <>
    <p>执行规则 V{p.version}　{p.stop}。单项 {c.seconds} 秒。{c.notes&&"研究备注（不执行）　"+c.notes}</p>
    {!c.theory_only&&<>
      <p>{p.denominator}。{p.tie}，同时报告集合覆盖与唯一正确，基线为{p.baseline}。{p.prediction}。</p>
      {(c.stata||a.python)&&<p>OLS · {a.y} 对 {a.x} · {a.sample} {a.keys.length} 行。{c.stata&&"按事件聚类，"+p.family+"，"+p.multiple}</p>}
      {c.scenarios.map((s,i)=><p key={i}>情景 {i+1}　{s.kind} · {s.field||s.event}　{s.value||"排除 "+s.other}</p>)}
      {(spec.exposure.known||c.seen||c.synthetic)&&<p className="study-warning">已知标签、已查看或虚构资料，不能作为独立实证。</p>}
      {!!spec.exposure.blocked?.length&&<p className="study-warning">留出事件与既有拟合或揭示记录重叠，或历史依据不完整。整批不能计分，请核对下表并另建修订。</p>}
      {spec.exposure.known&&<Grid records={spec.exposure.history}/>}
      {!!spec.data.warnings?.length&&<Grid records={spec.data.warnings}/>}
    </>}
    <details><summary>理论引用与命题依赖</summary><p>理论版本　{spec.registry.theory_digest}</p>
      {Object.entries({...definitions,...hypothesis}).map(([k,t])=><p key={k}>{t}　{c.definitions[k]||c.hypothesis[k]}</p>)}
      {Object.entries(spec.registry.dependencies).map(([k,v])=><p key={k}>{v.selected?"必要":"未选"} · {k}　{spec.theorems[k]}　依赖 {[...v.uses,...v.definitions.map(d=>definitions[d])].join("、")}</p>)}
    </details>
  </>
}
