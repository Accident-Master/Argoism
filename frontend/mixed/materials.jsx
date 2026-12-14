import React,{useState,useRef} from "react";
import {Act,Input,Select,labels,latest,last,play,short} from "./common.jsx";

async function wav(file){
  if(file.size>16777216)throw Error("WAV 最大为 16 MiB");
  const bytes=new Uint8Array(await file.arrayBuffer());
  let value="";
  for(let i=0;i<bytes.length;i+=8192)value+=String.fromCharCode(...bytes.subarray(i,i+8192));
  return btoa(value);
}

function Excerpts({ctx,document:doc,content:text}){
  const [search,setSearch]=useState(""),[span,setSpan]=useState(null);
  const [start,setStart]=useState(0),[end,setEnd]=useState(1900),[prior,setPrior]=useState(""),[why,setWhy]=useState("");
  const player=useRef(null),area=useRef(null);
  const units=ctx.rows("anchor").filter(r=>r.body.case===doc.body.case);
  const segments=[];
  for(const m of text.matchAll(/[^\r\n]+/gu)){
    if(!m[0].includes(search))continue;
    const at=Array.from(text.slice(0,m.index)).length;
    segments.push({start:at,end:at+Array.from(m[0]).length,quote:m[0]});
  }
  const timing={start_ms:+start,end_ms:+end};
  async function anchor(item,times){
    return ctx.write("anchor",{document:doc.id,...item,...times,previous:prior||null,reason:why.trim()||null});
  }
  return <section className="mix-card">
    <h3>{labels[doc.body.stage]} V{doc.version} · 选取原话</h3>
    <Input name="分段搜索" value={search} set={setSearch}/>
    <div className="mix-list">{segments.slice(0,100).map(item=>
      <button key={item.start} onClick={()=>setSpan(item)}>第 {item.start+1} 字 · {item.quote}</button>)}</div>
    <p>匹配 {segments.length} 段，展示前 100 段。重复原文按位置分别选择。</p>
    <textarea aria-label="稿件全文" ref={area} readOnly value={text} onSelect={()=>{
      const node=area.current;
      const first=node.selectionStart,last=node.selectionEnd;
      if(last<=first)return;
      const offset=n=>Array.from(node.value.slice(0,n)).length;
      // Textarea normalizes CRLF. Convert its positions back to the sealed text.
      const original=n=>{
        let i=0,j=0;
        const chars=Array.from(text);
        while(j<n && i<chars.length){
          if(chars[i]==="\r" && chars[i+1]==="\n")i++;
          i++;j++;
        }
        return i;
      };
      const start=original(offset(first)),end=original(offset(last));
      setSpan({start,end,quote:Array.from(text).slice(start,end).join("")});
    }}/>
    {span && <blockquote>{span.quote} · [{span.start}, {span.end})</blockquote>}
    <div className="mix-grid">
      <Input name="录音起点（毫秒）" type="number" value={start} set={setStart}/>
      <Input name="录音终点（毫秒）" type="number" value={end} set={setEnd}/>
    </div>
    <audio controls ref={player}/>
    <Act ctx={ctx} action={()=>play(ctx.api,doc.body.audio,+start,+end,player)}>定位试听</Act>
    <Select name="引文关系" value={prior} set={setPrior} options={[["","建立新锚点"],...latest(units).map(r=>[r.id,"人工重定位 · "+r.body.quote.slice(0,40)])]}/>
    {prior && <Input name="重定位理由" value={why} set={setWhy}/>}
    <div className="actions">
      <Act ctx={ctx} primary disabled={!span} success="引文已锁定" action={async()=>{
        await anchor(span,timing);setPrior("");await ctx.reload();
      }}>保存引文</Act>
      <Act ctx={ctx} disabled={!!prior||!!search||!segments.length||segments.length>100} success="已按每行两秒建立示例锚点"
        action={async()=>{
          if(segments.length*2000>ctx.get(doc.body.audio).body.duration_ms)throw Error("录音不足，请手工定位");
          for(const [i,s] of segments.entries()){
            if(!units.some(u=>u.body.document===doc.id&&u.body.start===s.start&&u.body.end===s.end))
              await anchor(s,{start_ms:2000*i,end_ms:2000*i+1900});
          }
          await ctx.reload();
        }}>示例按行定位（每行 2 秒）</Act>
    </div>
    <p>仅对等时示例使用按行定位。正式段落请逐项试听并标注。</p>
    {units.map(({id,version,body:u})=><p key={id}>{short(id)} · V{version} · {short(u.document)} · {u.start_ms}–{u.end_ms} ms　{u.quote}</p>)}
  </section>;
}

