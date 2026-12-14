import {useEffect,useRef,useState} from "react";

export function useRows(api,id,grant){
  const [table,setTable]=useState(),[error,setError]=useState("");
  const [rows,setRows]=useState({});
  const pending=useRef(new Map()),ticket=useRef(0);
  async function load(i){
    const offset=Math.floor(i/128)*128;
    if(pending.current.has(offset))return pending.current.get(offset);
    const rev=ticket.current;
    const query=new URLSearchParams({offset});
    if(grant)query.set("grant_id",grant);
    const task=api("/snapshots/"+id+"/table?"+query).then(part=>{
      if(rev!==ticket.current||part.snapshot_id!==id)return;
      if(offset===0)setTable(part);
      setRows(prev=>({...prev,...Object.fromEntries(part.rows.map((r,j)=>[offset+j,r]))}));
      setError("");
      return part;
    }).catch(e=>{
      if(rev===ticket.current){setError(e.message);pending.current.delete(offset);setRows({});setTable(null)}
    });
    pending.current.set(offset,task);
    return task;
  }
  useEffect(()=>{
    setError("");setRows({});setTable(null);load(0);
    return ()=>{ticket.current++;pending.current.clear()};
  },[id,grant]);
  return {error,table,rows,load,need:(a,b)=>{if(a<table.total)load(a);if(b<table.total)load(b)}};
}

export function validCandidate(c,base){
  return c?.state==="validated"&&c.base_snapshot_id===base&&c.head_snapshot_id===base&&Boolean(c.bound_hash);
}

export async function confirmPublication(api,c){
  const url="/changes/"+c.candidate_id;
  const current=await api(url);
  if(current.published&&current.bound_hash===c.bound_hash)return {...current.published,candidate_id:c.candidate_id};
  if(!validCandidate(current,c.base_snapshot_id))throw Error("NEEDS_REBASE · 基线已更新，请重新预演");
  if(current.bound_hash!==c.bound_hash||current.impact_hash!==c.impact_hash)
    throw Error("IMPACT_CHANGED · 内容或影响已变化，请重新预演");
  const body={expected_base:c.base_snapshot_id,expected_hash:c.bound_hash,expected_impact:c.impact_hash,reason:"Owner 界面确认"};
  const key="ui-"+c.candidate_id+"-"+c.bound_hash.slice(0,32)+"-"+c.impact_hash.slice(0,32);
  try{
    const result=await api(url+"/confirm",body,"POST",key);
    if(result.candidate_id!==c.candidate_id||result.state!=="published")throw Error("回执不匹配");
    return result;
  }catch(e){
    const found=await api(url).catch(()=>null);
    if(found?.published&&found.bound_hash===c.bound_hash&&found.base_snapshot_id===c.base_snapshot_id)
      return {...found.published,candidate_id:c.candidate_id};
    if(found?.state==="needs_rebase")throw Error("NEEDS_REBASE · 基线已更新，请重新预演");
    if(!found)throw Error("确认状态待核实，请检查连接后重试同一确认");
    throw e;
  }
}
