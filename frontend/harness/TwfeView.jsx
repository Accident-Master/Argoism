import React,{useState} from "react";
import {Graph,Timeline,states} from "./Graph.jsx";

export const TWFE_CAPABILITY="asset_twfe.v1";
const MODEL_ROLES=["ln数字化转型","size","lage","cflow","qycs","dual","employ","bods","idr","MARKET"];
const REQUIRED_ROLES=["entity","time","outcome",...MODEL_ROLES];
const METRIC_LABELS={b:"系数",se:"聚类 SE",p:"双侧 p",lower:"95% 下限",upper:"95% 上限"};

const roleTitle=r=>({entity:"企业键",time:"年份键",outcome:"因变量 · TFP_LP","ln数字化转型":"核心项 · ln数字化转型"}[r]||r);
const fmtNum=(v,d=4)=>{
  if(v==null||!Number.isFinite(Number(v)))return "—";
  const n=Number(v);
  if(Math.abs(n)>=1000||(Math.abs(n)>0&&Math.abs(n)<1e-4))return n.toExponential(3);
  return Number(n.toFixed(d)).toString();
};
const fmtExact=v=>{
  if(v==null||!Number.isFinite(Number(v)))return "—";
  return Number(v).toPrecision(7);
};
const fmtFilter=f=>f?.operator==="between"&&Array.isArray(f.value)&&f.value.length===2?`${f.field} ${f.value[0]}–${f.value[1]}`:`${f?.field||""} ${f?.operator||""} ${JSON.stringify(f?.value)}`.trim();
const fmtKeyFilters=fs=>fs?.length?fs.map(fmtFilter).join("、"):"";

