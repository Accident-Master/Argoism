import {useLayoutEffect,useRef,useState} from "react";

// One active read surface per panel. Never restore an old list when leaving a run.
export function usePilotAccess({api,projectId,batchKind,admissionId,tick,setGrantId,setErr,reset}) {
  const [runId,select]=useState("");
  const [state,list]=useState(null),[detail,show]=useState(null);
  const epoch=useRef(0),serial=useRef(0),scope=useRef("");
  const refresh=useRef(()=>{});
  const readable=detail?.disclosure_status?.results_readable===true;
  function discard() {
    epoch.current++;serial.current++;scope.current="";
    show(null);list(null);reset();
  }
  function setRunId(id){
    discard();select(id);
  }
  function invalidate(backoff=false){
    refresh.current(backoff);
  }
  function guard(){
    const id=epoch.current;
    return ()=>id===epoch.current&&!document.hidden;
  }
  // A response captured before expiry can arrive after the deadline. Older
  // studies may legitimately allow historical access after compute expires.
  function closed(row,started){
    const until=Date.parse(row.expires_at);
    return row.results_readable===false || (until>started && until<=Date.now());
  }
  async function loadList(adm=admissionId){
    if(!projectId||runId||document.hidden)return;
    const seq=++serial.current,started=Date.now();
    const qs=batchKind==="real_public_a0"&&adm?"?admission_id="+encodeURIComponent(adm):"";
    try {
      const r=await api("/r5/projects/"+projectId+"/pilots"+qs);
      if(seq!==serial.current||document.hidden)return;
      const runs=(r.runs||[]).map(row=>closed(row,started)
        ?{...row,results_readable:false,N:null,G:null,three_way_match:null,headline_reason:null}:row);
      list({...r,runs});
      const available=(r.authorized_sources||[]).filter(s=>batchKind==="synthetic_practice"?s.synthetic:!s.synthetic);
      setGrantId(id=>available.some(s=>s.grant_id===id)?id:available.length===1?available[0].grant_id:"");
      return r;
    }catch(e){
      if(seq===serial.current){discard();setErr(e.message)}
    }
  }
  useLayoutEffect(()=>{
    let active=true,timer;
    async function poll(){
      if(!active||document.hidden)return;
      let delay=2300;
      if(runId){
        const seq=++serial.current,started=Date.now();
        try{
          const d=await api("/r5/pilots/"+runId);
          if(!active||seq!==serial.current||document.hidden)return;
          if(d.run?.id!==runId||(d.run.project_id&&d.run.project_id!==projectId))throw Error("试验身份已变化");
          const ok=d.disclosure_status?.results_readable===true&&!closed(d.run,started)
            &&!(d.plan?.disclosure?.version===2&&Date.parse(d.run.expires_at)<=Date.now());
          const key=JSON.stringify([projectId,runId,d.run.plan_id,d.plan?.frozen_spec_digest,d.plan?.disclosure,
            d.run.expires_at,d.disclosure_status?.disclosure_state,ok]);
          if(!ok||scope.current!==key){epoch.current++;reset();scope.current=key}
          if(!ok){
            // Drop payloads even if a legacy endpoint still includes a cached summary.
            show({...d,disclosure_status:{...d.disclosure_status,results_readable:false},run:{...d.run,three_way:null,memo_md:null},events:[],attempts:[]});
          }else show(d);
          if(["active","awaiting_delegate"].includes(d.run.phase))delay=750;
        }catch(e){
          if(!active||seq!==serial.current)return;
          discard();setErr(e.message);
        }
      }else await loadList();
      if(active&&!document.hidden)timer=setTimeout(poll,delay);
    }
    function reopen(backoff){
      clearTimeout(timer);
      discard();
      if(!document.hidden){
        if(backoff===true)timer=setTimeout(poll,2300);
        else poll();
      }
    }
    refresh.current=reopen;
    function hide(){clearTimeout(timer);discard()}
    document.addEventListener("visibilitychange",reopen);
    window.addEventListener("pagehide",hide);
    window.addEventListener("pageshow",reopen);
    window.addEventListener("focus",reopen);
    poll();
    return ()=>{
      active=false;serial.current++;clearTimeout(timer);
      document.removeEventListener("visibilitychange",reopen);
      window.removeEventListener("pagehide",hide);
      window.removeEventListener("pageshow",reopen);
      window.removeEventListener("focus",reopen);
    };
  },[projectId,batchKind,admissionId,runId,tick]);
  useLayoutEffect(()=>()=>{epoch.current++;serial.current++;refresh.current=()=>{}},[]);
  useLayoutEffect(()=>{
    const rows=detail?[detail.run]:state?.runs||[];
    const current=Date.now();
    const deadlines=rows.filter(r=>r.results_readable!==false&&(!detail||readable))
      .map(r=>Date.parse(r.expires_at)).filter(t=>t>current);
    if(!deadlines.length)return;
    const timer=setTimeout(invalidate,Math.min(2147483647,Math.min(...deadlines)-Date.now()+5));
    return ()=>clearTimeout(timer);
  },[state,detail]);
  return {state,detail,readable,scopeKey:scope.current,runId,setRunId,loadList,guard,invalidate};
}