function Versions({ctx,item}){
  const docs=ctx.rows("material").filter(r=>r.body.case===item.id);
  const [stage,setStage]=useState("wav"),[source,setSource]=useState(""),[opened,setOpened]=useState(null);
  const [note,setNote]=useState("导入原件");
  const file=useRef(null),player=useRef(null);
  const stages=Object.keys(labels).slice(0,4);
  const previous=last(docs.filter(r=>r.body.stage===stage));
  const sources=docs.filter(r=>r.body.stage===stages[stages.indexOf(stage)-1]);
  const parent=source||last(sources)?.id;
  async function upload(){
    const f=file.current.files[0];
    if(!f)throw Error("请选择本地文件");
    const content=stage==="wav"?await wav(f):new TextDecoder("utf-8",{fatal:true}).decode(await f.arrayBuffer());
    const record=await ctx.write("material",{case:item.id,content,stage,note,previous:previous?.id||null,source:parent||null});
    file.current.value="";setSource("");
    if(stage!=="wav")setOpened(await ctx.api("/mixed/materials/"+record.id));
    setStage(stages[Math.min(stages.indexOf(stage)+1,3)]);
    await ctx.reload();
  }
  return <>
    <h3>{item.body.title} · {item.body.year} · {item.body.policy}</h3>
    <div className="mix-grid">
      <Select name="资料阶段" value={stage} set={x=>{setSource("");setStage(x);}} options={stages.map(k=>[k,labels[k]])}/>
      {stage!=="wav" && <Select name="来源版本" value={parent} set={setSource} options={sources.map(r=>[r.id,labels[r.body.stage]+" V"+r.version+" · "+short(r.id)])}/>}
      <label className="field">资料文件<input type="file" ref={file} accept={stage==="wav"?".wav":".txt"}/></label>
      <Input name="版本说明" value={note} set={setNote}/>
    </div>
    <Act ctx={ctx} primary success="资料版本已封存" action={upload} disabled={stage!=="wav"&&!parent}>封存资料版本</Act>
    <div className="actions">{docs.map(r=><Act key={r.id} ctx={ctx} action={async()=>{
      if(r.body.stage==="wav")await play(ctx.api,r.id,0,r.body.duration_ms,player);
      else setOpened(await ctx.api("/mixed/materials/"+r.id));
    }}>{labels[r.body.stage]} V{r.version} · {short(r.id)}</Act>)}</div>
    <audio ref={player} controls/>
    {opened && <Excerpts key={opened.document.id} ctx={ctx} {...opened}/>}
  </>;
}

export function Materials({ctx}){
  const [title,setTitle]=useState(""),[person,setPerson]=useState(""),[year,setYear]=useState("2022");
  const [rights,setRights]=useState("虚构练习，无真实受访者"),[policy,setPolicy]=useState("J1");
  const [source,setSource]=useState("synthetic"),[id,setId]=useState("");
  const cases=ctx.rows("case"),item=ctx.get(id)||last(cases);
  return <>
    <h2>案例与稿件</h2>
    <div className="mix-grid">
      <Input name="案例标题" value={title} set={setTitle}/>
      <Input name="受访者编号" value={person} set={setPerson}/>
      <Input name="访谈年" type="number" value={year} set={setYear}/>
      <Select name="资料范围" value={source} set={x=>{setSource(x);setRights("");}} options={[["synthetic","虚构练习"],["public","合法公开 A0"]]}/>
      <Input name="来源与使用依据" value={rights} set={setRights}/>
      <Select name="联合使用政策" value={policy} set={setPolicy} options={[["J1","J1 · 须另行授权"],["J3","J3 · 禁止关联"],["private","不参与发现"]]}/>
    </div>
    <Act ctx={ctx} primary success="案例已登记" action={async()=>{
      const r=await ctx.write("case",{title,year:+year,respondent:person,policy,rights,access_tier:"A0",synthetic:source==="synthetic"});
      setId(r.id);setTitle("");setPerson("");await ctx.reload();
    }}>登记案例</Act>
    {item && <><Select name="当前案例" value={item.id} set={setId} options={cases.map(r=>[r.id,r.body.title+" · "+short(r.id)])}/>
      <Versions key={item.id} ctx={ctx} item={item}/></>}
  </>;
}
