import React,{useEffect,useRef,useState} from "react";

const heads=rows=>rows.filter(x=>!rows.some(y=>y.previous===x.id)).reverse();
const show=x=>JSON.stringify(x,null,2);

const PERM_PLAIN={
  "guidance.read":"仅读取声明式工作流与规则文本（禁止加载或执行包内任何脚本或钩子）",
  "projection.read":"仅在 Windows AppContainer 沙箱内读取已授权数据投影（无宿主机写入或联网）",
  "result.write":"仅允许写出受控计算回执 JSON，并接受宿主核验",
  "scores.read":"仅对选定评分视图执行声明式只读列统计运算",
  "constraints.read":"仅读取有限选择有理约束向量供 Lean 4 核验定理",
};

const CHECK_PLAIN={
  missing_summary:"缺失值与完整案例统计（同一行多列同缺失不重复扣减；有效样本为 0 时拦截通过）",
  zero_variance_guard:"解释变量零变异守卫（不同取值 ≤ 1 或方差为零时拦截斜率估计并引导改规）",
  log:"运行日志与计算产物回执核验",
  xtreg:"Stata 面板双向固定效应命令核验",
  table:"结果表与日志系数/标准误一致交叉核验",
};

const runPhases={active:"进行中",complete:"已完成",failed:"已失败",cancelled:"已取消",expired:"已过期",revoked:"已撤销"};
const v2Phases={active:"进行中",completed:"已完成",failed:"已失败",cancelled:"已取消",stopped:"已停止"};

function describePerms(perms){
  if(!perms?.length)return "未申请额外数据或宿主权限";
  return perms.map(p=>PERM_PLAIN[p]||p).join("；");
}

function versionDiffText(a,b){
  return Object.keys({...a,...b}).filter(k=>show(a[k])!==show(b[k])).map(k=>`${k}\n- ${show(a[k])}\n+ ${show(b[k])}`).join("\n")||"版本内容无差异";
}

function renderImpactText(impact){
  if(!impact)return "影响范围：无法判断（历史已冻结研究继续保持其原始引用版本）";
  if(!impact.known)return "影响范围：无法判断";
  return `影响范围：${impact.label}`;
}

