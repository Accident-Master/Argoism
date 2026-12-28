import React, {useEffect, useRef, useState} from "react";
import {createRoot} from "react-dom/client";

import {Harness} from "./harness/Desk.jsx";
import {Studies} from "./desktop/Studies.jsx";
import {CDA} from "./cda.jsx";
import {StataAnalysis, StataLocks, StataResult} from "./stata.jsx";
import {Formats, FormatObjects} from "./formats.jsx";
import {Research, ImpactSummary} from "./research.jsx";
import {Team} from "./team/index.jsx";
import {Mixed} from "./mixed/index.jsx";
import {CodingDesk} from "./mixed/coding.jsx";

import {Shell} from "./desktop/Shell.jsx";
import {Asset} from "./desktop/Asset.jsx";
import {MemberDesk,Catalog} from "./desktop/Work.jsx";
import {service} from "./team/service.js";
import "./desktop/controls.css";
import {confirmPublication,validCandidate} from "./desktop/data.js";

import {Account,Devices} from "./desktop/Account.jsx";
function Workspace({account}){
  const [entry,setEntry]=useState({version:0});
  return <App key={entry.version} entry={account?{...entry,ownerKey:account.key,account}:entry} reset={next=>setEntry({...next,version:entry.version+1})}/>;
}

function format(value) {
  if (value == null) return "—";
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

function Field({label, children}) {
  return <label className="field">{label}{children}</label>;
}

function App({entry,reset}) {
  const [isTeam,setTeam]=useState(false);
  useEffect(()=>{fetch("/api/v1/health").then(r=>r.json()).then(h=>setTeam(h.mode==="team")).catch(()=>{});},[]);
  const [team,setBoard]=useState(null),[task,setTask]=useState(),[grant,setGrant]=useState();
  const [saved,setSaved]=useState(null),[receipt,setReceipt]=useState(null);
  const restricted=team&&team.role!=="owner";
  const request=useRef(0), sequence=useRef(0),dirty=useRef(false);
  const teamLogin=entry.teamKey!==undefined;
  const [research,selectResearch]=useState("");
  const [v3State,setV3State]=useState({form:{},dirty:false,runId:"",pendingSkill:null,openSection:null,v2RunId:""});
  const setV3Form=(updater,isDirty)=>{
    setV3State(prev=>{
      const nextForm=typeof updater==="function"?updater(prev.form):{...prev.form,...updater};
      return {...prev,form:nextForm,dirty:isDirty!==undefined?isDirty:true};
    });
  };
  const v3Bridge={
    state:v3State,
    setForm:setV3Form,
    setDirty:flag=>setV3State(prev=>({...prev,dirty:Boolean(flag)})),
    selectRun:runId=>setV3State(prev=>({...prev,runId:runId||"",v2RunId:""})),
    clearPendingSkill:()=>setV3State(prev=>({...prev,pendingSkill:null})),
    setOpenSection:val=>setV3State(prev=>({...prev,openSection:val})),
    useSkillInResearch:({skillId,skillName,skillVersion,project,isPilot})=>{
      setV3State(prev=>{
        if(prev.dirty){
          return {...prev,openSection:true,runId:"",pendingSkill:{skillId,skillName,skillVersion,project,isPilot}};
        }
        const nextMethod=isPilot?prev.form.method:null;
        return {
          ...prev,openSection:true,runId:"",pendingSkill:null,
          form:{
            ...prev.form,
            method:nextMethod,
            skill:skillId,
            explore:!isPilot,
            binding:isPilot?"pilot":(nextMethod?(prev.form.binding||"inspiration_only"):"none"),
            project:prev.form.project||"SPEC-01",
          },
        };
      });
      go(13);
    },
    openRunInResearch:(runId,targetMode="v3")=>{
      if(targetMode==="v2"){
        setV3State(prev=>({...prev,openSection:false,v2RunId:runId,runId:""}));
      }else{
        setV3State(prev=>({...prev,openSection:true,runId:runId,v2RunId:""}));
      }
      go(13);
    },
  };
  const [ownerId, setOwnerId] = useState("");
  const [liveParams,setLiveParams]=useState(()=>{
    const q=new URLSearchParams(location.search);
    return {
      live:q.get("live")==="1",
      study:q.get("study")||"",
      intent:q.get("intent")||"",
      alias:q.get("alias")||"",
      req:q.get("req")||"",
      windowId:q.get("window")||"",
      instanceId:q.get("instance")||"",
    };
  });
  const [liveFocusTick,setLiveFocusTick]=useState(0);
  const [page,setPage]=useState(teamLogin?9:0);
  useEffect(()=>{
    const host=window.chrome?.webview;
    const route=e=>{
      if(typeof e.data!=="string"||!e.data.startsWith(location.origin+"/ui/"))return;
      const url=new URL(e.data),q=url.searchParams;
      if(q.get("instance")!==liveParams.instanceId||q.get("window")!==liveParams.windowId)return;
      setLiveParams({...liveParams,study:q.get("study")||"",intent:q.get("intent")||"",req:q.get("req")||"",alias:q.get("alias")||""});
      window.history.replaceState(null,"",url.href);
      if(ownerId){setPage(13);setSettings(false);setLiveFocusTick(x=>x+1)}
    };
    host?.addEventListener("message",route);
    return ()=>host?.removeEventListener("message",route);
  },[liveParams,ownerId]);
  const [settings,setSettings]=useState(!teamLogin);
  const [token,setToken]=useState(entry.ownerKey||"");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState(false);
  const [busy, setBusy] = useState(false);
  const [name, setName] = useState("");
  const [uploads, setUploads] = useState(null);
  const [importMetadata, setImportMetadata] = useState(null);
  const [synthetic, setSynthetic] = useState(null);
  const [source, setSource] = useState("");
  const [keys, setKeys] = useState("city_id,year");
  const [query, setQuery] = useState("");
  const [matches, setMatches] = useState([]);
  const [snapshot, setSnapshot] = useState("");
  const [dictionary, setDictionary] = useState(null);
  const [history, setHistory] = useState(null);
  const [candidate, setCandidate] = useState(null);
  const [preview, setPreview] = useState(null);
  const [candidates, setCandidates] = useState(null);
  const [changeKind, setChangeKind] = useState("patch");
  const [keyDraft, setKeyDraft] = useState("");
  const [editColumn, setEditColumn] = useState("");
  const [editValue, setEditValue] = useState("");
  const [payload, setPayload] = useState("");
  const [purpose, setPurpose] = useState("");
  const [policy, setPolicy] = useState("auto_run_trusted_a0");
  const [session, setSession] = useState(null);
  const [sessions, setSessions] = useState(null);
  const [delegation, setDelegation] = useState(null);
  const [delegations, setDelegations] = useState([]);


  useEffect(()=>{
    if(!ownerId||team||!liveParams.live||liveParams.study)return;
    let alive=true,timer;
    async function watchFocus(){
      try{
        const ov=await api("/live/overview");
        if(!alive)return;
        window.dispatchEvent(new CustomEvent("argo-live-overview",{detail:ov}));
        // Overview is observational. Only an explicit native navigation changes the page.
      }catch{}
      if(alive)timer=setTimeout(watchFocus,2200);
    }
    watchFocus();
    return ()=>{alive=false;clearTimeout(timer);};
  },[ownerId,team,liveParams,page]);
  const [city, setCity] = useState("");
  const [keyRangeExpr, setKeyRangeExpr] = useState("");
  const [columns, setColumns] = useState("city_id,year,gdp");
  const [authGrants, setAuthGrants] = useState([]);
  const [input, setInput] = useState(null);
  const [downloadInput, setDownloadInput] = useState(null);
  const [allowCompute, setAllowCompute] = useState(true);
  const [allowDownload, setAllowDownload] = useState(false);
  const [checkpoint, setCheckpoint] = useState(null);
  const [script, setScript] = useState("analysis.py");
  const [runId, setRunId] = useState("");
  const [run, setRun] = useState(null);
  const [runLog, setRunLog] = useState(null);
  const [runs, setRuns] = useState(null);
  const [backup, setBackup] = useState(null);
  const [stataEnvironment, setStataEnvironment] = useState(null);
  const [stataExecutable, setStataExecutable] = useState("");
  const [stataDictionary, setStataDictionary] = useState(null);
  const [stataQuery, setStataQuery] = useState("");
  const [formatOriginal, setFormatOriginal] = useState(null);
  const [formatVerification, setFormatVerification] = useState(null);
  const [replacement, setReplacement] = useState(null);

  async function api(path, body, method = body === undefined ? "GET" : "POST", idempotencyKey,extra={}) {
    const headers = {...extra};
    if (token) headers.Authorization = "Bearer " + token.trim();
    if (method === "POST") headers["Idempotency-Key"] = idempotencyKey || body?.idempotency_key || crypto.randomUUID();
    if (body !== undefined && !(body instanceof FormData)) {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(body);
    }
    const result = await fetch("/api/v1" + path, {method, headers, body});
    if(result.status===401&&entry.account)entry.account.exit();
    const value = await result.json();
    if (!result.ok) {
      const sheet = value.error_code === "RESEARCH_INVALID" ?
        (/^\d+$/.test(value.location?.sheet) ? "配方步骤" : "来源") : "工作表";
      const where = Object.entries(value.location || {}).map(([key,item]) => ({row:"行",field:"字段",sheet}[key] || key) + " " + item);
      throw Error([value.error_code || "HTTP " + result.status, value.message || value.detail || "请求失败", ...where].join(" · "));
    }
    return value;
  }

  async function act(action, success) {
    if (busy) return;
    setBusy(true);
    setError(false);
    setNotice("处理中…");
    try { await action(); setNotice(success || "完成"); }
    catch (cause) {setError(true); setNotice(cause.message);}
    finally {setBusy(false);}
  }

  useEffect(()=>{
    if(!token||team)return;
    let active=true;
    api("/identity").then(me=>{
      if(!active)return;
      if(me.kind==="owner"){
        setOwnerId(me.principal_id);
        if(liveParams.live){setPage(13);setSettings(false);}
      }
      else {setError(true);setNotice("请用负责人凭证连接，或在团队协作中进入任务。");setToken("")}
    }).catch(()=>{if(active)setOwnerId("")});
    return ()=>{active=false};
  },[token,team]);

  function leave(){
    return !dirty.current||confirm("离开将丢弃本地未保存的草稿，继续吗？");
  }
  function go(index,versions=false){
    if(!leave())return;
    sequence.current++;request.current++;
    if(index===6)setFormatOriginal(null);
    if(index!==page){setNotice("");setError(false)}
    if(index===10&&!dictionary)index=0;
    if(index!==page&&page===10)setSaved(null);
    if(index!==page&&index===10)setReceipt(null);
    setPage(index);if(index!==0||ownerId)setSettings(false);
    if(versions)requestAnimationFrame(()=>document.querySelector("#history")?.scrollIntoView());
  }
  function invalidate(){
    sequence.current++;setPreview(null);setCandidate(null);
  }
  async function openSnapshot(id){
    const rev=++request.current;
    invalidate();
    const data=await api("/snapshots/"+id);
    const versions=await api("/datasets/"+data.dataset_id+"/versions");
    if(rev!==request.current)throw Error("已切换资产，请核对当前版本");
    setHistory(versions);setSnapshot(id);setDictionary(data);
    setSaved(null);setReceipt(null);setStataDictionary(null);setFormatVerification(null);
    setKeyDraft("");setEditColumn("");setEditValue("");setReplacement(null);setPayload("");
    if(id!==snapshot){clearRunInputs();setSession(null);setDelegation(null);setDelegations([])}
    return data;
  }
  async function showAsset(id,c=null,received=null){
    if(!received&&!c?.rebased&&!leave())return;
    if(restricted)return;
    await openSnapshot(id);
    setSaved(c);setReceipt(received);setPage(10);setSettings(false);setNotice("");setError(false);
  }
  async function view(g){
    const data=await service(task.token)("/snapshots/"+g.snapshot_id);
    setDictionary(data);setGrant(g.id);setHistory(null);setSettings(false);setPage(10);
  }
  function changeOwner(v){
    if(token&&ownerId){if(page===12&&!leave())return;reset({ownerKey:v});return}
    setToken(v);setOwnerId("");invalidate();setDelegation(null);
  }
  function changeTeam(v){
    if(token||team){if(page===12&&!leave())return;reset({teamKey:v});return}
    setTask(null);setBoard(null);
  }
  function connected(board,active,credential){
    setBoard(board);setTask(active);setGrant(null);
    if(board.role==="owner"){setOwnerId(board.actor);setToken(credential)}
  }

  async function importFile() {
    const form = new FormData();
    form.append("file", uploads);
    const uploaded = await api("/uploads/stage?access_tier=A0&synthetic=" + synthetic, form);
    const dta = uploads.name.toLowerCase().endsWith(".dta");
    const result = await api("/datasets/import", {
      file_token: uploaded.file_token, name, data_layer: dta ? "D0" : "D1", access_tier: "A0", synthetic,
      grain: dta ? "opaque" : "panel", source_note: source || "本机虚构样本",
      ...(dta ? {} : {key_spec: {key_fields: keys.split(",").map(x => x.trim()).filter(Boolean)},
        ...(importMetadata?.columns_meta ? {columns_meta:importMetadata.columns_meta} : {})}),
    });
    await openSnapshot(result.snapshot_id);
    setPage(1);
  }

  async function chooseImportMetadata(file) {
    if (!file) {setImportMetadata(null); return;}
    const spec = JSON.parse(await file.text());
    setImportMetadata(spec);
    if (spec.name) setName(spec.name);
    if (spec.source_note) setSource(spec.source_note);
    if (spec.key_spec?.key_fields) setKeys(spec.key_spec.key_fields.join(","));
    setSynthetic(null);
  }

  async function newChange() {
    invalidate();
    const rev=sequence.current;
    if(history.head_snapshot_id!==dictionary.snapshot_id)throw Error("请先打开当前版本再创建候选");
    const common = {kind: changeKind, dataset_id: dictionary.dataset_id,
      base_snapshot_id: history.head_snapshot_id, reason: "界面审阅"};
    let replacementToken = payload;
    if (changeKind === "file" && replacement) {
      const form = new FormData();
      form.append("file", replacement);
      const staged = await api("/uploads/stage?access_tier=A0&synthetic=" + dictionary.synthetic, form);
      replacementToken = staged.file_token;
    }
    const data = (changeKind === "patch")
      ? {patch_or_file_token: [{key: JSON.parse(keyDraft), column: editColumn, value: editValue === "" ? null : JSON.parse(editValue)}]}
      : changeKind === "file" ? {patch_or_file_token: replacementToken}
      : changeKind === "restore_candidate" ? {target_snapshot_id: payload}
      : {columns_meta: JSON.parse(payload)};
    const next = await api("/changes", {...common, ...data});
    if(rev===sequence.current)await previewCandidate(next.candidate_id);
  }

  async function openCandidate(id,rev=++sequence.current) {
    setPreview(null);setCandidate(null);
    const current = await api("/changes/" + id);
    if(rev!==sequence.current||current.candidate_id!==id)return;
    setCandidate(current);
    if(validCandidate(current,current.base_snapshot_id))setPreview(current);
  }

  async function previewCandidate(id) {
    invalidate();
    const rev=sequence.current;
    await api("/changes/" + id + "/preview", {});
    if(rev===sequence.current)await openCandidate(id,rev);
  }

  async function restoreVersion(target) {
    const next = await api("/datasets/" + dictionary.dataset_id + "/restore-candidate",
      {target_snapshot_id:target, current_base:history.head_snapshot_id, reason:"恢复历史版本"});
    await previewCandidate(next.candidate_id);
    setPage(2);
  }

  async function loadDelegations(sessionId) {
    setDelegations((await api("/sessions/" + sessionId + "/delegations")).delegations);
  }

  function clearRunInputs() {
    setInput(null);
    setDownloadInput(null);
    setCheckpoint(null);
  }

  async function useSession(previous) {
    setOwnerId((await api("/identity")).principal_id);
    if(previous.bindings.length&&!dictionary)await openSnapshot(previous.bindings[0].snapshot_id);
    setSession(previous);
    setPurpose(previous.purpose);
    setPolicy(previous.exploration_execution_policy);
    setDelegation(null);
    clearRunInputs();
    await loadDelegations(previous.session_id);

  }

  async function createSession() {
    const me = await api("/identity");
    if (me.kind !== "owner") throw Error("需要 Owner 凭证");
    setOwnerId(me.principal_id);
    const created = await api("/sessions", {
      purpose, exploration_execution_policy: policy, bindings: [{dataset_id: dictionary.dataset_id, snapshot_id: snapshot}],
    });
    setSession(created);
    setDelegation(null);
    setDelegations([]);
    clearRunInputs();
  }

  async function loadAuthGrants() {
    try {
      const res = await api("/research-v3/authorized-sources");
      setAuthGrants(res.sources || []);
    } catch { /* ignore when restricted */ }
  }

  function parseExtraKeyFilters() {
    const out = [];
    if (city) out.push({field: "city_id", operator: "eq", value: city});
    const raw = keyRangeExpr.trim();
    if (!raw) return out;
    if (raw.startsWith("[")) {
      return [...out, ...JSON.parse(raw)];
    }
    for (const part of raw.split(/[;；]/).map(s => s.trim()).filter(Boolean)) {
      const mBetween = part.match(/^([A-Za-z0-9_.\u4e00-\u9fa5-]+)\s*(?::|between)?\s*(-?\d+(?:\.\d+)?)\s*(?:\.\.|,|~|到|to)\s*(-?\d+(?:\.\d+)?)$/i);
      if (mBetween) {
        const toScalar = v => /^-?\d+$/.test(v) ? Number(v) : v;
        out.push({field: mBetween[1], operator: "between", value: [toScalar(mBetween[2]), toScalar(mBetween[3])]});
        continue;
      }
      const mEq = part.match(/^([A-Za-z0-9_.\u4e00-\u9fa5-]+)\s*(?:=|==|:)\s*(.+)$/);
      if (mEq) {
        const valRaw = mEq[2].trim();
        out.push({field: mEq[1], operator: "eq", value: /^-?\d+$/.test(valRaw) ? Number(valRaw) : valRaw});
        continue;
      }
      throw Error("主键范围筛选格式示例：period: 2019..2022 或 period=2020");
    }
    return out;
  }

  function selector() {
    return {schema_version: 1, type: "table", columns: columns.split(",").map(x => x.trim()).filter(Boolean),
      key_filters: parseExtraKeyFilters(),
      purpose, destination: "local", limit: null};
  }

  async function issueGrant(target) {
    const scoped = selector();
    const base = {session_id:session.session_id, snapshot_id:snapshot, selector:scoped};
    setInput(null);
    setDownloadInput(null);
    for (const capability of [allowCompute && "compute", allowDownload && "download"].filter(Boolean)) {
      const issued = await api("/grants", {...base, principal_id:target, capability, purpose, destination:"local",
        expires_at:new Date(Date.now() + 900_000).toISOString()});
      const record = {...base, grant_id:issued.grant_id, principal_id:target};
      if (capability === "compute") setInput(record);
      else setDownloadInput(record);
    }
    await loadAuthGrants();
  }

  async function readRun(identifier) {
    setRunId(identifier);
    setRunLog(null);
    setRun(await api("/runs/" + identifier + "/results"));
  }

  useEffect(() => {
    if (page !== 4 || !run?.stata_lock || !["queued", "ready", "running"].includes(run.state)) return;
    let disposed = false;
    const timer = setInterval(async () => {
      try {
        const current = await api(`/runs/${run.run_id}/results`);
        if (!disposed) setRun(current);
      } catch (error) {
        if (!disposed) {setError(true); setNotice(error.message);}
      }
    }, 900);
    return () => {disposed = true; clearInterval(timer);};
  }, [page, run?.run_id, run?.state, token]);

  async function submitFormal() {
    const {principal_id, ...request} = input;
    const frozen = await api("/inputs/prepare", {...request, mode:"formal"});
    const value = await api("/runs", {schema_version:1, session_id:session.session_id,
      checkpoint_id:checkpoint.checkpoint_id, code_bundle_hash:checkpoint.code_bundle_hash,
      environment_lock:checkpoint.environment_lock, entrypoint_script:script, mode:"formal", requested_purpose:purpose,
      output_paths:["result.json"], seed:null, idempotency_key:crypto.randomUUID(), inputs:[{name:"table",
        snapshot_id:request.snapshot_id, grant_id:request.grant_id, selector:request.selector,
        view_hash:frozen.view_hash, dictionary_hash:frozen.dictionary_hash}]});
    setRun(value);
    setRunId(value.run_id);
  }

  return <Shell {...{page,go,settings,mode:isTeam,meta:dictionary,team,owner:ownerId,api,busy,error,notice}}
      toggle={force=>{if(page!==10||leave()){if(page===10)setPage(restricted?9:0);setSettings(force===true||!settings)}}}
      open={id=>act(()=>showAsset(id))}>
      {settings&&restricted&&<section className="panel"><p>当前使用团队身份。备份和配置由负责人管理。</p>
        <button onClick={()=>reset({})}>退出当前身份</button></section>}
      {!restricted&&<>
      {settings && <section className="panel settingsPanel" aria-label="设置与备份">
        {entry.account?<><Devices account={entry.account}/><div className="actions"><button disabled={busy} onClick={()=>act(async()=>setBackup(await api("/backups",{})),"备份完成")}>创建一致备份</button></div></>:<>
        <h2>{isTeam?"连接团队空间":"连接个人空间"}</h2>
        <p className="muted">{isTeam?"成员及审核人员请从团队协作进入。":"首次使用请初始化，已有空间用 owner.token 连接。"}</p>
        <Field label="Owner 凭证"><input type="password" autoComplete="off" value={token} autoFocus={entry.ownerKey!==undefined} onChange={e=>changeOwner(e.target.value)}/></Field>
        <div className="actions">
          {!isTeam&&<button disabled={busy} onClick={() => act(async () => {
            const original = token;
            const headers = {"Idempotency-Key": "ui-local-space", "Content-Type": "application/json"};
            if (original.trim()) headers.Authorization = "Bearer " + original.trim();
            const result = await fetch("/api/v1/spaces/init", {method:"POST", headers, body:JSON.stringify({space_name:"Argoism"})});
            if (!result.ok) throw Error("初始化失败，请核对实例状态");
            setOwnerId((await result.json()).owner_id);
          }, "个人空间已就绪")}>初始化个人空间</button>}
          <button onClick={()=>act(async()=>{const me=await api("/identity");if(me.kind!=="owner")throw Error("请使用负责人凭证");if(!leave())return;setOwnerId(me.principal_id);setSettings(false);setPage(isTeam?11:13)},"已连接研究空间")}>进入工作台</button>
          <button disabled={busy} onClick={() => act(async () => setBackup(await api("/backups", {})), "备份完成")}>创建一致备份</button>
        </div>
        </>}<small>仅 A0 · CSV 可对齐 · P-Secure、J2、P0c 已禁用</small>
        {backup && <p>备份 <code>{backup.backup_path}</code> · {backup.size_bytes} 字节</p>}
        <h2 className="section-break">本机 Stata</h2>
        <div className="actions">
          <button disabled={busy} onClick={() => act(async () => {
            setStataEnvironment(null); setStataEnvironment(await api("/stata/environment"));
          }, "已完成 Stata 批处理检测")}>检测 Stata</button>
          <button disabled={busy} onClick={() => act(async () => {
            setStataEnvironment(null); setStataEnvironment(await api("/stata/configuration", {executable:stataExecutable.trim() || null}));
          }, "Stata 设置已生效")}>应用路径设置</button>
        </div>
        <Field label="Stata 可执行文件路径（留空自动发现）"><input value={stataExecutable} onChange={e=>setStataExecutable(e.target.value)}/></Field>
        {stataEnvironment && <p>Stata/{stataEnvironment.edition} {stataEnvironment.version} · 已就绪 · {stataEnvironment.source}</p>}
      </section>}
      {page>=13&&!isTeam&&(ownerId?<Harness key={`${ownerId}:${page}`} {...{api,go,page,research,selectResearch,v3Bridge,liveParams,liveFocusTick,settings}} open={id=>act(()=>showAsset(id))}
        bundle={async id=>{
          const response=await fetch("/api/v1/harness/"+id+"/bundle",{headers:{Authorization:"Bearer "+token.trim()}});
          if(!response.ok)throw Error("证据包读取失败");
          const a=document.createElement("a");a.href=URL.createObjectURL(await response.blob());a.download=id+".zip";a.click();
          setTimeout(()=>URL.revokeObjectURL(a.href),5000)
        }}
        r3Bundle={async id=>{
          const response=await fetch("/api/v1/r3/tasks/"+id+"/bundle",{headers:{Authorization:"Bearer "+token.trim()}});
          if(!response.ok)throw Error("研究报告包读取失败");
          const a=document.createElement("a");a.href=URL.createObjectURL(await response.blob());a.download="r3-"+id.slice(0,8)+".zip";a.click();
          setTimeout(()=>URL.revokeObjectURL(a.href),5000)
        }}
        r4Bundle={async id=>{
          const response=await fetch("/api/v1/r4/rounds/"+id+"/bundle",{headers:{Authorization:"Bearer "+token.trim()}});
          if(!response.ok)throw Error("R4 报告包读取失败");
          const a=document.createElement("a");a.href=URL.createObjectURL(await response.blob());a.download="r4-"+id.slice(0,8)+".zip";a.click();
          setTimeout(()=>URL.revokeObjectURL(a.href),5000)
        }}
        r5Bundle={async (id,current)=>{
          const response=await fetch("/api/v1/r5/pilots/"+id+"/bundle",{headers:{Authorization:"Bearer "+token.trim()}});
          if(response.status===401&&entry.account)entry.account.exit();
          if(!response.ok)throw Error("R5 证据包读取失败");
          const blob=await response.blob();
          if(!current())return;
          const a=document.createElement("a");a.href=URL.createObjectURL(blob);a.download="r5-"+id.slice(0,8)+".zip";a.click();
          setTimeout(()=>URL.revokeObjectURL(a.href),5000)
        }}/>:<button onClick={()=>setSettings(true)}>请先连接个人空间</button>)}
      {page===12&&!isTeam&&(ownerId?<Studies api={api} meta={dictionary} dirty={dirty}/>:<section className="panel">请在设置与备份中连接个人空间。</section>)}
      {page===11&&(ownerId?<Catalog api={api} open={id=>act(()=>showAsset(id))} go={go} team={isTeam} home/>:
        <section className="panel"><p>请先连接研究空间。</p><button onClick={()=>setSettings(true)}>设置连接</button></section>)}
      {page===0&&ownerId&&<Catalog api={api} open={id=>act(()=>showAsset(id))} go={go}/>}
      {page === 0 && <>
        <section className="panel asset-search">
          <h2>查找资产与字段</h2>
          <form className="inline" onSubmit={e => {e.preventDefault(); act(async () => setMatches((await api("/datasets?query=" + encodeURIComponent(query))).matches));}}>
            <Field label="搜索词"><input value={query} onChange={e => setQuery(e.target.value)}/></Field>
            <button disabled={busy}>搜索</button>
          </form>
          {matches.length > 0 && <table><thead><tr><th>资产</th><th>字段</th><th>单位</th></tr></thead><tbody>
            {matches.map((item,i) => <tr key={i}><td><button className="textButton" onClick={() => act(async () => {
              await showAsset(item.snapshot_id);
            })}>{item.name}</button></td><td>{item.variable_name || "原件"}</td><td>{format(item.unit)}</td></tr>)}
          </tbody></table>}
        </section>
        <details className="panel asset-import">
          <summary>导入 A0 数据</summary>
          <div className="grid">
            <Field label="资产名称"><input value={name} onChange={e => setName(e.target.value)}/></Field>
            <Field label="CSV 或 DTA"><input type="file" accept=".csv,.dta" onChange={e => {setUploads(e.target.files[0]);setSynthetic(null)}}/></Field>
          </div>
          <details><summary>高级选项</summary><Field label="字典与导入设置 JSON（可选）"><input type="file" accept=".json"
            onChange={e=>act(()=>chooseImportMetadata(e.target.files[0]),"导入设置已读取")}/></Field></details>
          <div className="grid"><Field label="CSV 主键（逗号分隔）"><input value={keys} onChange={e=>setKeys(e.target.value)}/></Field><Field label="来源与权利"><input value={source} onChange={e=>setSource(e.target.value)}/></Field></div>
          <div className="asset-class" role="group" aria-label="资料分类">{[true,false].map(v=><label key={String(v)}><input type="radio" name="a0-origin" checked={synthetic===v} onChange={()=>setSynthetic(v)}/>{v?"虚构样本":"公开 A0 资料"}</label>)}</div>
          {(!name||!uploads||synthetic===null||(!synthetic&&!source))&&<p className="muted">请填写名称、选择文件并确认分类。公开资料须注明来源与权利。</p>}
          <button className="primary" disabled={busy || synthetic===null || !name || !uploads || (!synthetic && !source)} onClick={() => act(importFile, "已登记并发布 V1")}>导入并封存</button>
        </details>
      </>}
      {page === 1 && <section className="panel">
        <form className="inline" onSubmit={e => {e.preventDefault(); act(() => openSnapshot(snapshot));}}>
          <Field label="快照 ID"><input data-testid="snapshot-id" value={snapshot} onChange={e => {invalidate();setSnapshot(e.target.value);setDictionary(null);setHistory(null);clearRunInputs()}}/></Field>
          <button disabled={busy || !snapshot}>打开快照</button>
        </form>
        {dictionary && <><h2>{dictionary.name} · V{dictionary.version}</h2>
          <button className="primary" onClick={()=>go(10)}>查看数据与编辑</button>
          {!isTeam&&<button onClick={()=>go(12)}>从资产建项</button>}
          <p className="muted">字典 SHA-256 <code>{dictionary.dictionary_hash}</code></p>
          <table><thead><tr><th>字段</th><th>类型</th><th>别名</th><th>单位</th></tr></thead><tbody>
            {dictionary.columns.map(col => <tr key={col.variable_id}><td>{col.physical_name}</td><td>{col.physical_type}</td>
              <td>{col.aliases.join("、") || "—"}</td><td>{format(col.unit)}</td></tr>)}
          </tbody></table>
          {dictionary.storage_format === "parquet" ? <FormatObjects dictionary={dictionary} busy={busy} result={formatVerification}
            inspect={() => act(async () => setFormatVerification(await api(`/formats/snapshots/${dictionary.snapshot_id}/stata-verification`)))}/>
            : <details><summary>原件 SHA-256</summary><code>{dictionary.files[0].sha256}</code></details>}
          {dictionary.asset_type === "dta" && <>
            <h3>Stata 原生字典</h3>
            <button disabled={busy} onClick={() => {setFormatOriginal(dictionary); setPage(6);}}>从此原件生成分析表</button>
            <button disabled={busy} onClick={() => act(async () => {
              setStataDictionary(await api(`/snapshots/${dictionary.snapshot_id}/stata-dictionary`, {}));
            }, "Stata 原生字典已就绪")}>生成或读取 Stata 字典</button>
            <form className="inline" onSubmit={e=>{ e.preventDefault(); act(async () => {
              setStataDictionary(await api(`/snapshots/${dictionary.snapshot_id}/stata-dictionary?query=${encodeURIComponent(stataQuery)}`));
            }); }}>
              <Field label="变量名称或标签"><input value={stataQuery} onChange={e=>setStataQuery(e.target.value)}/></Field>
              <button disabled={busy}>搜索 Stata 字典</button>
            </form>
            {stataDictionary && <><p>{stataDictionary.row_count} 行 · 排序 {stataDictionary.sort_keys.join("、") || "—"} · 原生重开已核对</p>
              <table><thead><tr><th>变量</th><th>存储类型</th><th>显示格式</th><th>标签</th><th>值标签</th><th>缺失值</th></tr></thead>
                <tbody>{stataDictionary.variables.map(item=><tr key={item.name}><td>{item.name}</td><td>{item.storage_type}</td>
                  <td>{item.format}</td><td>{item.label}</td><td>{format(item.value_labels)}</td>
                  <td>{item.empty_strings === undefined ? format(item.missing) : `${item.empty_strings} 个空字符串`}</td></tr>)}</tbody></table>
            </>}
          </>}
          {dictionary.source_refs.map(source => <p key={source.source_id}>来源 {source.rights_note}</p>)}
          <h3 id="history">历史版本</h3>
          <ul>{history?.versions.map(version => <li key={version.snapshot_id}>
            <button disabled={busy} onClick={() => act(() => openSnapshot(version.snapshot_id))}>查看 V{version.version}</button>
            {" "}{version.snapshot_id === history.head_snapshot_id ? "当前版本" :
              <button disabled={busy} onClick={() => act(() => restoreVersion(version.snapshot_id), "恢复候选已建立")}>
                恢复 V{version.version} 为候选</button>}
          </li>)}</ul>
        </>}
      </section>}
      {page === 2 && <section className="panel">
        <h2>待审候选</h2>
        <button disabled={busy} onClick={() => act(async () => setCandidates((await api("/changes")).candidates), "待审候选已载入")}>
          查找待审候选</button>
        {candidates && <ul>{candidates.map(item => <li key={item.candidate_id}>
          <button data-candidate-id={item.candidate_id} disabled={busy}
            onClick={() => act(() => openCandidate(item.candidate_id), "候选已载入")}>审阅 {item.name} · {item.kind} · {item.state}</button>
        </li>)}</ul>}
        {candidates?.length === 0 && <p>当前没有待审候选。</p>}
        {candidate&&!preview&&candidate.state!=="draft"&&<p className="danger">基线或候选状态已变化。请核对当前快照后重新预演。</p>}
        {candidate?.patch?.length===1&&<button onClick={()=>act(()=>showAsset(candidate.base_snapshot_id,candidate))}>在表格中核对</button>}
        <h2 className="section-break">预演 Data PR</h2>
        <div onChangeCapture={invalidate}>
        <Field label="变更类型"><select value={changeKind} onChange={e => {setChangeKind(e.target.value);setPreview(null);}}>
          <option value="patch">逐键补缺</option><option value="file">替换文件</option>
          <option value="metadata_only">修订字典</option><option value="restore_candidate">恢复历史</option>
        </select></Field>
        {changeKind === "file" && <Field label="选择替换原件（可选）">
          <input type="file" onChange={event => setReplacement(event.target.files[0] || null)}/>
        </Field>}
        {changeKind === "patch" ? <div className="grid">
          <Field label="主键 JSON"><input value={keyDraft} onChange={e=>setKeyDraft(e.target.value)}/></Field>
          <Field label="字段"><input value={editColumn} onChange={e=>setEditColumn(e.target.value)}/></Field>
          <Field label="新值 JSON"><input value={editValue} onChange={e=>setEditValue(e.target.value)}/></Field>
        </div> : <Field label={changeKind === "file" ? "暂存文件令牌" : changeKind === "restore_candidate" ? "历史快照 ID" : "字段元数据 JSON"}>
          <textarea value={payload} onChange={e=>setPayload(e.target.value)}/></Field>}
        </div>
        <button className="primary" disabled={busy || !dictionary} onClick={() => act(newChange, "预演已绑定候选哈希")}>创建并预演</button>
        {candidate && <p data-testid="candidate-id">{candidate.candidate_id}</p>}
        {candidate?.state === "draft" &&
          <button disabled={busy} onClick={() => act(() => previewCandidate(candidate.candidate_id), "预演已绑定候选哈希")}>预演已有候选</button>}
        {preview && <div className="preview">
          <h3>待确认差异</h3>
          {candidate.patch?.length!==1&&<p>本候选涉及整行、多个字段或版本结构，无法按单格对齐。请核对逐键差异。</p>}
          {!preview.research_impact&&<p>下游依赖尚未核实</p>}
          <p>{candidate.name} · 基线 V{candidate.base_version} · {candidate.kind}</p>
          <details><summary>预演摘要</summary><code>{preview.bound_hash}</code></details>
          {preview.diff.cells.length > 0 && <table><thead><tr><th>操作</th><th>主键</th><th>字段</th><th>旧值</th><th>新值</th></tr></thead><tbody>
            {preview.diff.cells.map((row,i)=><tr key={i}><td>{{insert:"整行新增",delete:"整行删除",update:"修改"}[row.operation]||row.operation}</td><td>{format(row.key)}</td><td>{row.column}</td><td>{format(row.old)}</td><td>{format(row.new)}</td></tr>)}
          </tbody></table>}
          {preview.diff.metadata.length > 0 && <pre>{JSON.stringify(preview.diff.metadata, null, 2)}</pre>}
          {preview.research_impact && <section className="research">
            <h3>发布前影响预览</h3>
            <ImpactSummary report={preview.research_impact}/>
          </section>}
          {preview.diff.partitions && <table aria-label="年度分区差异"><thead><tr><th>年度</th><th>状态</th></tr></thead>
            <tbody>{preview.diff.partitions.map(part => <tr key={part.path}>
              <td>{part.year ?? "—"}</td><td>{part.reused ? "复用" : part.old && part.new ? "更新" : part.new ? "新增" : "移除"}</td></tr>)}</tbody>
          </table>}
          <button className="primary" disabled={busy} onClick={() => act(async () => {
            let result;
            try{result=await confirmPublication(api,preview)}
            catch(e){if(/NEEDS_REBASE|IMPACT_CHANGED|PREVIEW_MISMATCH|ACCESS_DENIED/.test(e.message))setPreview(null);throw e}
            await openSnapshot(result.snapshot_id); setPreview(null); setCandidate(null);
            if (candidates) setCandidates((await api("/changes")).candidates);
          }, "Owner 已确认发布")}>Owner 确认并发布</button>
        </div>}
      </section>}
      {page === 3 && <>
        <section className="panel">
          <div className="actions" style={{justifyContent:"space-between",alignItems:"center",marginTop:0}}>
            <h2 style={{margin:0}}>研究会话</h2>
            <div className="actions" style={{margin:0}}>
              <button disabled={busy} onClick={() => act(async () => {
                setSessions((await api("/sessions")).sessions);
                await loadAuthGrants();
              }, "已刷新")}>刷新</button>
              <button onClick={() => { setV3State(prev => ({...prev, openSection: true})); go(13); }}>返回研究</button>
            </div>
          </div>
          {sessions && <ul>{sessions.map(item => <li key={item.session_id}><button disabled={busy}
            onClick={() => act(() => useSession(item), "研究会话已打开")}>打开会话 {item.purpose}</button></li>)}</ul>}
          <div className="grid"><Field label="用途"><input value={purpose} onChange={e => setPurpose(e.target.value)}/></Field>
            <Field label="运行策略"><select value={policy} onChange={e=>setPolicy(e.target.value)}>
              <option value="auto_run_trusted_a0">受信自动运行</option><option value="require_confirm_each_run">每次由 Owner 确认</option>
            </select></Field></div>
          <div className="actions"><button className="primary" disabled={busy || !purpose || !dictionary} onClick={() => act(createSession,"会话已建立")}>创建会话</button>
            <button disabled={busy || !session || !dictionary} onClick={() => act(async () => {
              const changed = await api("/sessions/" + session.session_id + "/bindings",
                {expected_revision:session.revision, bindings:[{dataset_id:dictionary.dataset_id,snapshot_id:snapshot}]});
              setSession({...session, revision:changed.revision}); clearRunInputs();
              await loadAuthGrants();
            }, "会话已绑定当前快照")}>绑定当前快照</button></div>
          {session && <p>工作区 <code data-testid="workspace-root">{session.workspace_root}</code></p>}
        </section>
        <section className="panel">
          <h2>授权切片</h2>
          <p className="muted">{!dictionary?"请先打开资产快照":!session?"先创建或打开会话":"选择字段与权限"} · 数据授权 15 分钟，委托令牌 1 小时</p>
          {dictionary?.columns?.length > 0 && <div style={{marginBottom:10}}>
            <div className="actions" style={{margin:"4px 0",alignItems:"center"}}>
              <span className="muted">{dictionary.name} V{dictionary.version} 字段：</span>
              <button type="button" onClick={() => setColumns(dictionary.columns.map(c => c.physical_name || c.name).join(","))}>全选字段</button>
            </div>
            <div className="actions" style={{margin:"4px 0",gap:6}}>
              {dictionary.columns.map(c => {
                const colName = c.physical_name || c.name;
                const chosen = columns.split(",").map(x => x.trim()).filter(Boolean);
                const on = chosen.includes(colName);
                return <button type="button" key={colName} aria-pressed={on}
                  style={{padding:"3px 10px",borderRadius:6,border:on?"1px solid #48647c":"1px solid #CFD6E4",
                          background:on?"#eef1f4":"#fff",color:on?"#30475a":"#424754",fontSize:".78rem"}}
                  onClick={() => {
                    const next = on ? chosen.filter(x => x !== colName) : [...chosen, colName];
                    setColumns(next.join(","));
                  }}>{on ? "✓ " : ""}{colName}{c.unit ? ` (${c.unit})` : ""}</button>;
              })}
            </div>
          </div>}
          <div className="grid"><Field label="授权字段"><input value={columns} onChange={e=>setColumns(e.target.value)}/></Field>
            <Field label="主键筛选"><input placeholder="例如 period: 2019..2022…" value={keyRangeExpr} onChange={e=>setKeyRangeExpr(e.target.value)}/></Field>
            <Field label="限定城市 (兼容旧版)"><input value={city} onChange={e=>setCity(e.target.value)}/></Field></div>
          <fieldset><legend>授权范围</legend>
            <label className="toggle"><input type="checkbox" checked={allowDownload}
              onChange={e=>setAllowDownload(e.target.checked)}/>允许下载 (download)</label>
            <label className="toggle"><input type="checkbox" checked={allowCompute}
              onChange={e=>setAllowCompute(e.target.checked)}/>允许本机计算 (compute)</label>
          </fieldset>
          <div className="actions">
            <button disabled={busy || !dictionary || !session || !ownerId || !(allowCompute || allowDownload)} className="primary"
              onClick={() => act(() => issueGrant(ownerId), "已授予 Owner 切片")}>授权给 Owner</button>
            <button disabled={busy || !session} onClick={() => act(async () => {
              setDelegation(await api("/sessions/" + session.session_id + "/delegations",
                {requested_scope:["catalog","data","workspace","run"], expires_at:new Date(Date.now()+3_600_000).toISOString()}));
              await loadDelegations(session.session_id);
            }, "委托令牌已签发")}>签发委托</button>
            <button disabled={busy || !dictionary || !delegation || !(allowCompute || allowDownload)}
              onClick={() => act(() => issueGrant(delegation.principal_id), "已授予委托切片")}>授权给委托</button>
          </div>
          {delegation?.delegate_token && <Field label="委托令牌"><input data-testid="delegate-token" type="password" readOnly value={delegation.delegate_token}/></Field>}
          {input && <details><summary>计算授权 · {input.principal_id}</summary><code data-testid="current-input">{JSON.stringify(input)}</code></details>}
          {downloadInput && <details><summary>下载授权 · {downloadInput.principal_id}</summary><code data-testid="download-input">{JSON.stringify(downloadInput)}</code></details>}
          {authGrants.length > 0 && <div style={{marginTop:10}}>
            <strong>已授权切片</strong>
            <ul>{authGrants.map(g => <li key={g.grant_id}>
              <code>{g.dataset_name} · V{g.version}</code> · <code>{g.capability}</code> · [{g.allowed_columns.join(", ")}]
              {g.key_filters?.length ? ` · ${JSON.stringify(g.key_filters)}` : ""}
              {!g.eligible && g.ineligible_reason ? ` · ${g.ineligible_reason}` : ""}
              <button disabled={busy} style={{marginLeft:8}} onClick={() => act(async () => {
                await api("/grants/" + g.grant_id + "/revoke", {});
                if (input?.grant_id === g.grant_id) setInput(null);
                if(downloadInput?.grant_id===g.grant_id)setDownloadInput(null);
                await loadAuthGrants();
              }, "授权已撤销")}>撤销授权</button>
            </li>)}</ul>
          </div>}
          {session && <ul aria-label="会话委托">{delegations.map(item => <li key={item.delegation_id}>
            <code>{item.delegation_id}</code> · {item.revoked_at ? "已撤销" : item.active ? "有效" : "已过期"}
            {item.active && <><button disabled={busy} onClick={() => setDelegation(item)}>选择委托</button>
              <button disabled={busy} onClick={() => act(async () => {
                await api("/delegations/" + item.delegation_id + "/revoke", {});
                if (delegation?.delegation_id === item.delegation_id) setDelegation(null);
                if (input?.principal_id === item.principal_id) setInput(null);
                if (downloadInput?.principal_id === item.principal_id) setDownloadInput(null);
                await loadDelegations(session.session_id);
              }, "委托已撤销")}>撤销委托</button></>}
          </li>)}</ul>}
        </section>
      </>}
      {page === 4 && <>
        {input && input.principal_id === ownerId && (dictionary?.asset_type === "csv" || dictionary?.storage_format === "parquet") && dictionary.snapshot_id === input.snapshot_id ?
          <StataAnalysis key={input.grant_id} input={input} dictionary={dictionary} run={run} api={api} act={act} busy={busy}
            Field={Field} openRun={readRun}/> :
          <section className="panel"><h2>Stata 受控回归</h2><p>CSV 快照需 Owner 计算授权。</p></section>}
        <section className="panel">
          <h2>冻结与提交</h2>
          <Field label="分析脚本"><input value={script} onChange={e=>setScript(e.target.value)}/></Field>
          <div className="actions">
            <button disabled={busy || !session} onClick={() => act(async () => setCheckpoint(await api("/workspaces/checkpoints",
              {workspace_id:session.workspace_id})), "检查点已冻结")}>冻结工作区</button>
            <button className="primary" disabled={busy || !checkpoint || !input || input.principal_id !== ownerId}
              onClick={() => act(submitFormal, "正式运行待 Owner 确认")}>提交正式重跑</button>
          </div>
          {checkpoint && <details><summary>冻结检查点</summary>
            <code data-testid="checkpoint-info">{JSON.stringify(checkpoint)}</code></details>}
        </section>
        <section className="panel">
          <h2>运行状态和结果</h2>
          <button disabled={busy} onClick={() => act(async () => setRuns((await api("/runs")).runs), "运行列表已载入")}>查找已有运行</button>
          {runs && <ul>{runs.map(item => <li key={item.run_id}><button disabled={busy} data-run-id={item.run_id}
            onClick={() => act(() => readRun(item.run_id))}>{item.purpose} · {item.runner_type === "stata" && "Stata · "}{item.mode} · {item.state}</button></li>)}</ul>}
          <form className="inline" onSubmit={e=>{e.preventDefault();act(()=>readRun(runId));}}>
            <Field label="运行 ID"><input value={runId} onChange={e=>setRunId(e.target.value)}/></Field>
            <button disabled={busy || !runId}>读取运行</button></form>
          {run && <><p className="outcome">状态 <strong data-testid="run-state">{run.state}</strong> · {run.mode}</p>
            <p>{run.remote?"远程 Python · "+(run.remote_runtime?.system||"已指定配对节点"):"本机计算"}{run.receipt_hash&&<> · 回执 <code>{run.receipt_hash}</code></>}</p>
            <p>执行耗时 {run.elapsed_seconds} 秒 {run.terminal_reason && "· " + run.terminal_reason}</p>
            <dl aria-label="运行锁定摘要">
              <dt>输入清单 SHA-256</dt><dd><code>{run.input_manifest_hash}</code>
                <ul>{run.input_locks.map(item => <li key={item.name}>{item.name} · 快照 <code>{item.snapshot_id}</code>
                  {" "}· 列 {item.selector.columns.join("、")}
                  {" "}· 视图 <code>{item.view_hash}</code> · 字典 <code>{item.dictionary_hash}</code></li>)}</ul></dd>
              <dt>冻结代码 SHA-256</dt><dd>{run.entrypoint_script} · <code>{run.code_hash}</code></dd>
              <dt>环境 SHA-256</dt><dd>{run.stata_lock ? `Stata/${run.environment_lock.edition} ${run.environment_lock.version}` :
                <>Python {run.environment_lock.python_version} · 依赖锁 <code>{run.environment_lock.dependency_lock_hash}</code></>}
                {" "}· <code>{run.env_hash}</code></dd>
            </dl>
            {run.stata_lock && <StataLocks lock={run.stata_lock} environment={run.environment_lock}/>}
            {run.analysis_lock && <details open><summary>CDA 来源与衍生字段</summary>
              <p>{run.analysis_lock.input_policy} · V{run.analysis_lock.source.version}</p>
              <p>快照 <code>{run.analysis_lock.source.snapshot_id}</code></p>
              <p>人均 GDP = {run.analysis_lock.field_lineage.gdp_per_capita.formula}</p>
              <p>输入字段 {run.analysis_lock.field_lineage.gdp_per_capita.source_fields.join("、")}</p>
            </details>}
            {["queued","awaiting_owner_confirmation","ready","running"].includes(run.state) &&
              <button disabled={busy || run.cancel_requested} onClick={() => act(async () => {
                await api("/runs/" + run.run_id + "/cancel", {});
                await readRun(run.run_id);
              }, "已请求取消运行")}>取消运行</button>}
            {run.result && (run.stata_lock ? <StataResult result={run.result}/> : <pre data-testid="run-result">{JSON.stringify(run.result)}</pre>)}
            {run.stata_lock && <>
              <button disabled={busy} onClick={()=>act(async()=>setRunLog(await api(`/runs/${run.run_id}/logs`)))}>查看 Stata 运行日志</button>
              {runLog && <pre aria-label="Stata 运行日志">{runLog.log || runLog.diagnostic}</pre>}
              {run.receipt_hash && <p>回执 SHA-256 <code>{run.receipt_hash}</code> · 审阅状态 <strong>{run.human_decision}</strong></p>}
            </>}
            {run.state === "awaiting_owner_confirmation" && <button className="primary" disabled={busy} onClick={() => act(async () => {
              const result = await api("/runs/" + run.run_id + "/confirm", {
                expected_input_hash:run.input_manifest_hash, expected_code_hash:run.code_hash, expected_env_hash:run.env_hash});
              setRun(result);
            }, run.mode === "formal" ? "Owner 已确认正式重跑" : "Owner 已确认探索运行")}>
              {run.mode === "formal" ? "Owner 确认正式重跑" : "Owner 确认探索运行"}</button>}
            {run.receipt_hash && run.human_decision === "pending" && run.mode === "formal" && <button
              disabled={busy || run.synthetic} onClick={() => act(async () => {
                await api("/runs/" + run.run_id + "/accept", {expected_receipt_hash:run.receipt_hash,decision:"accepted",reason:"Owner 审阅"});
                await readRun(run.run_id);
              }, "Owner 已接纳正式回执")}>接纳正式回执</button>}
            {run.synthetic && <p className="muted">虚构结果可用于流程验证，正式接纳禁用。</p>}
          </>}
        </section>
      </>}
      <div hidden={page !== 5}><CDA api={api} act={act} busy={busy} Field={Field}
        openCandidate={async id=>{await previewCandidate(id);setPage(2);}}
        openRun={async id=>{await readRun(id);setPage(4);}}/></div>
      {page === 6 && <Formats Field={Field} api={api} act={act} busy={busy} original={formatOriginal}
        openSnapshot={async id=>{await openSnapshot(id);setPage(1);}}/>}
      <div hidden={page !== 7}><Research Field={Field} api={api} act={act} busy={busy}
        openAnalysis={async id=>{await openSnapshot(id);setPage(3);}}/></div>

      {page===8 && <Mixed key={token} api={api} act={act} busy={busy}/>}
      </>}
      {page===10&&dictionary&&<Asset key={dictionary.snapshot_id+":"+String(saved?.candidate_id||saved?.rebased||grant||"")}
        {...{api:restricted?service(task.token):api,meta:dictionary,history,receipt,saved,dirty,go,grant}}
        open={showAsset}/>}
      {restricted&&![9,10].includes(page)&&<MemberDesk key={page+":"+task?.task} {...{task,act,page,busy,go}} view={g=>act(()=>view(g))}/>}
      {isTeam&&<div hidden={page!==9}><Team act={act} busy={busy} onReset={changeTeam} onBoard={connected} initial={entry.teamKey}/></div>}
  </Shell>;
}
const coding=new URLSearchParams(location.search).get("coding");
createRoot(document.querySelector("#root")).render(coding?<CodingDesk round={coding}/>:<Account>{account=><Workspace account={account}/>}</Account>);