function TwfeCoefChart({items,core,mapping,primaryEngine}){
  const [showAll,setShowAll]=useState(false);
  const [active,setActive]=useState(null);
  const srcKey=primaryEngine==="Stata"?"stata":(primaryEngine?"stata":"python");
  const rows=[];
  const roles=showAll?MODEL_ROLES:[MODEL_ROLES[0]];
  for(const role of roles){
    const byM={};
    for(const it of (items||[])){
      if(it.variable===role)byM[it.metric]=it[srcKey];
    }
    if(byM.b==null||byM.lower==null||byM.upper==null)continue;
    rows.push({
      role,
      label:role===MODEL_ROLES[0]?(mapping?.[role]&&mapping[role]!==role?`${mapping[role]} (核心)`:role):(mapping?.[role]&&mapping[role]!==role?mapping[role]:role),
      b:Number(byM.b),se:Number(byM.se),p:Number(byM.p),lo:Number(byM.lower),hi:Number(byM.upper),
      isCore:role===MODEL_ROLES[0],
    });
  }
  if(!rows.length)return null;
  const xs=rows.flatMap(r=>[r.lo,r.hi,0]);
  const rawMin=Math.min(...xs),rawMax=Math.max(...xs);
  const pad=Math.max(1e-6,(rawMax-rawMin)*0.12);
  const minX=rawMin-pad,maxX=rawMax+pad;
  const W=680,left=168,right=24,top=18,rowH=34,bottom=34;
  const H=top+rows.length*rowH+bottom;
  const sx=v=>left+((v-minX)/(maxX-minX))*(W-left-right);
  const zeroX=sx(0);
  const ticks=[minX,0,maxX].filter((v,i,arr)=>i===0||Math.abs(v-arr[i-1])>(maxX-minX)*0.08);
  const focusRow=rows.find(r=>r.role===active)||rows[0];

  return <div className="tw-chart-card">
    <div className="tw-chart-head">
      <strong>系数与 95% 置信区间（{primaryEngine==="Stata"?"Stata 主估计":"历史记录"}）</strong>
      <div className="v3-pills" role="group" aria-label="系数图显示范围">
        <button type="button" aria-pressed={!showAll} onClick={()=>setShowAll(false)}>核心项</button>
        <button type="button" aria-pressed={showAll} onClick={()=>setShowAll(true)}>含 9 项控制</button>
      </div>
    </div>
    <svg className="tw-svg" viewBox={`0 0 ${W} ${H}`} role="img" aria-label="双向固定效应系数与95%置信区间图">
      <line x1={zeroX} y1={top-6} x2={zeroX} y2={H-bottom+4} stroke="#9AA1AF" strokeDasharray="4 3" strokeWidth="1.2"/>
      {ticks.map((t,i)=><g key={i}>
        <line x1={sx(t)} y1={H-bottom+4} x2={sx(t)} y2={H-bottom+9} stroke="#CFD6E4"/>
        <text x={sx(t)} y={H-bottom+22} textAnchor="middle" className="tw-tick">{fmtNum(t,3)}</text>
      </g>)}
      <line x1={left} y1={H-bottom+4} x2={W-right} y2={H-bottom+4} stroke="#E4E5E8"/>
      {rows.map((r,idx)=>{
        const y=top+idx*rowH+rowH/2;
        const x1=sx(r.lo),x2=sx(r.hi),xb=sx(r.b);
        const on=focusRow?.role===r.role;
        const stroke=r.isCore?"#48647c":"#4E5668";
        return <g key={r.role} className="tw-point" tabIndex={0} role="button"
          aria-label={`${r.label}: 系数 ${fmtExact(r.b)}, SE ${fmtExact(r.se)}, p ${fmtExact(r.p)}, 95%区间 [${fmtExact(r.lo)}, ${fmtExact(r.hi)}]`}
          onMouseEnter={()=>setActive(r.role)} onFocus={()=>setActive(r.role)}>
          {on&&<rect x={4} y={y-13} width={W-8} height={26} rx={6} fill="#F4F7FE"/>}
          <text x={left-12} y={y+4} textAnchor="end" className={r.isCore?"tw-label-core":"tw-label"}>{r.label}</text>
          <line x1={x1} y1={y} x2={x2} y2={y} stroke={stroke} strokeWidth={r.isCore?2.6:1.9}/>
          <line x1={x1} y1={y-5} x2={x1} y2={y+5} stroke={stroke} strokeWidth={1.6}/>
          <line x1={x2} y1={y-5} x2={x2} y2={y+5} stroke={stroke} strokeWidth={1.6}/>
          <circle cx={xb} cy={y} r={r.isCore?5.5:4.2} fill={stroke} stroke="#fff" strokeWidth={1.5}/>
        </g>;
      })}
    </svg>
    {focusRow&&<div className="tw-readout" aria-live="polite">
      <b>{focusRow.label}</b>
      <span>β {fmtExact(focusRow.b)}</span>
      <span>SE {fmtExact(focusRow.se)}</span>
      <span>p {fmtExact(focusRow.p)}</span>
      <span>95% [{fmtExact(focusRow.lo)}, {fmtExact(focusRow.hi)}]</span>
    </div>}
  </div>;
}

function TwfeSampleChart({rawRows,complete,rounds,finalN,finalG}){
  const total=Math.max(1,Number(rawRows||complete||finalN||1));
  const bars=[{label:"授权投影",n:rawRows??complete??finalN,loss:0,tone:"base"}];
  if(complete!=null){
    const miss=(rawRows!=null)?rawRows-complete:0;
    bars.push({label:"完整案例",n:complete,loss:miss,tone:"mid"});
  }
  let cur=complete??finalN??0;
  (rounds||[]).forEach((drop,i)=>{
    cur=Math.max(0,cur-drop);
    bars.push({label:`单例第${i+1}轮`,n:cur,loss:drop,tone:"drop"});
  });
  if(finalN!=null&&(!rounds?.length||cur!==finalN)){
    bars.push({label:`最终样本 (${finalG??"—"} 簇)`,n:finalN,loss:0,tone:"final"});
  }else if(bars.length){
    bars[bars.length-1].label=`最终样本 (${finalG??"—"} 簇)`;
    bars[bars.length-1].tone="final";
  }
  return <div className="tw-chart-card">
    <div className="tw-chart-head">
      <strong>样本流失</strong>
      <small className="v3-meta" style={{margin:0}}>缺失剔除后按企业与年份同步剔除单例</small>
    </div>
    <div className="tw-funnel-bars">
      {bars.map((b,i)=>{
        const pct=Math.max(2,Math.min(100,((b.n||0)/total)*100));
        return <div key={i} className="tw-bar-row">
          <span className="tw-bar-label">{b.label}</span>
          <div className="tw-bar-track"><div className={`tw-bar-fill is-${b.tone}`} style={{width:`${pct}%`}}/></div>
          <span className="tw-bar-num">{b.n??"—"}{b.loss>0?` (−${b.loss})`:""}</span>
        </div>;
      })}
    </div>
  </div>;
}