export function ExtensionCenter({home,api,busy,act,refresh,v3Data,reloadV3,defaultFilter="all",v3Bridge}){
  const [localData,setLocalData]=useState(v3Data||null);
  const data=v3Data||localData;
  const [envData,setEnvData]=useState(v3Data?.environments||null);
  const [envOpen,setEnvOpen]=useState(false);
  const [filter,setFilter]=useState(defaultFilter);
  const [q,setQ]=useState("");
  const [selectedKey,setSelectedKey]=useState(null);
  const [detailTab,setDetailTab]=useState("overview");
  const [selectedName,setSelectedName]=useState("");
  const [preview,setPreview]=useState(null);
  const [previewBusy,setPreviewBusy]=useState(false);
  const [patch,setPatch]=useState(null);
  const [showExamples,setShowExamples]=useState(false);
  const [manualText,setManualText]=useState("");
  const [confirmOp,setConfirmOp]=useState(null);
  const [feedback,setFeedback]=useState(null);
  const [probeBusy,setProbeBusy]=useState(false);

  const fileRef=useRef(null);
  const fileBtnRef=useRef(null);
  const previewHeadingRef=useRef(null);
  const patchHeadingRef=useRef(null);
  const lastFocusRef=useRef(null);
  const previewSeqRef=useRef(0);

  useEffect(()=>{if(v3Data)setLocalData(v3Data);},[v3Data]);
  useEffect(()=>{if(v3Data?.environments)setEnvData(v3Data.environments);},[v3Data?.environments]);

  const reload=async()=>{
    if(reloadV3)return reloadV3();
    const d=await api("/research-v3");
    setLocalData(d);
    return d;
  };

  useEffect(()=>{
    if(!v3Data)reload().catch(e=>setFeedback({err:true,text:e.message}));
  },[]);

  const syncAll=async()=>{
    await reload();
    if(refresh)await refresh();
  };

  const notifyAct=(fn,msg)=>{
    setFeedback(null);
    return act(async()=>{
      await fn();
      if(msg)setFeedback({err:false,text:msg});
    }).catch(e=>setFeedback({err:true,text:e?.message||"操作未完成"}));
  };

  const probeEnv=(body={})=>{
    if(probeBusy)return;
    setProbeBusy(true);
    setFeedback(null);
    return act(async()=>{
      const res=await api("/research-v3/probe",body);
      if(!body.id&&!body.manifest)setEnvData(res);
      await syncAll();
      setFeedback({err:false,text:body.id?"已完成该运行插件环境核验":"已完成 Stata / Python / Lean 环境就绪探测"});
    }).finally(()=>setProbeBusy(false));
  };

  async function requestPreview(filename,content){
    const seq=++previewSeqRef.current;
    lastFocusRef.current=document.activeElement;
    setPatch(null);
    setConfirmOp(null);
    setPreviewBusy(true);
    setFeedback(null);
    try{
      const res=await api("/research-v3/extensions/preview",{filename,content});
      if(seq!==previewSeqRef.current)return;
      setPreview({...res,filename});
      setSelectedName(filename);
      requestAnimationFrame(()=>previewHeadingRef.current?.focus());
    }catch(e){
      if(seq!==previewSeqRef.current)return;
      setFeedback({err:true,text:e.message});
    }finally{
      if(seq===previewSeqRef.current)setPreviewBusy(false);
    }
  }

  function closePreview(restoreFocus=true){
    previewSeqRef.current++;
    setPreview(null);
    setPreviewBusy(false);
    setSelectedName("");
    if(fileRef.current)fileRef.current.value="";
    if(restoreFocus)requestAnimationFrame(()=>{
      if(lastFocusRef.current&&typeof lastFocusRef.current.focus==="function")lastFocusRef.current.focus();
      else fileBtnRef.current?.focus();
    });
  }

  function onPickFile(e){
    const f=e.target.files?.[0];
    if(!f)return;
    setSelectedName(f.name);
    const reader=new FileReader();
    reader.onload=()=>requestPreview(f.name,String(reader.result||""));
    reader.onerror=()=>{
      setFeedback({err:true,text:"读取本地文件失败，请确认文件权限与 UTF-8 编码"});
    };
    reader.readAsText(f,"utf-8");
  }

  function confirmImport(){
    if(!preview?.valid||!preview.action_payload||previewBusy||busy)return;
    setPreviewBusy(true);
    const isUpd=Boolean(preview.update_target);
    const msg=isUpd?"扩展已更新（历史研究保持原版本）":"扩展已安装至工作区";
    const {target,body}=preview.action_payload;
    act(async()=>{
      let createdId=null;
      if(target==="harness")await api("/harness",{action:"plugin",plugin:body.plugin});
      else{const res=await api("/research-v3",body);createdId=res?.id||null;}
      closePreview(false);
      const fresh=await reload();
      if(refresh)await refresh();
      if(createdId&&fresh){
        const sk=(fresh.skills||[]).find(r=>r.id===createdId);
        const pl=(fresh.plugins||[]).find(r=>r.id===createdId);
        if(sk)setSelectedKey("skill:"+sk.stream);
        else if(pl)setSelectedKey("plugin:"+pl.stream);
      }else if(target==="harness"&&preview.preview?.id){
        setSelectedKey("v2:"+preview.preview.id);
      }
      setFeedback({err:false,text:msg});
    }).catch(e=>{
      setFeedback({err:true,text:e?.message||"安装或更新未成功，请刷新状态后重试"});
    }).finally(()=>setPreviewBusy(false));
  }

  function sendV3(body,msg){
    return notifyAct(async()=>{
      await api("/research-v3",body);
      setPatch(null);
      setConfirmOp(null);
      await syncAll();
    },msg);
  }

  function sendV2(plugin,msg){
    return notifyAct(async()=>{
      await api("/harness",{action:"plugin",plugin});
      setConfirmOp(null);
      await syncAll();
    },msg);
  }

  if(!data)return <p role="status">正在读取扩展中心与环境配置…</p>;

  const skillHeads=heads(data.skills);
  const pluginHeads=heads(data.plugins);
  const upstreamSource=data.upstream_source||"https://github.com/maxwell2732/codex-stata-for-economists";
  const upstreamPkgId=data.upstream_package_id||"upstream:codex-stata-for-economists";
  const isUpstreamSkill=b=>(b?.kind||"skill")==="skill"&&(b?.package_id===upstreamPkgId||b?.source===upstreamSource);
  const hasUpstreamSkill=skillHeads.some(x=>isUpstreamSkill(x.body));
  const v3Runs=data.runs||[];
  const v2Runs=home?.runs||null;
  const addonHist=data.addon_history||{};

  const cards=[];
  for(const x of skillHeads){
    const b=x.body;
    const active=b.enabled!==false;
    const prior=data.skills.filter(y=>y.stream===x.stream&&y.id!==x.id);
    const allIds=[x,...prior].map(y=>y.id);
    // Strict exact provenance by frozen Skill record ID (never guesses by name or pilot)
    const headRuns=v3Runs.filter(r=>r.skill===x.id);
    const allRuns=v3Runs.filter(r=>r.skill&&allIds.includes(r.skill)).map(r=>({
      id:r.id,goal:r.goal,phase:r.phase,phaseLabel:runPhases[r.phase]||r.phase,
      usedVersion:r.skill_pkg_version||`记录 V${r.skill_version||"?"}`,
      isHead:r.skill===x.id,checkStatus:r.check_pass_status,date:r.date,sourceType:"v3",
    }));
    const hostSupported=(b.checks||[]).every(c=>["log","missing_summary","zero_variance_guard","xtreg","table"].includes(c));
    cards.push({
      streamKey:"skill:"+x.stream, id:x.id, category:"skill", sdk:"Skill",
      name:b.name, version:b.version||`V${x.version}`, streamVersion:x.version,
      enabled:active, removed:false,
      summary:b.description||b.guidance||b.knowledge?.slice(0,120)||"声明式工作流与检查规则",
      source:b.source, author:b.author, license:b.license, project:b.project||"SPEC-01",
      permissions:b.permissions||["guidance.read"],
      dependencies:b.checks?.length?[`声明检查: ${b.checks.join("、")}`]:["纯文本工作流"],
      checks:b.checks||[], rules:b.rules||[],
      hostSupported,
      depAvailable:true, depText:hostSupported?"工作流规则就绪 · 宿主已支持对应检查":"仅文本指导 · 含宿主未覆盖检查项",
      headRuns, allRuns, statsKnown:true,
      restriction:"仅向研究提供指导规则与宿主受控检查声明，禁止执行拓展文本中的任何代码或导入钩子。",
      raw:b, prior, x, kind:"v3-skill",
      isPilotSkill:isUpstreamSkill(b),
    });
  }

  for(const x of pluginHeads){
    const b=x.body, m=b.manifest;
    const active=b.enabled!==false;
    const prior=data.plugins.filter(y=>y.stream===x.stream&&y.id!==x.id);
    const allIds=[x,...prior].map(y=>y.id);
    const probeInfo=envData?.plugins?.[x.id]||b.probe;
    const depOk=probeInfo?probeInfo.status==="ready":m.engine==="Python"&&envData?.builtins?.Python?.status==="ready";
    const headRuns=v3Runs.filter(r=>(r.tools||[]).includes(x.id));
    const allRuns=v3Runs.filter(r=>(r.tools||[]).some(t=>allIds.includes(t))).map(r=>{
      const ref=(r.plugin_refs||[]).find(pr=>allIds.includes(pr.id));
      return {
        id:r.id,goal:r.goal,phase:r.phase,phaseLabel:runPhases[r.phase]||r.phase,
        usedVersion:ref?.manifest_version?`${ref.manifest_version} (V${ref.version})`:`记录 V${ref?.version||"?"}`,
        isHead:(r.tools||[]).includes(x.id),checkStatus:r.check_pass_status,date:r.date,sourceType:"v3",
      };
    });
    cards.push({
      streamKey:"plugin:"+x.stream, id:x.id, category:"compute", sdk:"SDK 3",
      name:m.name, version:m.version||`V${x.version}`, streamVersion:x.version,
      enabled:active, removed:false,
      summary:m.description||(m.kind==="runtime"?`仓外独立运行引擎 (${m.engine})`:`隔离 Python 计算适配器 (${m.engine})`),
      source:`${m.engine} · ${m.kind==="runtime"?"独立运行提供者":"Python 沙箱适配器"}`,
      author:m.author||"本地扩展清单", license:m.license||"本地受限执行",
      project:"计量研究 (V3)", engine:m.engine,
      permissions:m.permissions, dependencies:m.dependencies,
      checks:m.capabilities||[], rules:[],
      depAvailable:!!depOk,
      depText:probeInfo?.status==="ready"?`可用 · ${probeInfo.probe_output||probeInfo.binary_sha256?.slice(0,12)||"已就绪"}`:probeInfo?.error?`不可用 · ${probeInfo.error}`:"待探测或就绪",
      headRuns, allRuns, statsKnown:true,
      restriction:"运行于 Windows AppContainer 沙箱，仅读取授权投影并产出受控 JSON。",
      raw:b, prior, x, kind:"v3-plugin",
    });
  }

  for(const item of (home?.plugins||[])){
    const {manifest:m,enabled,removed,expected}=item;
    const isVerifier=m.tool==="prove";
    const leanReady=envData?.builtins?.Lean?.status==="ready";
    const v3LeanRuns=isVerifier?v3Runs.filter(r=>(r.addon_refs||[]).includes(m.id)).map(r=>({
      id:r.id,goal:r.goal,phase:r.phase,phaseLabel:runPhases[r.phase]||r.phase,
      usedVersion:m.version,isHead:true,checkStatus:r.proof_theorem||null,date:r.date,sourceType:"v3",
    })):[];
    const v2Known=v2Runs!==null;
    const v2Matched=v2Known?v2Runs.filter(r=>(r.plugins||[]).includes(m.id)).map(r=>({
      id:r.id,goal:r.goal,phase:r.phase,phaseLabel:v2Phases[r.phase]||r.phase,
      usedVersion:r.addon_versions?.[m.id]||m.version,isHead:(r.addon_versions?.[m.id]||m.version)===m.version,
      checkStatus:null,date:r.date,sourceType:"v2",
    })):[];
    const allRuns=[...v3LeanRuns,...v2Matched];
    const headRuns=allRuns.filter(r=>r.isHead);
    const addonVersions=addonHist[m.id]||[];
    cards.push({
      streamKey:"v2:"+m.id, id:m.id, category:isVerifier?"verifier":"compute", sdk:isVerifier?"内置 · SDK 2":"SDK 2",
      name:m.name, version:m.version, streamVersion:null,
      enabled:enabled&&!removed, removed:!!removed,
      summary:isVerifier?"经济学有限菜单与残差最小二乘形式证明内核":`列统计运算（${Array.isArray(m.tool)?m.tool.join(" → "):m.tool}），视图 ${m.view}`,
      source:isVerifier?"内置 Lean 4 验证器":"本地 SDK 2 清单",
      author:isVerifier?"Argoism 内置":"本地导入", license:isVerifier?"Apache-2.0 (Lean 4.19.0)":"仅本地只读分数统计",
      project:isVerifier?"决策与计量研究":"决策与列统计",
      permissions:m.permissions,
      dependencies:Object.entries(m.dependencies).map(([k,v])=>`${k} ${v}`),
      checks:m.tool?[String(m.tool)]:[], rules:[],
      depAvailable:isVerifier?(envData?leanReady:true):true,
      depText:isVerifier?(envData?(leanReady?`就绪 · ${envData.builtins.Lean.version}`:"不可用"):"内置 Lean 4.19.0"):"就绪（内置解释器）",
      headRuns, allRuns, statsKnown:isVerifier?true:v2Known,
      addonVersions,
      restriction:isVerifier?"内置形式验证内核：不可卸载，可停用/启用或实地探测。":"声明式逆波兰列统计插件：卸载或停用后新研究不再可用，已有记录不变。",
      raw:m, expected, item, kind:"v2", isVerifier,
    });
  }

  const counts={
    all:cards.length,
    skill:cards.filter(c=>c.category==="skill").length,
    compute:cards.filter(c=>c.category==="compute").length,
    verifier:cards.filter(c=>c.category==="verifier").length,
  };

  const visible=cards.filter(c=>{
    if(filter!=="all"&&c.category!==filter)return false;
    if(!q.trim())return true;
    const hay=[c.name,c.summary,c.source,c.author,c.project,c.sdk,c.id].join(" ").toLowerCase();
    return hay.includes(q.trim().toLowerCase());
  });

  const activeCard=visible.find(c=>c.streamKey===selectedKey)||cards.find(c=>c.streamKey===selectedKey&&filter==="all"&&!q.trim())||visible[0]||null;

  const builtinStrip=[
    {id:"Stata",label:"Stata",info:envData?.builtins?.Stata},
    {id:"Python",label:"Python 科学栈",info:envData?.builtins?.Python},
    {id:"Lean",label:"Lean 4 证明",info:envData?.builtins?.Lean},
  ];
  const envAlerts=builtinStrip.filter(b=>b.info&&b.info.status!=="ready");

  function openConfirm({kind,title,message,targetVersion,onConfirm}){
    setConfirmOp({kind,title,message,targetVersion,onConfirm});
  }

  function renderStructuredChanges(sd,diffArr){
    if(!sd&&!diffArr?.length)return <p className="v3-meta">未发现结构化配置差异。</p>;
    return <>
      {sd&&<ul className="v3-delta-list">
        <li><b>版本变更</b>：{sd.from_version||"无"} → {sd.to_version||"无"}</li>
        {sd.checks_added?.length>0&&<li><b>新增检查项</b>：{sd.checks_added.join("、")}</li>}
        {sd.checks_removed?.length>0&&<li><b>移除检查项</b>：{sd.checks_removed.join("、")}</li>}
        {sd.rules_added?.length>0&&<li><b>新增核验规则</b>：{sd.rules_added.map(r=>r.title).join("、")}</li>}
        {sd.rules_removed?.length>0&&<li><b>移除核验规则</b>：{sd.rules_removed.map(r=>r.title).join("、")}</li>}
        {sd.rules_changed?.length>0&&<li><b>调整核验规则</b>：{sd.rules_changed.map(r=>r.title).join("、")}</li>}
        {sd.deps_added?.length>0&&<li><b>新增运行依赖</b>：{sd.deps_added.join("、")}</li>}
        {sd.deps_removed?.length>0&&<li><b>移除运行依赖</b>：{sd.deps_removed.join("、")}</li>}
      </ul>}
      {diffArr?.filter(d=>!["version","checks","rules","dependencies","permissions"].includes(d.field)).length>0&&(
        <ul className="v3-delta-list">
          {diffArr.filter(d=>!["version","checks","rules","dependencies","permissions"].includes(d.field)).map(d=>(
            <li key={d.field}><b>{d.label}</b>：{d.summary}</li>
          ))}
        </ul>
      )}
    </>;
  }

  return <div className="v3-ext">
    {/* 1. Compact Header with Focused Primary CTA */}
    <header className="v3-header">
      <div className="v3-header-title">
        <h1>扩展中心</h1>
      </div>
      <div className="v3-header-actions">
        {!hasUpstreamSkill&&<button className={preview||patch?"":"primary"} disabled={busy} onClick={()=>sendV3({action:"install"},"已导入固定版 Stata for Economists")}>导入 Stata for Economists</button>}
        <label ref={fileBtnRef} className={`v3-file-btn ${preview||patch||cards.length?"is-secondary":""}`}>
          <input ref={fileRef} type="file" accept=".json,.md,.txt" aria-label="安装本地扩展文件" onChange={onPickFile}/>
          <span>{previewBusy?"解析中…":selectedName?`重选（${selectedName}）`:"安装扩展"}</span>
        </label>
        <button disabled={busy||probeBusy} onClick={()=>probeEnv({})}>{probeBusy?"探测中…":"探测环境"}</button>
        <button aria-expanded={showExamples} onClick={()=>setShowExamples(v=>!v)}>格式示例</button>
      </div>
    </header>

    {/* 2. Single-Row Compressed Environment Readiness Strip */}
    <section className="v3-env-strip" aria-label="运行环境状态">
      <div className="v3-env-pills">
        <span className="v3-meta" style={{margin:0,fontWeight:600}}>运行环境：</span>
        {builtinStrip.map(b=>{
          const ok=b.info?.status==="ready";
          const err=Boolean(b.info&&!ok);
          return <span key={b.id} className="v3-env-chip">
            <span className={`v3-dot ${ok?"ok":err?"err":""}`} aria-hidden="true"/>
            <span>{b.label}</span>
            <span className={`v3-pill ${ok?"v3-pill-ok":err?"v3-pill-danger":"v3-pill-neutral"}`}>
              {ok?(b.info.version||"就绪"):err?"异常":"待探测"}
            </span>
          </span>;
        })}
      </div>
      <button type="button" onClick={()=>setEnvOpen(v=>!v)} aria-expanded={envOpen}>
        {envOpen?"收起详情":"环境详情"}
      </button>
    </section>

    {envAlerts.map(a=><div key={a.id} role="alert" className="v3-env-alert">
      <span><strong>{a.label} 异常</strong>：{a.info?.error||"未能完成探测"}</span>
      <button disabled={busy||probeBusy} onClick={()=>probeEnv({})}>重新探测</button>
    </div>)}

    {envOpen&&<div className="v3-env-details">
      {builtinStrip.map(b=><div key={b.id}>
        <strong>{b.label}</strong>
        <p className="v3-meta">{b.info?`${b.info.version||b.info.theorem||""}`:"尚未实测探测，点击「探测运行环境」获取指纹"}</p>
        {b.info?.binary_sha256&&<p className="v3-meta">二进制摘要：<code>{b.info.binary_sha256.slice(0,16)}</code></p>}
        {b.info?.source_sha256&&<p className="v3-meta">定理源摘要：<code>{b.info.source_sha256.slice(0,16)}</code></p>}
        {b.info?.isolation&&<p className="v3-meta">隔离边界：{b.info.isolation}</p>}
      </div>)}
    </div>}

    {/* Live Feedback Region */}
    {feedback&&<div role="status" aria-live="polite" className={`v3-feedback ${feedback.err?"is-error":""}`}>
      <span>{feedback.text}</span>
      <button type="button" onClick={()=>setFeedback(null)}>关闭</button>
    </div>}

    {/* Optional Collapsible Format & Sample Drawer */}
    {showExamples&&<section className="v3-guide-box" aria-label="扩展格式说明与手动导入">
      <div className="hd-bar" style={{justifyContent:"space-between"}}>
        <strong>支持的本地声明式扩展包与样例路径</strong>
        <button type="button" onClick={()=>setShowExamples(false)}>收起</button>
      </div>
      <ul>
        <li><b>本地研究工作流 (Skill)</b>：<code>product/examples/extensions/local-panel-skill-v1.json</code>（1.0 安装）与 <code>v2.json</code>（1.1 升级，新增 <code>zero_variance_guard</code>）</li>
        <li><b>SDK 3 Python 计算插件</b>：<code>product/examples/extensions/python-summary-plugin-v1.json</code> 与 <code>v2.json</code></li>
        <li><b>SDK 2 声明式插件</b>：仅允许逆波兰列统计，沙箱只读 <code>scores.read</code></li>
        <li><b>原始 SKILL.md 文件</b>：出于安全边界禁止直接导入执行钩子；示例 <code>unsupported-skill.md</code> 会被安全拦截并提示原因</li>
      </ul>
      <details className="v3-advanced">
        <summary>备用：手工粘贴 JSON 清单预览安装</summary>
        <textarea value={manualText} onChange={e=>setManualText(e.target.value)} placeholder="粘贴 JSON 清单"/>
        <div className="hd-bar">
          <button disabled={previewBusy||!manualText.trim()} onClick={()=>requestPreview("manual.json",manualText)}>解析文本并预览</button>
        </div>
      </details>
    </section>}

    {/* 3. On-Demand Preview / Update Diff Panel (Confirm & Cancel placed top-right for above-the-fold visibility) */}
    {preview&&<section className={`v3-preview-card ${preview.valid?"is-valid":"is-invalid"}`} aria-label="扩展安装或更新预览">
      <div className="v3-preview-top">
        <div>
          <span className={`v3-pill ${preview.valid?(preview.update_target?"v3-pill-warn":"v3-pill-ok"):"v3-pill-danger"}`}>
            {preview.valid?(preview.update_target?`版本更新 · ${preview.update_target.version} → ${preview.preview.version}`:"准备安装新扩展"):"清单未通过安全或格式校验"}
          </span>
          <h2 ref={previewHeadingRef} tabIndex={-1}>
            {preview.valid?`${preview.preview.name} · V${preview.preview.version} (${preview.sdk})`:`无法加载 ${preview.filename||"扩展文件"}`}
          </h2>
        </div>
        <div className="hd-bar" style={{margin:0}}>
          {preview.valid&&<button className="primary" disabled={busy||previewBusy} onClick={confirmImport}>
            {previewBusy?"提交中…":preview.update_target?"确认更新":"确认安装"}
          </button>}
          <button disabled={previewBusy} onClick={()=>closePreview(true)}>取消</button>
        </div>
      </div>

      {!preview.valid?<div style={{marginTop:10}}>
        <p style={{margin:"4px 0",fontSize:".86rem",color:"#9F1F2B"}}>{preview.error}</p>
        <p className="v3-meta">文件未写入工作区。请选择合规 <code>.json</code> 清单。</p>
      </div>:<>
        <p className="v3-meta" style={{marginTop:8}}>{preview.preview.summary}</p>
        <div className="v3-preview-cols">
          <div className="v3-delta-card">
            <h3>{preview.update_target?"变更与影响":"检查与范围"}</h3>
            {preview.update_target?<>
              {renderStructuredChanges(preview.update_target.structured_diff,preview.update_target.summary)}
              <p className="v3-impact-line">{renderImpactText(preview.update_target.impact)}</p>
            </>:<>
              <ul className="v3-delta-list">
                <li><b>项目</b>：{preview.preview.project}</li>
                <li><b>依赖</b>：{preview.preview.dependency_status}</li>
                {preview.preview.dependencies?.length>0&&<li><b>能力</b>：{preview.preview.dependencies.join("；")}</li>}
              </ul>
              <p className="v3-impact-line">{preview.preview.hooks_policy}</p>
            </>}
          </div>
          <div className="v3-delta-card">
            <h3>权限与边界</h3>
            {preview.update_target?.structured_diff?.perm_added?.length>0&&<div style={{marginBottom:6}}>
              <small style={{display:"block",color:"#8A4608",marginBottom:4}}>新增权限：</small>
              {preview.update_target.structured_diff.perm_added.map(p=><span key={p} className="v3-perm-warn">+ {p}</span>)}
            </div>}
            <p style={{margin:"4px 0",fontSize:".81rem"}}>{describePerms(preview.preview.permissions)}</p>
            <p className="v3-meta" style={{marginTop:6}}>权限：<code>{(preview.preview.permissions||[]).join(", ")||"无"}</code> · {preview.preview.author}</p>
          </div>
        </div>
        <details className="v3-advanced">
          <summary>差异详情</summary>
          <p className="v3-meta">来源：<code>{preview.preview.source}</code></p>
          {preview.update_target?.diff&&<pre>{preview.update_target.diff}</pre>}
          {!preview.update_target&&preview.raw&&<pre>{show(preview.raw)}</pre>}
        </details>
      </>}
    </section>}

    {/* Upstream Stata for Economists Update Preview */}
    {patch&&<section className="v3-preview-card is-valid" aria-label="上游 Stata 工作流更新预览">
      <div className="v3-preview-top">
        <div>
          <span className="v3-pill v3-pill-info">工作流更新</span>
          <h2 ref={patchHeadingRef} tabIndex={-1}>
            Stata for Economists · {patch.old_version||"当前"} → {patch.new_version||"最新"}
          </h2>
        </div>
        <div className="hd-bar" style={{margin:0}}>
          <button className="primary" disabled={busy||!patch.summary.length}
            onClick={()=>sendV3({action:"update",id:patch.id,expected:patch.expected,expected_version:patch.expected_version},"已写入上游新版本")}>
            {patch.summary.length?"确认更新":"已是最新"}
          </button>
          <button onClick={()=>setPatch(null)}>关闭</button>
        </div>
      </div>
      <div className="v3-preview-cols">
        <div className="v3-delta-card">
          <h3>变更明细</h3>
          {patch.summary.length?renderStructuredChanges(patch.structured_diff,patch.summary):<p className="v3-meta">与当前版本一致。</p>}
          <p className="v3-impact-line">{renderImpactText(patch.impact)}</p>
        </div>
        <div className="v3-delta-card">
          <h3>更新边界</h3>
          <p style={{margin:"4px 0",fontSize:".81rem"}}>仅影响后续研究，历史已冻结记录保持不变。</p>
        </div>
      </div>
      {patch.diff&&<details className="v3-advanced"><summary>diff 详情</summary><pre>{patch.diff}</pre></details>}
    </section>}

    {/* 4. Filter Bar & Responsive Master-Detail Catalog */}
    <div className="v3-toolbar">
      <div className="v3-pills" role="group" aria-label="按类型筛选扩展">
        {[["all","全部"],["skill","工作流"],["compute","计算插件"],["verifier","形式验证"]].map(([k,label])=>(
          <button key={k} type="button" aria-pressed={filter===k} onClick={()=>setFilter(k)}>
            {label} ({counts[k]})
          </button>
        ))}
      </div>
      <input type="search" aria-label="搜索扩展名称、用途或标识" placeholder="搜索扩展名称、用途或项目…" value={q} onChange={e=>setQ(e.target.value)}/>
    </div>

    {visible.length===0?<div className="v3-empty">
      <p style={{margin:"0 0 10px"}}>{cards.length===0?"暂无扩展，可安装或导入工作流。":"没有匹配当前筛选条件的扩展。"}</p>
      {q&&<button onClick={()=>{setQ("");setFilter("all");}}>重置筛选条件</button>}
    </div>:<div className="v3-master-detail">
      {/* Master List */}
      <div className="v3-master-list" role="region" aria-label="已安装扩展列表">
        {visible.map(card=>{
          const selected=activeCard?.streamKey===card.streamKey;
          return <button key={card.streamKey} type="button" className="v3-item-row" aria-pressed={selected}
            onClick={()=>{setSelectedKey(card.streamKey);setConfirmOp(null);}}>
            <div className="v3-item-top">
              <span className="v3-item-title">{card.name}</span>
              <span className="v3-item-ver">{card.version}</span>
            </div>
            <div className="v3-item-sub">
              <span className="v3-pill v3-pill-info">{card.sdk}</span>
              {(card.removed||!card.enabled)&&<span>{card.removed?"已卸载":"已停用"}</span>}
              <span className="v3-meta" style={{margin:0}}>
                {card.statsKnown?`关联 ${card.allRuns.length} 次`:"关联未知"}
              </span>
            </div>
            <div className="v3-item-desc">{card.summary}</div>
          </button>;
        })}
      </div>

      {/* Detail Inspector */}
      {activeCard&&<section className="v3-detail-pane" aria-label={`${activeCard.name} 详情`}>
        <div className="v3-detail-head">
          <div className="v3-detail-title">
            <div className="hd-bar" style={{margin:"0 0 6px"}}>
              <span className="v3-pill v3-pill-info">{activeCard.sdk}</span>
              <span className="v3-pill v3-pill-neutral">{activeCard.version}</span>
              {activeCard.removed?<span className="v3-pill v3-pill-danger">已卸载</span>
                :<span className={`v3-pill ${activeCard.enabled?"v3-pill-ok":"v3-pill-neutral"}`}>{activeCard.enabled?"已启用":"已停用"}</span>}
              {activeCard.kind!=="v2"&&!activeCard.depAvailable&&<span className="v3-pill v3-pill-danger">依赖未就绪</span>}
            </div>
            <h2>{activeCard.name}</h2>
            <p className="v3-subtitle">{activeCard.summary}</p>
          </div>
          <div className="v3-detail-actions">
            {activeCard.kind==="v3-skill"&&activeCard.enabled&&v3Bridge&&(
              <button className="primary" disabled={busy} onClick={()=>v3Bridge.useSkillInResearch({
                skillId:activeCard.id,skillName:activeCard.name,skillVersion:activeCard.version,
                project:activeCard.project,isPilot:activeCard.isPilotSkill,
              })}>用于新研究</button>
            )}
            {activeCard.kind==="v3-skill"&&isUpstreamSkill(activeCard.raw)&&activeCard.enabled&&(
              <button disabled={busy} onClick={()=>notifyAct(async()=>{
                const info=await api("/research-v3/update/"+activeCard.id);
                setPatch({...info,id:activeCard.id});
                setPreview(null);
                requestAnimationFrame(()=>patchHeadingRef.current?.focus());
              })}>检查更新</button>
            )}
            {activeCard.kind==="v3-plugin"&&(
              <button disabled={busy} onClick={()=>probeEnv({id:activeCard.id})}>探测环境</button>
            )}
            {activeCard.kind==="v2"&&activeCard.isVerifier&&(
              <button disabled={busy} onClick={()=>probeEnv({})}>探测证明内核</button>
            )}
            {activeCard.kind!=="v2"&&(
              <button disabled={busy} onClick={()=>sendV3({action:"toggle",id:activeCard.id},
                activeCard.enabled?`已停用 ${activeCard.name}`:`已启用 ${activeCard.name}`)}>
                {activeCard.enabled?"停用":"启用"}
              </button>
            )}
            {activeCard.kind==="v2"&&!activeCard.removed&&(
              <button disabled={busy} onClick={()=>sendV2({
                action:activeCard.enabled?"disable":"enable",id:activeCard.id,expected:activeCard.expected,
              },activeCard.enabled?`已停用 ${activeCard.name}`:`已启用 ${activeCard.name}`)}>
                {activeCard.enabled?"停用":"启用"}
              </button>
            )}
            {activeCard.kind==="v2"&&!activeCard.isVerifier&&!activeCard.removed&&(
              <button disabled={busy} onClick={()=>openConfirm({
                kind:"uninstall",
                title:`卸载 ${activeCard.name}`,
                targetVersion:activeCard.version,
                message:`确认卸载「${activeCard.name}」（当前版本 ${activeCard.version}）？卸载后新研究不可选用此插件，但历史研究记录保留完整不可变引用。`,
                onConfirm:()=>sendV2({action:"remove",id:activeCard.id,expected:activeCard.expected},`已卸载 ${activeCard.name}`),
              })}>卸载</button>
            )}
          </div>
        </div>

        {/* Inline Confirmation Panel (requires item name & target version confirmation, never browser confirm) */}
        {confirmOp&&<div role="alertdialog" aria-label="确认操作" className={`v3-inline-confirm ${confirmOp.kind==="rollback"?"is-rollback":""}`}>
          <p><strong>{confirmOp.title}</strong> · {confirmOp.message}</p>
          <div className="hd-bar" style={{margin:0}}>
            <button className="primary" disabled={busy} onClick={confirmOp.onConfirm}>
              {confirmOp.kind==="rollback"?`确认回退至 ${confirmOp.targetVersion}`:"确认卸载"}
            </button>
            <button disabled={busy} onClick={()=>setConfirmOp(null)}>取消</button>
          </div>
        </div>}

        {/* Inspector Sub-Tabs */}
        <div className="v3-subtabs" role="tablist" aria-label="扩展详细信息分页">
          {[["overview","概览"],["checks","检查与权限"],["runs",`关联研究 (${activeCard.statsKnown?activeCard.allRuns.length:"未知"})`],["history","版本历史"]].map(([tk,label])=>(
            <button key={tk} type="button" role="tab" aria-selected={detailTab===tk} onClick={()=>setDetailTab(tk)}>{label}</button>
          ))}
        </div>

        {detailTab==="overview"&&<div>
          <div className="v3-kv-grid">
            <div><small>适用项目</small><p>{activeCard.project}</p></div>
            <div><small>状态</small><p>{activeCard.depText}</p></div>
            <div><small>来源</small><details><summary>{activeCard.author} · {String(activeCard.source||"本地").replace(/^https?:\/\//,"").split("/")[0].slice(0,36)}</summary><p>{activeCard.source}</p></details></div>
            <div><small>许可</small><p>{activeCard.license}</p></div>
          </div>
          {activeCard.kind==="v3-skill"&&<div className="v3-guide-box">
            <strong>工作流说明</strong>
            <p className="v3-meta" style={{marginTop:4}}>{activeCard.raw.guidance||activeCard.summary}</p>
            <p className="v3-restricted-note">{activeCard.restriction}</p>
          </div>}
          {activeCard.kind!=="v3-skill"&&<p className="v3-restricted-note">{activeCard.restriction}</p>}
        </div>}

        {detailTab==="checks"&&<div>
          <div style={{marginBottom:12}}>
            <strong style={{fontSize:".86rem"}}>权限声明（最小只读隔离）</strong>
            <p className="v3-meta" style={{marginTop:4}}>{describePerms(activeCard.permissions)}</p>
            <p className="v3-meta">原始权限标识：<code>{(activeCard.permissions||[]).join(", ")||"无"}</code></p>
          </div>
          <div style={{marginBottom:12}}>
            <strong style={{fontSize:".86rem"}}>{activeCard.kind==="v3-skill"?"声明检查项与宿主实际核验":"能力与运行依赖"}</strong>
            {activeCard.checks?.length>0?<ul className="v3-delta-list">
              {activeCard.checks.map(chk=><li key={chk}>
                <code>{chk}</code> · {CHECK_PLAIN[chk]||"未在宿主内置规则集注册（运行时将标为「仅人工核对 / 规则未覆盖」）"}
              </li>)}
            </ul>:<p className="v3-meta">依赖配置：{Array.isArray(activeCard.dependencies)?activeCard.dependencies.join("、"):show(activeCard.dependencies)}</p>}
          </div>
          {activeCard.rules?.length>0&&<div>
            <strong style={{fontSize:".86rem"}}>附带研究规则</strong>
            <ul className="v3-delta-list">
              {activeCard.rules.map(r=><li key={r.id}><strong>{r.title}</strong>：<span>{r.summary}</span></li>)}
            </ul>
          </div>}
        </div>}

        {detailTab==="runs"&&<div>
          <div className="v3-guide-box" style={{marginTop:0,marginBottom:12}}>
            <strong>研究关联摘要（精确匹配冻结记录引用）</strong>
            <div className="v3-kv-grid" style={{marginBottom:0}}>
              <div>
                <small>当前激活版本 ({activeCard.version})</small>
                <p>{activeCard.statsKnown?`${activeCard.headRuns.length} 次直接基于当前版本运行`:"暂无统计（工作区数据未就绪）"}</p>
              </div>
              <div>
                <small>全历史流关联轨迹（含已停用 / 旧版本冻结运行）</small>
                <p>{activeCard.statsKnown?`${activeCard.allRuns.length} 次关联历史研究`:"暂无法读取完整关联"}</p>
              </div>
            </div>
          </div>
          {!activeCard.statsKnown?<p className="v3-meta">暂无法读取关联运行统计，请刷新工作区或稍后重试。</p>
            :activeCard.allRuns.length===0?<p className="v3-meta">尚无研究记录绑定过此扩展的任意历史版本。</p>
            :<table>
              <thead><tr><th>研究目标</th><th>冻结使用版本</th><th>运行阶段</th><th>检查/核验状态</th><th>操作</th></tr></thead>
              <tbody>{activeCard.allRuns.map(r=><tr key={r.id}>
                <td>{r.goal} <small className="v3-meta" style={{display:"inline"}}>({r.id.slice(0,8)})</small></td>
                <td>{r.usedVersion}{!r.isHead&&<span className="v3-pill v3-pill-neutral" style={{marginLeft:6}}>历史冻结版</span>}</td>
                <td>{r.phaseLabel}</td>
                <td>{r.checkStatus||"—"}</td>
                <td>{v3Bridge&&<button onClick={()=>v3Bridge.openRunInResearch(r.id,r.sourceType)}>打开研究记录</button>}</td>
              </tr>)}</tbody>
            </table>}
        </div>}

        {detailTab==="history"&&<div>
          {activeCard.kind==="v2"?(
            activeCard.addonVersions?.length>0?<>
              <p className="v3-meta">SDK 2 · 回退不影响历史研究锁定版本</p>
              {activeCard.addonVersions.slice().reverse().map((v,idx)=>{
                const isCur=idx===0;
                const verLabel=v.manifest?.version||`V${v.version}`;
                return <div key={v.id} className="v3-history-box">
                  <div className="hd-bar" style={{justifyContent:"space-between",margin:0}}>
                    <span><strong>{verLabel}</strong> · {v.removed?"已卸载":v.enabled?"启用":"停用"} · {new Date(v.date).toLocaleString()}</span>
                    {!isCur&&!activeCard.isVerifier&&<button disabled={busy} onClick={()=>openConfirm({
                      kind:"rollback",title:`回退 ${activeCard.name}`,targetVersion:verLabel,
                      message:`确认将「${activeCard.name}」从 ${activeCard.version} 回退到 ${verLabel}？已有研究保持原锁定版本。`,
                      onConfirm:()=>sendV2({action:"rollback",id:activeCard.id,expected:activeCard.expected},`已回退 ${activeCard.name}`),
                    })}>回退到此版本</button>}
                    {isCur&&<span className="v3-pill v3-pill-ok">当前版本</span>}
                  </div>
                </div>;
              })}
            </>:<p className="v3-meta">内置版本 {activeCard.version}（无更早历史修订记录）。</p>
          ):<>
            <div className="v3-history-box" style={{marginTop:0}}>
              <div className="hd-bar" style={{justifyContent:"space-between",margin:0}}>
                <span><strong>当前版本：V{activeCard.streamVersion} ({activeCard.version})</strong> · {activeCard.enabled?"已启用":"已停用"}</span>
                <span className="v3-pill v3-pill-ok">当前版本</span>
              </div>
            </div>
            {activeCard.prior?.length===0?<p className="v3-meta" style={{marginTop:8}}>尚无更早的修订或更新版本。</p>
              :activeCard.prior.slice().reverse().map(y=>{
                const yb=y.body.manifest||y.body;
                const cb=activeCard.raw.manifest||activeCard.raw;
                const targetVer=yb.version||`V${y.version}`;
                return <div key={y.id} className="v3-history-box">
                  <div className="hd-bar" style={{justifyContent:"space-between",margin:0}}>
                    <span><strong>历史只读：V{y.version} ({targetVer})</strong> · {new Date(y.created_at).toLocaleString()}</span>
                    <button disabled={busy} onClick={()=>openConfirm({
                      kind:"rollback",
                      title:`回退 ${activeCard.name}`,
                      targetVersion:`V${y.version} (${targetVer})`,
                      message:`确认将「${activeCard.name}」从 ${activeCard.version} 回退到 V${y.version} (${targetVer})？回退后，旧版运行记录保持原样，历史版本不受影响。`,
                      onConfirm:()=>sendV3({action:"rollback",id:activeCard.id,version:y.id},`已回退 ${activeCard.name} 至 ${targetVer}`),
                    })}>回退到此版本</button>
                  </div>
                  <details style={{marginTop:6}}>
                    <summary>查看与当前版本差异</summary>
                    <pre>{versionDiffText(yb,cb)}</pre>
                  </details>
                </div>;
              })}
          </>}
        </div>}
      </section>}
    </div>}
  </div>;
}