export function TwfeConfigSection({
  asset,twfeState,mapping,onMappingChange,methodRec,skillRec,preview,onPreview,onApprove,canPreview,busy,
}){
  const cols=asset?.columns||[];
  const tpl=twfeState?.data;
  const est=tpl?.sample_estimate;
  const mapValid=Boolean(tpl?.mapping_valid);
  const mapErr=tpl?.mapping_error;
  const alreadyAccepted=Boolean(tpl?.already_accepted);
  const skillOk=Boolean(skillRec&&skillRec.body.pinned);
  const [mapOpen,setMapOpen]=useState(false);
  const forceMapOpen=Boolean(tpl&&!mapValid);

  return <div className="v3-spec-divider">
    <div className="v3-spec-bar" style={{marginBottom:8}}>
      <span>
        企业与年份双向固定效应{methodRec?` · V${methodRec.version}`:""}
        {" · "}Stata 18 + Python 独立复算
        {skillRec?` · ${skillRec.body.name} (${skillRec.body.version})`:" · 缺少固定工作流"}
      </span>
      <div className="hd-bar" style={{margin:0}}>
        <span className={`v3-pill ${mapValid?"v3-pill-ok":tpl?"v3-pill-warn":"v3-pill-neutral"}`}>
          {twfeState?.busy?"核对中…":mapValid?"13 列已映射 · 9 控制项锁定":"待完成字段映射"}
        </span>
      </div>
    </div>

    {!skillOk&&<div role="alert" className="v3-feedback is-error" style={{marginTop:6}}>
      <span>请先在「扩展中心」导入固定提交版 Stata for Economists（89559254）后使用双向固定效应。</span>
    </div>}
    {alreadyAccepted&&<div role="alert" className="v3-feedback is-error" style={{marginTop:6}}>
      <span>该资产快照已受理固定 TWFE 规格，调试请使用另一合成资产快照，禁止改名绕过。</span>
    </div>}
    {twfeState?.error&&<div role="alert" className="v3-feedback is-error" style={{marginTop:6}}>
      <span>{twfeState.error}</span>
    </div>}
    {mapErr&&<div role="alert" className="v3-feedback is-error" style={{marginTop:6}}>
      <span>{mapErr}</span>
    </div>}

    <details className="v3-advanced" open={forceMapOpen||mapOpen} onToggle={e=>setMapOpen(e.currentTarget.open)}>
      <summary>字段映射（含 9 项锁定控制项与单位）</summary>
      <div className="tw-map-grid">
        {REQUIRED_ROLES.map(role=>{
          const cur=mapping?.[role]??tpl?.field_mapping?.[role]??tpl?.mapping_suggested?.[role]??"";
          const isKey=role==="entity"||role==="time";
          const pool=isKey?cols.filter(c=>asset.key_fields.includes(c.name)):cols.filter(c=>!asset.key_fields.includes(c.name));
          const meta=cols.find(c=>c.name===cur);
          return <label key={role} className="tw-map-item">
            <span>{roleTitle(role)}</span>
            <select aria-label={`映射 ${roleTitle(role)}`} value={cur} onChange={e=>onMappingChange(role,e.target.value)}>
              <option value="">请选择列…</option>
              {pool.map(c=><option key={c.name} value={c.name}>{c.name} ({c.physical_type}{c.unit?` · ${c.unit}`:""})</option>)}
            </select>
            {meta&&<small className="v3-meta">{meta.physical_type} · {meta.unit||"未标注单位"}</small>}
          </label>;
        })}
      </div>
    </details>

    {est&&mapValid&&<p className="v3-meta" style={{marginTop:8,fontVariantNumeric:"tabular-nums"}}>
      授权 {est.raw_rows} 行 · 完整 {est.complete} 行 · 缺失剔除 {est.missing_dropped} 行 · 单例剔除 {est.singleton_dropped} 行 · 预计 {est.final_n} 行 / {est.final_g} 簇
      {est.years?.length?` · 年份 ${est.years[0]}–${est.years[est.years.length-1]}（基期 ${est.base}）`:""}
      {!est.meets_min_clusters&&" · 簇数低于 30 门槛"}
    </p>}

    {!preview&&<div className="hd-bar">
      <button type="button" className="primary" disabled={!canPreview||alreadyAccepted||!skillOk||!mapValid} onClick={onPreview}>预览</button>
    </div>}

    {preview&&(()=>{
      const p=preview.plan;
      const ab=p.asset||{};
      const twp=p.asset_twfe||{};
      const pe=twp.sample_estimate||est;
      const keyScope=fmtKeyFilters(ab.selector?.key_filters);
      const mp=twp.field_mapping||{};
      const md=twp.mapping_detail||[];
      const ySrc=twp.outcome_source||mp.outcome||"TFP_LP";
      const xSrc=twp.exposure_source||mp[MODEL_ROLES[0]]||MODEL_ROLES[0];
      const yDet=md.find(d=>d.role==="outcome");
      const xDet=md.find(d=>d.role===MODEL_ROLES[0]);
      const aliases=md.filter(d=>d.is_custom_alias);
      const ctrlAliases=aliases.filter(d=>d.role!=="outcome"&&d.role!==MODEL_ROLES[0]);
      const missingUnits=twp.missing_units||md.filter(d=>d.unit_missing).map(d=>d.source_col);
      const yLbl=ySrc==="TFP_LP"?"TFP_LP":`${ySrc} (→TFP_LP)`;
      const xLbl=xSrc===MODEL_ROLES[0]?MODEL_ROLES[0]:`${xSrc} (→${MODEL_ROLES[0]})`;
      return <div className="v3-preview-card is-valid" aria-label="研究执行计划预演">
        <div className="v3-preview-top">
          <h2 style={{margin:0}}>研究执行计划 · {yLbl} ← {xLbl}</h2>
          <div className="hd-bar" style={{margin:0}}>
            <button type="button" className="primary" disabled={busy} onClick={onApprove}>批准并运行</button>
            <button type="button" disabled={!canPreview} onClick={onPreview}>更新预览</button>
          </div>
        </div>
        <div className="v3-preview-summary">
          <span>{ab.dataset_name} V{ab.snapshot_version} · {keyScope?`授权 ${keyScope}`:`授权 ${ab.materialized_rows} 行`} · 本机 (local) · Stata 18 主估计 + Python 复算各限 {p.limits?.seconds||45}s · 主估计 1 次</span>
          <span>Y：{ySrc}{yDet?`（${yDet.physical_type} · ${yDet.unit_missing?"未标注单位":yDet.unit}）`:""} · X：{xSrc}{xDet?`（${xDet.physical_type} · ${xDet.unit_missing?"未标注单位":xDet.unit}）`:""}{ctrlAliases.length?` · 其他别名 ${ctrlAliases.map(d=>`${d.source_col}→${d.role}`).join("、")}`:""}</span>
          <span>双向固定效应 (企业 × 年份) · 企业聚类 CR1 · df = G−1 · 9 控制项锁定 · 缺失剔除 + 单例迭代</span>
          {pe&&<span>预计完整 {pe.complete} 行 · 单例剔除 {pe.singleton_dropped} 行 · {pe.final_n} 行 / {pe.final_g} 簇 · 容差 1e−8 + 1e−6·max</span>}
          {missingUnits.length>0&&<span className="v3-verify-muted">单位未标注：{missingUnits.join("、")}</span>}
        </div>
        <details className="v3-advanced"><summary>计划详情</summary>
          <pre>{JSON.stringify(p,null,2)}</pre>
        </details>
      </div>;
    })()}
  </div>;
}

export function TwfeOutcome({run,onNewAssetPlan}){
  const s=run.state.summary||{};
  const tw=s.asset_twfe;
  const sv=s.skill_verification;
  const ds=run.dataset_status;
  const phase=run.state.phase;
  const [diffOpen,setDiffOpen]=useState(false);

  const isActive=phase==="active";
  const isReportable=Boolean(phase==="complete"&&tw?.match===true&&tw?.reportable===true&&sv?.status==="verified");
  const primaryEngine=tw?.primary_engine||null;
  const stMeta=tw?.metadata?.stata||{};
  const pyMeta=tw?.metadata?.python||{};
  const meta=stMeta?.N!=null?stMeta:pyMeta;
  const keyScope=ds?(fmtKeyFilters(ds.key_filters)?`授权 ${fmtKeyFilters(ds.key_filters)}`:`授权 ${ds.materialized_rows} 行`):"";
  const core=tw?.core;
  const headlineAlert=(!isActive&&!isReportable)?(
    phase==="revoked"?"授权已撤销，运行已终止":
    phase==="expired"?"研究期限已过，运行已终止":
    phase==="cancelled"?"运行已取消，未生成核验结果":
    tw?.headline_reason||s.execution||"双引擎未通过核验，结果已隔离"
  ):"";
  const rawRows=run.plan?.asset_twfe?.raw_rows??ds?.materialized_rows;
  const mapping=tw?.field_mapping||run.plan?.asset_twfe?.field_mapping||{};
  const ySrc=tw?.outcome_source||mapping.outcome||"TFP_LP";
  const xSrc=tw?.exposure_source||mapping[MODEL_ROLES[0]]||MODEL_ROLES[0];
  const yScope=ySrc==="TFP_LP"?"TFP_LP":`${ySrc}→TFP_LP`;
  const xScope=xSrc===MODEL_ROLES[0]?MODEL_ROLES[0]:`${xSrc}→${MODEL_ROLES[0]}`;

  return <section className="v3-block" aria-label="研究结果摘要">
    {headlineAlert&&<div role="alert" className="v3-feedback is-error" style={{marginTop:0,marginBottom:12}}>
      <span>{headlineAlert}</span>
      {tw?.differences&&Object.keys(tw.differences).length>0
        ?<button type="button" onClick={()=>setDiffOpen(v=>!v)}>{diffOpen?"收起差异":"查看差异"}</button>
        :onNewAssetPlan&&<button type="button" className="primary" onClick={()=>onNewAssetPlan(run)}>用新资产重跑</button>}
    </div>}

    <div className="v3-outcome-head">
      <strong>{isActive?"执行进度":"研究结果"}</strong>
      <div className="hd-bar" style={{margin:0}}>
        {isActive
          ?<span className="v3-pill v3-pill-info">运行中</span>
          :isReportable
            ?<span className="v3-pill v3-pill-neutral">条件关联</span>
            :<span className={`v3-pill ${phase==="revoked"?"v3-pill-warn":"v3-pill-danger"}`}>{phase==="revoked"?"已撤销":phase==="cancelled"?"已取消":phase==="expired"?"已过期":"已隔离"}</span>}
      </div>
    </div>

    {ds&&<div className="v3-scope-strip">
      <span>{ds.dataset_name} V{ds.frozen_version}{ds.is_head?"":`（已有 V${ds.latest_version}，本结果锚定 V${ds.frozen_version}）`}</span>
      <span>{keyScope}</span>
      <span>{yScope} ← {xScope}</span>
      <span>{primaryEngine==="Stata"?"Stata 18 主估计 · Python 独立复算":isActive?"双向固定效应 · 企业聚类":"历史记录（未标注主来源）"}</span>
    </div>}

    {!isActive&&isReportable&&tw?.significance_disagreement&&tw?.significance_note&&<div role="note" className="v3-env-alert" style={{background:"#FFFBF2",borderColor:"#EFD09A",color:"#8A4608",marginTop:8}}>
      <span>{tw.significance_note}</span>
    </div>}

    {isActive&&<p className="v3-meta" role="status" style={{margin:"12px 0 8px"}}>
      正在并行执行本机 Stata 18 与 Python 独立复算，完成后自动核对样本键、日志规则与 50 项数值。
    </p>}

    {!isActive&&isReportable&&core&&<>
      <div className="tw-kpi-strip">
        <div className="tw-kpi">
          <small>核心系数 β（{mapping["ln数字化转型"]||core.variable}）</small>
          <strong>{fmtExact(core.b)}</strong>
        </div>
        <div className="tw-kpi">
          <small>95% 置信区间</small>
          <strong>[{fmtNum(core.lower,4)}, {fmtNum(core.upper,4)}]</strong>
        </div>
        <div className="tw-kpi">
          <small>企业聚类 SE / 双侧 p</small>
          <strong>{fmtNum(core.se,4)} · p={fmtNum(core.p,4)}</strong>
        </div>
        <div className="tw-kpi">
          <small>有效样本 / 方向 / 显著性</small>
          <strong>N={meta.N} · G={meta.G} · {tw.direction} · <span style={{whiteSpace:"nowrap"}}>{tw.significance}</span></strong>
        </div>
      </div>

      <div className="tw-charts-grid">
        <TwfeCoefChart items={tw.items} core={core} mapping={mapping} primaryEngine={primaryEngine}/>
        <TwfeSampleChart rawRows={rawRows} complete={meta.complete} rounds={meta.rounds} finalN={meta.N} finalG={meta.G}/>
      </div>
    </>}

    {!isReportable&&diffOpen&&tw?.differences&&<div className="v3-guide-box" style={{marginTop:10}}>
      <strong>核验差异明细</strong>
      <pre>{JSON.stringify(tw.differences,null,2)}</pre>
    </div>}

    <div className="v3-outcome-foot">
      <div className="v3-verify-line">
        {isActive?(<>
          <span className="v3-verify-muted">· Stata 18 执行中</span>
          <span className="v3-verify-muted">· Python 复算中</span>
          <span className="v3-verify-muted">· Lean 未运行</span>
        </>):isReportable?(<>
          <span className="v3-verify-ok">✓ 样本一致</span>
          <span className="v3-verify-ok">✓ 50 项一致</span>
          <span className="v3-verify-ok">✓ 日志已核验</span>
          <span className="v3-verify-muted">· Lean 未运行</span>
          <span className="v3-verify-muted">· 待人工审阅</span>
        </>):(<>
          {tw?.statuses?.skill_status==="verified"
            ?<span className="v3-verify-muted">· 日志已核验</span>
            :<span className="v3-verify-warn">! 未核验</span>}
          <span className="v3-verify-muted">· Lean 未运行</span>
        </>)}
      </div>
    </div>

    <div className="tw-details-stack">
      {!isActive&&tw?.items?.length>0&&<details className="v3-advanced" style={{margin:0}}>
        <summary>50 项对照</summary>
        <div className="tw-table-wrap">
          <table>
            <thead><tr><th>口径项</th><th>Stata 原生</th><th>Python 统一</th></tr></thead>
            <tbody>
              <tr><td>样本 N / 簇 G</td><td>{stMeta.N??"—"} / {stMeta.G??"—"}</td><td>{pyMeta.N??"—"} / {pyMeta.G??"—"}</td></tr>
              <tr><td>自由度 df / 秩 rank</td><td>{stMeta.df??"—"} / {stMeta.rank??"—"} (df_m={stMeta.stata_df_m??"—"})</td><td>{pyMeta.df??"—"} / {pyMeta.rank??"—"}</td></tr>
              <tr><td>年份 / 基期</td><td>{stMeta.years?.join(",")||"—"} (基期 {stMeta.base??"—"})</td><td>{pyMeta.years?.join(",")||"—"} (基期 {pyMeta.base??"—"})</td></tr>
              <tr><td>模型 / 聚类</td><td>{stMeta.stata_model||"—"} / {stMeta.stata_clustvar||"—"} (v{stMeta.stata_version||"—"})</td><td>{pyMeta.fe?.join("×")||"—"} / {pyMeta.cluster||"—"}</td></tr>
              <tr><td>完整 / 单例轮次</td><td>{stMeta.complete??"—"} / [{stMeta.rounds?.join(",")||""}]</td><td>{pyMeta.complete??"—"} / [{pyMeta.rounds?.join(",")||""}]</td></tr>
            </tbody>
          </table>
        </div>
        <div className="tw-table-wrap" style={{marginTop:10}}>
          <table>
            <thead><tr><th>变量</th><th>指标</th><th>Stata (主估计)</th><th>Python (独立复算)</th><th>绝对差</th><th>容差</th><th>状态</th></tr></thead>
            <tbody>{tw.items.map((it,idx)=><tr key={idx}>
              <td>{it.source_col&&it.source_col!==it.variable?`${it.source_col} (${it.variable})`:it.variable}</td>
              <td>{METRIC_LABELS[it.metric]||it.metric}</td>
              <td>{fmtExact(it.stata)}</td>
              <td>{fmtExact(it.python)}</td>
              <td>{it.abs_diff!=null?it.abs_diff.toExponential(2):"—"}</td>
              <td>{it.limit!=null?it.limit.toExponential(2):"—"}</td>
              <td>{it.matched?"一致":"不符"}</td>
            </tr>)}</tbody>
          </table>
        </div>
      </details>}
      <details className="v3-advanced" style={{margin:0}}>
        <summary>运行详情</summary>
        <p className="v3-meta">ID <code>{run.id.slice(0,12)}</code>{run.skill_record?` · ${run.skill_record.body.name} ${run.skill_record.body.version}`:""} · {run.plan.capability}</p>
        {sv?.evidence?.matched_log_excerpt&&<div className="v3-guide-box" style={{marginTop:8}}>
          <strong>Skill 核验命中（{sv.rule_id} · {sv.source_file}）</strong>
          <p className="v3-meta">摘要：{sv.source_sha256?.slice(0,16)} · 第 {sv.evidence.matched_log_line} 行</p>
          <pre>{sv.evidence.matched_log_excerpt}</pre>
        </div>}
        {tw?.differences&&Object.keys(tw.differences).length>0&&<div className="v3-guide-box" style={{marginTop:8}}>
          <strong>差异详情</strong>
          <pre>{JSON.stringify(tw.differences,null,2)}</pre>
        </div>}
        {run.attempts.map(a=><details key={a.id} style={{marginTop:6}}>
          <summary>{a.body.node} · {a.body.result.diagnosis||(a.body.result.success?"成功":"失败")}（{a.body.result.elapsed??"—"}s）</summary>
          <pre>{JSON.stringify(a.body.result,null,2)}</pre>
        </details>)}
        <details style={{marginTop:6}}><summary>冻结计划</summary><pre>{JSON.stringify(run.plan,null,2)}</pre></details>
        {phase!=="active"&&<>
          <Graph run={run} busy={false} command={()=>{}}/>
          <Timeline run={run}/>
        </>}
      </details>
    </div>
  </section>;
}
