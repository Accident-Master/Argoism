"""Local protocol v3. Only owners can authorize scope, inspect raw evidence or review assets."""
import json
from pathlib import Path
from fastapi import APIRouter, Body, Request
from argoism.auth import identity,owner
from argoism.core import audit, digest, journal, now, Problem, sha
from argoism.dataset_routes import Authorization,Key
from argoism.mixed_records import Records
from argoism.study_routes import checked
from argoism.study_service import require
from argoism import harness_assets as h_assets, research_asset_twfe as asset_twfe, research_assets as assets, research_checks, research_flow as flow, research_runtime as rt
from argoism.research_assets import SKILL,METHOD,PLUGIN,INPUT,PLAN,STATE,ATTEMPT

router=APIRouter(prefix="/api/v1/research-v3")


def _extension_impact(s, *, kind, stream_id=None, addon_id=None):
    """Exact provenance count by frozen stream record IDs (never guesses by name or pilot)."""
    try:
        plans=s.history(PLAN)
        total=0
        active=0
        if kind=="skill" and stream_id:
            ids={r["id"] for r in s.history(SKILL) if r["stream"]==stream_id}
            for row in plans:
                if row["body"].get("skill") in ids:
                    total+=1
                    if s.latest(STATE,row["id"])["body"]["phase"]=="active":
                        active+=1
        elif kind=="plugin" and stream_id:
            ids={r["id"] for r in s.history(PLUGIN) if r["stream"]==stream_id}
            for row in plans:
                if any(tk in ids for tk in (row["body"].get("tools") or {})):
                    total+=1
                    if s.latest(STATE,row["id"])["body"]["phase"]=="active":
                        active+=1
        elif kind=="addon" and addon_id:
            if addon_id==h_assets.LEAN["id"]:
                for row in plans:
                    if row["body"].get("proof"):
                        total+=1
                        if s.latest(STATE,row["id"])["body"]["phase"]=="active":
                            active+=1
            for hrow in s.history(h_assets.PLAN):
                if addon_id in (hrow["body"].get("plugins") or {}):
                    total+=1
                    ev=s.latest(h_assets.EVENT,hrow["stream"])
                    if ev["body"]["phase"]=="active":
                        active+=1
        else:
            return dict(known=False,label="无法判断")
        return dict(known=True,total_runs=total,active_runs=active,
                    label=f"历史关联 {total} 次研究（进行中 {active} 次）；已冻结运行不受版本升级影响")
    except Exception:
        return dict(known=False,label="无法判断")


@router.post("/import")
def install(request:Request,key:Key,body:dict=Body(default_factory=dict),authorization:Authorization=None,ttl:int=7200):
    require(1<=ttl<=7200,"批次最长两小时")
    require(not body,"V3 内置练习入口仅限导入标准合成样本，不接收自定义 CSV；自定义虚构面板请通过「资产目录 → 数据导入与授权」选用")
    ledger=request.app.state.ledger
    with ledger.connection() as sql:
        owner(identity(sql,authorization))
    data=assets.import_panel(ledger,authorization,key)
    with ledger.connection(write=True) as sql:
        s=Records(sql,owner(identity(sql,authorization)))
        def accept(op):
            batch=s.append(INPUT,dict(**data,expires=now(ttl),columns=assets.panel.FIELDS,scope="import.synthetic"))
            audit(sql,s.actor,"research.import",batch["id"],op,data)
            return dict(id=batch["id"])
        return journal(sql,s.owner,"research.import",key,dict(data,ttl=ttl),accept)


@router.get("/authorized-sources")
def authorized_sources(request:Request,authorization:Authorization=None):
    ledger=request.app.state.ledger
    with ledger.connection() as sql:
        s=Records(sql,owner(identity(sql,authorization)))
        return dict(sources=assets.list_authorized_sources(ledger,s))


@router.post("/asset-twfe/template")
def asset_twfe_template(body:dict,request:Request,authorization:Authorization=None):
    ledger=request.app.state.ledger
    with ledger.connection() as sql:
        s=Records(sql,owner(identity(sql,authorization)))
        allowed_keys={"asset","field_mapping","project","method","skill"}
        require(not (set(body)-allowed_keys),"资产 TWFE 模板包含不支持的字段")
        require(bool(body.get("asset")),"请选择已授权数据资产")
        mat=assets.materialize_asset_grant(ledger,s,s.actor,body["asset"])
        key_fields=list(mat["key_fields"])
        key_types=list(mat["key_types"])
        suggested=asset_twfe.auto_suggest_mapping(mat["column_meta"],key_fields)
        mapping_valid=False
        mapping_error=None
        field_mapping=dict(suggested if body.get("field_mapping") is None else body["field_mapping"])
        mapping_detail=[]
        sample_estimate=None
        try:
            field_mapping,mapping_detail=asset_twfe.resolve_mapping(
                mat["column_meta"],key_fields,key_types,body.get("field_mapping"),
            )
            canon_bytes,_,raw_rows=asset_twfe.build_engine_projection(
                mat["payload_bytes"],field_mapping,key_fields,key_types,
            )
            sample_estimate=asset_twfe.estimate_sample(canon_bytes)
            sample_estimate["raw_rows"]=raw_rows
            mapping_valid=True
        except (Problem,ValueError) as e:
            mapping_error=str(e)
        method_rec=None
        if body.get("method"):
            try:
                method_rec=assets.active(s,body["method"],METHOD)
            except Problem:
                method_rec=None
        if method_rec is None:
            method_rec=next((h for h in s.heads(METHOD) if h["body"].get("status")=="registered" and h["body"].get("enabled",True)),None)
        skill_rec=None
        if body.get("skill"):
            try:
                skill_rec=assets.active(s,body["skill"],SKILL)
            except Problem:
                skill_rec=None
        if skill_rec is None:
            skill_rec=next((h for h in s.heads(SKILL) if h["body"].get("source")==assets.UPSTREAM and h["body"].get("pinned") and h["body"].get("enabled",True)),None)
        already_accepted=any(
            r["body"].get("capability")==asset_twfe.CAPABILITY
            and (r["body"].get("asset") or {}).get("snapshot_id")==mat["snapshot_id"]
            for r in s.history(PLAN)
        )
        return dict(
            capability=asset_twfe.CAPABILITY,
            spec_version=asset_twfe.SPEC_VERSION,
            template_id=asset_twfe.TEMPLATE_ID,
            design=assets.panel.DESIGN,
            asset_summary=dict(
                session_id=mat["session_id"],grant_id=mat["grant_id"],snapshot_id=mat["snapshot_id"],
                dataset_id=mat["dataset"]["id"],dataset_name=mat["dataset"]["name"],
                version=mat["manifest"].version,view_hash=mat["view_hash"],materialized_rows=mat["count"],
                key_fields=key_fields,key_types=key_types,allowed_columns=list(mat["allowed_columns"]),
                columns=list(mat["column_meta"]),key_filters=(mat["selector"] or {}).get("key_filters",[]),
                expires_at=mat["grant_expires_at"],
            ),
            mapping_suggested=suggested,
            field_mapping=field_mapping,
            mapping_detail=mapping_detail,
            custom_aliases=[d["role"] for d in mapping_detail if d.get("is_custom_alias")],
            missing_units=[d["source_col"] for d in mapping_detail if d.get("unit_missing")],
            outcome_source=(field_mapping.get("outcome") if mapping_valid else None),
            exposure_source=(field_mapping.get(assets.panel.X) if mapping_valid else None),
            mapping_valid=mapping_valid,
            mapping_error=mapping_error,
            sample_estimate=sample_estimate,
            tolerance=dict(atol=asset_twfe.ATOL,rtol=asset_twfe.RTOL),
            method_id=method_rec["id"] if method_rec else None,
            method_version=method_rec["version"] if method_rec else None,
            skill_id=skill_rec["id"] if skill_rec else None,
            skill_version=skill_rec["body"].get("version") if skill_rec else None,
            skill_commit=skill_rec["body"].get("commit") if skill_rec else None,
            already_accepted=already_accepted,
        )


@router.post("/template")
def controlled_template(body:dict,request:Request,authorization:Authorization=None):
    ledger=request.app.state.ledger
    with ledger.connection() as sql:
        s=Records(sql,owner(identity(sql,authorization)))
        require(not (body.get("batch") and body.get("asset")),"内置练习与资产授权不可混用")
        allowed_tpl_keys={"batch","asset","outcome","exposure","controls","sample_filter","estimator","estimator_id","estimator_version","template_id","template","key_fields","controls_role","project","skill"}
        require(not (set(body)-allowed_tpl_keys),"模板请求包含不支持的参数字段")
        cols=list(assets.panel.FIELDS)
        key_fields=["code","year"]
        key_types=["integer","integer"]
        col_meta=[dict(name=c,physical_type="integer" if c in key_fields else "decimal",
                       unit=assets.panel.DESIGN["units"].get(c,""),role="key" if c in key_fields else "numeric")
                  for c in cols]
        snapshot_id=None
        snapshot_ver=1
        view_hash=None
        source_kind="batch"
        raw_bytes=None
        asset_summary=None
        if body.get("asset"):
            mat=assets.materialize_asset_grant(ledger,s,s.actor,body["asset"])
            source_kind="asset"
            cols=list(mat["allowed_columns"])
            key_fields=list(mat["key_fields"])
            key_types=list(mat["key_types"])
            col_meta=list(mat["column_meta"])
            snapshot_id=mat["snapshot_id"]
            snapshot_ver=mat["manifest"].version
            view_hash=mat["view_hash"]
            raw_bytes=mat["payload_bytes"]
            asset_summary=dict(
                session_id=mat["session_id"],grant_id=mat["grant_id"],snapshot_id=snapshot_id,
                dataset_id=mat["dataset"]["id"],dataset_name=mat["dataset"]["name"],
                version=snapshot_ver,view_hash=view_hash,materialized_rows=mat["count"],
                key_fields=key_fields,key_types=key_types,allowed_columns=cols,
                key_filters=(mat["selector"] or {}).get("key_filters",[]),
                expires_at=mat["grant_expires_at"],
            )
        elif body.get("batch"):
            batch_rec=s.get(body["batch"],INPUT)
            cols=list(batch_rec["body"].get("columns") or cols)
            col_meta=[dict(name=c,physical_type="integer" if c in key_fields else "decimal",
                           unit=assets.panel.DESIGN["units"].get(c,""),role="key" if c in key_fields else "numeric")
                      for c in cols]
            snapshot_id=batch_rec["body"].get("snapshot_id")
            raw_bytes=assets.snapshot(ledger,s,batch_rec["body"])
        col_type_map={c["name"]:c["physical_type"] for c in col_meta}
        non_key=[c for c in cols if c not in key_fields]
        default_out="TFP_LP" if "TFP_LP" in cols else (non_key[0] if non_key else "")
        outcome=str(body.get("outcome") or default_out).strip()
        default_exp=assets.panel.X if assets.panel.X in cols else next((c for c in non_key if c!=outcome),"")
        exposure=str(body.get("exposure") or default_exp).strip()
        controls=[str(c).strip() for c in (body.get("controls") or []) if str(c).strip()]
        sample_filter=str(body.get("sample_filter") or "").strip()
        estimator=str(body.get("estimator") or "Sen slope").strip()
        require(estimator in research_checks.ALLOWED_CONTROLLED_ESTIMATORS,
                f"首版受控探索模板仅支持单变量 Sen slope（Sen 斜率 1.0），不支持「{estimator}」")
        est_id,est_ver=research_checks.canonical_estimator(estimator)
        if body.get("estimator_id") is not None:
            require(str(body["estimator_id"]).strip()==est_id,f"受控模板仅支持 estimator_id={est_id}，不支持「{body['estimator_id']}」")
        if body.get("estimator_version") is not None:
            require(str(body["estimator_version"]).strip()==est_ver,f"受控模板仅支持版本 {est_ver}，不支持「{body['estimator_version']}」")
        req_tpl=body.get("template_id") if body.get("template_id") is not None else body.get("template")
        if req_tpl is not None:
            require(str(req_tpl).strip()==research_checks.CONTROLLED_TEMPLATE_ID,f"未知或不支持的受控模板：{req_tpl}")
        if body.get("key_fields") is not None:
            require(list(body["key_fields"])==key_fields,"请求主键列与资产实际主键不一致")
        controls_role="complete_case_filter_only" if controls else "none"
        if body.get("controls_role") is not None:
            require(body["controls_role"]==controls_role,"控制字段声明与真实角色不一致")
        require(outcome in cols and exposure in cols and all(c in cols for c in controls),
                "模板参数所选变量不在当前获准输入列中")
        require(outcome!=exposure,"因变量与解释变量不能为同一字段")
        numeric_types={"integer","decimal","float","number"}
        for cname in [outcome,exposure,*controls]:
            require(col_type_map.get(cname,"decimal") in numeric_types,
                    f"字段「{cname}」为非数值类型，无法用于受控数值斜率估计")
        f_spec,f_err=research_checks.parse_sample_filter(sample_filter)
        require(not f_err,f_err or "样本过滤表达式无效")
        if f_spec:
            require(f_spec["column"] in cols,f"过滤字段 {f_spec['column']} 不在当前获准输入列中")
        resource_estimate=None
        if raw_bytes is not None:
            resource_estimate=research_checks.estimate_sen_resources(
                raw_bytes,outcome=outcome,exposure=exposure,controls=controls,
                sample_filter=sample_filter,key_fields=key_fields,key_types=key_types,
            )
            require(resource_estimate.get("ok"),
                    resource_estimate.get("reason") or "受控 Sen 斜率规模校验未通过")
        skill_id=body.get("skill")
        skill_rec=s.get(skill_id,SKILL) if skill_id and skill_id!="__none__" else None
        calc_dig=research_checks.calc_spec_digest(
            source_kind=source_kind,snapshot_id=snapshot_id,view_hash=view_hash,
            outcome=outcome,exposure=exposure,controls=controls,key_fields=key_fields,key_types=key_types,
            sample_filter=sample_filter,estimator=estimator,
        )
        canonical_spec=dict(
            spec_version="r2.spec.v1",source_kind=source_kind,snapshot_id=snapshot_id,snapshot_version=snapshot_ver,
            view_hash=view_hash,project=str(body.get("project") or "SPEC-01").strip(),
            skill_id=skill_rec["id"] if skill_rec else None,
            skill_version=skill_rec["version"] if skill_rec else None,
            outcome=outcome,exposure=exposure,controls=controls,controls_role=controls_role,
            key_fields=key_fields,key_types=key_types,key_codec=research_checks.KEY_CODEC_VERSION,
            allowed_columns=cols,sample_filter=sample_filter,
            missing_policy="complete_case_listwise_row_dedup",
            estimator_id=est_id,estimator_version=est_ver,estimator_label=estimator,
            engine="Python",template_id=research_checks.CONTROLLED_TEMPLATE_ID,
            calc_digest=calc_dig,
        )
        spec_digest=digest(canonical_spec)
        program=research_checks.controlled_a0_program(
            outcome=outcome,exposure=exposure,controls=controls,
            sample_filter=sample_filter,estimator=estimator,
            key_fields=key_fields,key_types=key_types,spec_digest=calc_dig,
        )
        controls_note="；控制字段仅作完整案例剔除，不参与回归" if controls else ""
        design=dict(
            sample=research_checks.canonical_sample_label(sample_filter),
            estimator=estimator,estimator_id=est_id,estimator_version=est_ver,
            template_id=research_checks.CONTROLLED_TEMPLATE_ID,
            key_fields=key_fields,key_types=key_types,
            outcome=outcome,exposure=exposure,controls=controls,controls_role=controls_role,
            sample_filter=sample_filter,
            assumptions=f"受控 A0 描述性 Sen 斜率 ({est_ver}){controls_note}；不代表因果推断",
        )
        check_binding=dict(mode="controlled_a0",template_id=research_checks.CONTROLLED_TEMPLATE_ID,
                           outcome=outcome,exposure=exposure,controls=controls,controls_role=controls_role,
                           sample_filter=sample_filter,estimator=estimator,
                           estimator_id=est_id,estimator_version=est_ver,
                           key_fields=key_fields,key_types=key_types,
                           calc_spec_digest=calc_dig,spec_digest=spec_digest)
        return dict(template_id=research_checks.CONTROLLED_TEMPLATE_ID,validator_version=research_checks.VALIDATOR_VERSION,
                    source_kind=source_kind,fields=cols,column_meta=col_meta,key_fields=key_fields,key_types=key_types,
                    controls_role=controls_role,asset_summary=asset_summary,resource_estimate=resource_estimate,
                    spec=canonical_spec,calc_spec_digest=calc_dig,spec_digest=spec_digest,
                    design=design,program=program,check_binding=check_binding)


@router.get("")
def index(request:Request,authorization:Authorization=None):
    ledger=request.app.state.ledger
    with ledger.connection() as sql:
        s=Records(sql,owner(identity(sql,authorization)))
        methods_raw=s.history(METHOD)
        skills_raw=s.history(SKILL)
        plugins_raw=s.history(PLUGIN)
        skills_by_id={r["id"]:r for r in skills_raw}
        plugins_by_id={r["id"]:r for r in plugins_raw}
        head_ids={r["id"] for r in s.heads(METHOD)}
        method_names={r["id"]:r["body"]["name"] for r in methods_raw}
        runs=[]
        for row in s.history(PLAN):
            p=row["body"]
            state=s.latest(STATE,row["id"])
            sk_id=p.get("skill")
            sk_rec=skills_by_id.get(sk_id) if sk_id else None
            tool_keys=list((p.get("tools") or {}).keys())
            p_refs=[
                dict(id=tk,stream=plugins_by_id[tk]["stream"],version=plugins_by_id[tk]["version"],
                     manifest_version=plugins_by_id[tk]["body"]["manifest"].get("version"),
                     name=plugins_by_id[tk]["body"]["manifest"].get("name"))
                for tk in tool_keys if tk in plugins_by_id
            ]
            addon_refs=[h_assets.LEAN["id"]] if p.get("proof") else []
            summ=state["body"].get("summary") or {}
            dc=summ.get("declarative_checks") or {}
            hist_c,_=research_checks.audit_historical_run(p,state["body"],None)
            runs.append(dict(
                id=row["id"],goal=p["goal"],method=p["method"],
                method_name=method_names.get(p.get("method"),"自由探索"),
                method_binding=p.get("method_binding"),
                skill=sk_id,
                skill_stream=sk_rec["stream"] if sk_rec else None,
                skill_version=sk_rec["version"] if sk_rec else None,
                skill_pkg_version=sk_rec["body"].get("version") if sk_rec else None,
                skill_name=sk_rec["body"].get("name") if sk_rec else None,
                tools=tool_keys,plugin_refs=p_refs,addon_refs=addon_refs,
                check_pass_status=("旧记录口径冲突" if hist_c else
                                   ((summ.get("asset_twfe") or {}).get("headline_reason") if p.get("capability")==asset_twfe.CAPABILITY else dc.get("pass_status"))),
                capability=p.get("capability"),
                twfe_match=(summ.get("asset_twfe") or {}).get("match") if p.get("capability")==asset_twfe.CAPABILITY else None,
                twfe_quarantined=(summ.get("asset_twfe") or {}).get("quarantined") if p.get("capability")==asset_twfe.CAPABILITY else None,
                historical_conflict=bool(hist_c),
                source_kind=p.get("source_kind") or "batch",
                asset_info=(dict(dataset_id=p["asset"]["dataset_id"],dataset_name=p["asset"]["dataset_name"],
                                 snapshot_id=p["asset"]["snapshot_id"],snapshot_version=p["asset"]["snapshot_version"])
                            if p.get("asset") else None),
                batch=p.get("batch"),pilot=p.get("pilot"),
                phase=state["body"]["phase"],date=row["created_at"],
            ))
        addon_history={}
        for ar in s.history(h_assets.ADDON):
            addon_history.setdefault(ar["stream"],[]).append(dict(
                id=ar["id"],version=ar["version"],date=ar["created_at"],
                manifest=ar["body"]["manifest"],enabled=ar["body"]["enabled"],removed=ar["body"]["removed"],
            ))
        envs=getattr(request.app.state,"v3_env_probe",None)
        return dict(runs=runs[::-1],
                    methods=[assets.annotate_method(r,r["id"] in head_ids,s=s) for r in methods_raw],
                    skills=skills_raw,plugins=plugins_raw,addon_history=addon_history,
                    inputs=s.heads(INPUT),authorized_sources=assets.list_authorized_sources(ledger,s),
                    design=assets.panel.DESIGN,tools=rt.DEFAULTS,
                    upstream_source=assets.UPSTREAM,upstream_package_id=assets.UPSTREAM_PACKAGE_ID,
                    environments=envs,real="BLOCKED · 未签发真实数据、研究或向外披露许可")


@router.post("/probe")
def probe_environments(request:Request,body:dict=Body(default_factory=dict),authorization:Authorization=None):
    ledger=request.app.state.ledger
    with ledger.connection() as sql:
        s=Records(sql,owner(identity(sql,authorization)))
        if body.get("manifest"):
            return checked(rt.probe,ledger,body["manifest"])
        if body.get("id"):
            rec=s.get(body["id"],PLUGIN)
            return checked(rt.probe,ledger,rec["body"]["manifest"])
        builtins=rt.probe_builtins(ledger)
        plugins={}
        for p in s.heads(PLUGIN):
            m=p["body"]["manifest"]
            if m.get("kind")=="runtime":
                try:
                    plugins[p["id"]]=rt.probe(ledger,m)
                except Exception as e:
                    plugins[p["id"]]=dict(status="unavailable",engine=m["engine"],error=str(e)[:180])
            else:
                try:
                    env=rt.environment(ledger,m)
                    plugins[p["id"]]=dict(status="ready",engine=m["engine"],binary_sha256=env["binary"],isolation=env["isolation"])
                except Exception as e:
                    plugins[p["id"]]=dict(status="unavailable",engine=m["engine"],error=str(e)[:180])
        result=dict(builtins=builtins,plugins=plugins)
        request.app.state.v3_env_probe=result
        return result


@router.post("/extensions/preview")
def preview_extension(body:dict,request:Request,authorization:Authorization=None):
    ledger=request.app.state.ledger
    with ledger.connection() as sql:
        s=Records(sql,owner(identity(sql,authorization)))
        filename=str(body.get("filename","")).strip()
        content=body.get("content")
        if not isinstance(content,str) or not content.strip() or len(content)>262144:
            return dict(valid=False,category="invalid",error="请选择有效的非空本地清单文件（256 KB 以内）")
        ext=Path(filename).suffix.lower() if filename else ".json"
        if ext==".md":
            return dict(valid=False,category="unsupported",
                        error="不支持直接安装任意 SKILL.md：缺少 Argoism 工作流所需的来源、提交摘要、适用项目、许可声明及可核验规则；平台不会执行其中任何钩子。请改用受支持的本地 Skill 清单（.json），或一键导入固定版 Stata for Economists。")
        if ext not in (".json",""):
            return dict(valid=False,category="unsupported",
                        error=f"不支持的文件类型（{ext}）：扩展中心仅接受声明式数据清单（.json / .argo.json），禁止直接导入可执行代码或压缩包。")
        try:
            raw=json.loads(content)
        except ValueError:
            return dict(valid=False,category="invalid",error="清单 JSON 解析失败，请检查语法格式。")
        if not isinstance(raw,dict):
            return dict(valid=False,category="invalid",error="扩展清单顶层必须为 JSON 对象。")
        try:
            rt.reject_hooks(raw)
        except Problem as e:
            return dict(valid=False,category="rejected",error=str(e),raw=raw)
        # Unwrap explicit action envelope if provided
        if raw.get("action")=="plugin" and isinstance(raw.get("manifest"),dict):
            obj=raw["manifest"]
            hint="plugin"
        elif raw.get("action")=="skill" and isinstance(raw.get("package"),dict):
            obj=raw["package"]
            hint="skill"
        else:
            obj=raw
            hint=None
        hooks_policy="仅解析声明式数据，已严格禁用一切导入钩子与脚本执行"
        # Detect SDK 2 manifest
        if hint is None and obj.get("api")==2:
            try:
                m=h_assets.package(obj)
            except (Problem,KeyError,TypeError,ValueError) as e:
                return dict(valid=False,category="invalid",sdk="SDK 2",error=str(e),raw=raw)
            current=h_assets.addons(s).get(m["id"])
            if current and current["manifest"]==m:
                return dict(valid=False,category="invalid",sdk="SDK 2",error="该 SDK 2 插件版本与当前已安装版本完全相同",raw=raw)
            versions=[r["body"]["manifest"] for r in s.history(h_assets.ADDON) if r["stream"]==m["id"]]
            if any(p!=m and p["version"]==m["version"] for p in versions):
                return dict(valid=False,category="invalid",sdk="SDK 2",error=f"同版本号 {m['version']} 内容冲突，请更新版本号后再安装",raw=raw)
            update_target=None
            if current:
                update_target=dict(id=m["id"],version=current["manifest"]["version"],
                                   summary=assets.summarize_diff(current["manifest"],m),
                                   structured_diff=assets.structured_diff(current["manifest"],m),
                                   impact=_extension_impact(s,kind="addon",addon_id=m["id"]),
                                   diff=assets.diff(current["manifest"],m))
            action_payload=dict(target="harness",body=dict(action="plugin",plugin=dict(
                action="install",manifest=m,id=m["id"],expected=digest(current))))
            return dict(valid=True,category="verifier" if m.get("tool")=="prove" else "compute",sdk="SDK 2",
                        preview=dict(id=m["id"],name=m["name"],version=m["version"],
                                     summary=f"列统计运算（{m['tool']}），视图 {m['view']}",
                                     author="外部 SDK 2 清单",source=filename or m["id"],
                                     license="仅本地只读分数统计",project="决策与列统计工作台",
                                     permissions=m["permissions"],dependencies=[f"{k}:{v}" for k,v in m["dependencies"].items()],
                                     dependency_status="可用（内置 RPN 解释器）",hooks_policy=hooks_policy),
                        update_target=update_target,action_payload=action_payload,raw=raw)
        # Detect SDK 3 plugin (Python adapter or standalone runtime provider)
        if hint=="plugin" or obj.get("api")==3 or "adapter" in obj or "runtime" in obj:
            try:
                rt.validate(obj)
                require("adapter" in obj or obj.get("kind")=="runtime","需要 Python 适配程序或独立运行提供者配置")
            except (Problem,KeyError,TypeError,ValueError) as e:
                return dict(valid=False,category="invalid",sdk="SDK 3",error=str(e),raw=raw)
            dep_status="可用"
            try:
                if obj.get("kind")=="runtime":
                    pinfo=rt.probe(ledger,obj)
                    dep_status=f"可用 · {pinfo['executable_name']} ({pinfo['probe_output']})"
                else:
                    rt.environment(ledger,obj)
                    dep_status="可用 · 独立科学 Python 沙箱"
            except Exception as e:
                dep_status=f"环境不可用：{str(e)[:120]}"
            existing=next((h for h in s.heads(PLUGIN) if h["body"]["manifest"]["name"]==obj["name"]),None)
            if existing and existing["body"]["manifest"]==obj:
                return dict(valid=False,category="invalid",sdk="SDK 3",error="该运行插件与当前已安装版本内容完全相同",raw=raw)
            update_target=None
            if existing:
                update_target=dict(id=existing["id"],version=f"V{existing['version']} ({existing['body']['manifest']['version']})",
                                   summary=assets.summarize_diff(existing["body"]["manifest"],obj),
                                   structured_diff=assets.structured_diff(existing["body"]["manifest"],obj),
                                   impact=_extension_impact(s,kind="plugin",stream_id=existing["stream"]),
                                   diff=assets.diff(existing["body"]["manifest"],obj))
            kind_label="独立运行提供者" if obj.get("kind")=="runtime" else "Python 隔离计算适配器"
            action_payload=dict(target="v3",body=dict(action="plugin",manifest=obj,
                                                       expected=existing["id"] if existing else "__new__"))
            return dict(valid=True,category="compute",sdk="SDK 3",
                        preview=dict(id=obj["name"],name=obj["name"],version=obj["version"],
                                     summary=obj.get("description") or f"{kind_label}（引擎 {obj['engine']}）",
                                     author=obj.get("author") or "本地外部提供者",
                                     source=filename or obj["name"],license=obj.get("license") or "本地受限执行",
                                     project="V3 计量研究",engine=obj["engine"],
                                     permissions=obj["permissions"],dependencies=obj["dependencies"],
                                     dependency_status=dep_status,hooks_policy=hooks_policy),
                        update_target=update_target,action_payload=action_payload,raw=raw)
        # Detect Local Skill package
        if hint=="skill" or obj.get("kind")=="skill" or all(k in obj for k in ("name","knowledge")):
            try:
                pack=assets.normalize_skill_package(obj)
            except (Problem,KeyError,TypeError,ValueError) as e:
                return dict(valid=False,category="invalid",sdk="Skill",error=str(e),raw=raw)
            existing=next((h for h in s.heads(SKILL)
                           if assets._skill_key(h["body"])==assets._skill_key(pack)),None)
            if existing and existing["body"]==pack:
                return dict(valid=False,category="invalid",sdk="Skill",error="该工作流 Skill 与当前已安装版本内容完全相同",raw=raw)
            update_target=None
            if existing:
                update_target=dict(id=existing["id"],version=f"V{existing['version']} ({existing['body'].get('version','1.0')})",
                                   summary=assets.summarize_diff(existing["body"],pack),
                                   structured_diff=assets.structured_diff(existing["body"],pack),
                                   impact=_extension_impact(s,kind="skill",stream_id=existing["stream"]),
                                   diff=assets.diff(existing["body"],pack))
            action_payload=dict(target="v3",body=dict(action="skill",package=obj,
                                                       expected=existing["id"] if existing else "__new__"))
            return dict(valid=True,category="skill",sdk="Skill",
                        preview=dict(id=pack["name"],name=pack["name"],version=pack["version"],
                                     summary=pack["description"],author=pack["author"],
                                     source=f"{pack['source']} @ {pack['commit'][:12]}",
                                     license=pack["license"],project=pack["project"],
                                     permissions=pack["permissions"],
                                     dependencies=[f"检查项: {', '.join(pack['checks'])}"],
                                     rules=[r.get("title") or r.get("id") for r in pack.get("rules",[])],
                                     dependency_status="可用（纯文本工作流与核验规则）",
                                     hooks_policy=hooks_policy),
                        update_target=update_target,action_payload=action_payload,raw=raw)
        return dict(valid=False,category="unsupported",error="无法识别的扩展清单结构：请确认包含 api: 2 / api: 3 或有效的 Skill 清单字段。",raw=raw)


@router.get("/update/{id}")
def update(id:str,request:Request,authorization:Authorization=None):
    with request.app.state.ledger.connection() as sql:
        s=Records(sql,owner(identity(sql,authorization)))
        old=s.get(id,SKILL)
        require(assets._is_upstream_skill(old["body"]),"请选择预置上游工作流")
        new=checked(assets.upstream)
        return dict(
            old_version=old["body"].get("version"),
            new_version=new.get("version"),
            summary=assets.summarize_diff(old["body"],new),
            structured_diff=assets.structured_diff(old["body"],new),
            impact=_extension_impact(s,kind="skill",stream_id=old["stream"]),
            diff=assets.diff(old["body"],new),
            expected=digest(new),
            expected_version=old["id"],
        )


@router.post("/preflight")
def preflight(body:dict,request:Request,authorization:Authorization=None):
    from argoism.access import effective_grant,session_for
    from argoism.datasets import load_snapshot
    ledger=request.app.state.ledger
    with ledger.connection() as sql:
        actor=owner(identity(sql,authorization))
        session_for(sql,actor,body["session_id"])
        effective_grant(sql,actor,body["session_id"],body["grant_id"],body["snapshot_id"],"compute")
        _,_,manifest=load_snapshot(sql,actor,body["snapshot_id"])
        columns={c.physical_name:c for c in manifest.columns}
        return dict(status="BLOCKED",requires=["V3 import","V3 twfe","local approval","separate disclosure"],
                    missing=[k for k in assets.panel.FIELDS if k not in columns],
                    review=[k for k in assets.panel.FIELDS if k in columns and
                            (not columns[k].unit or columns[k].physical_type=="string")],
                    key=manifest.key_fields==["code","year"])


@router.post("/preview")
def preview(body:dict,request:Request,authorization:Authorization=None):
    ledger=request.app.state.ledger
    with ledger.connection() as sql:
        p=checked(flow.request_plan,ledger,Records(sql,owner(identity(sql,authorization))),body)
        return dict(plan=p,expected=digest(p))


@router.post("")
def write(body:dict,request:Request,key:Key,authorization:Authorization=None):
    ledger=request.app.state.ledger
    with ledger.connection(write=True) as sql:
        actor=identity(sql,authorization)
        s=Records(sql,actor)
        action=body.get("action")
        require(isinstance(action,str),"缺少操作",422)
        if actor.kind!="owner":
            require(action in ("submit","pause","resume","cancel"),"无此操作权限",403)
            flow.allowed(s,*flow.load(s,body["run"]))
        def apply(op):
            if action=="approve":
                plan=flow.request_plan(ledger,s,body["request"])
                require(digest(plan)==body["expected"],"运行依赖变化，请重新冻结")
                r=flow.approve(s,plan)
            elif action in ("submit","pause","resume","guide","revoke","cancel"):
                r=flow.change(s,body)
            elif action=="close":
                old=assets.active(s,body["id"],INPUT)
                r=s.append(INPUT,dict(old["body"],expires=now()),old["stream"],old["id"])["id"]
            else:
                r=assets.modify(s,body,ledger=ledger)["id"]
            audit(sql,actor,"research."+action,r,op,dict(hash=digest(body)))
            return dict(id=r)
        return checked(journal,sql,actor.id,"research.write",key,body,apply)


def projection(s,p,b):
    flow.allowed(s,p,b)
    nodes={}
    for k,n in b["nodes"].items():
        diagnosis=n.get("error","")
        nodes[k]=dict(state=n["state"],attempt=n["attempt"],parent=n.get("latest"),
                      diagnosis=diagnosis if diagnosis.startswith(("Stata r(","Python ·")) else
                      ("未取得有效结果" if diagnosis else ""),notes=n["instructions"])
    workflow=s.get(p["skill"],SKILL)["body"] if p.get("skill") else {"checks":[],"guidance":None,"rules":[]}
    method_name=s.get(p["method"],METHOD)["body"]["name"] if p.get("method") else "自由探索"
    data=dict(phase=b["phase"],nodes=nodes,design=p["design"],fields=p["columns"],limits=p["limits"],
              tools=p["tools"],skill=workflow["checks"],
              workflow=workflow.get("guidance") or workflow.get("knowledge"),
              skill_rules=[dict(id=r["id"],title=r["title"],summary=r["summary"],rule_version=r.get("rule_version"))
                           for r in workflow.get("rules",[])],
              method=method_name,goal=p["goal"],
              budget_exhausted=b.get("budget_exhausted",False),terminal_reason=b.get("terminal_reason"),
              remaining_attempts={k:max(0,p["limits"]["attempts"]-n["attempt"]) for k,n in b["nodes"].items()})
    sv=(b.get("summary") or {}).get("skill_verification",{})
    if p.get("capability")==asset_twfe.CAPABILITY:
        tw_proj=asset_twfe.project_twfe_summary(b.get("summary"))
        if tw_proj:
            data["twfe_summary"]=tw_proj
            data["slope_blocked"]=bool(tw_proj.get("quarantined"))
            if tw_proj.get("quarantined"):
                data["remediation"]=tw_proj.get("headline_reason")
        data["capability"]=asset_twfe.CAPABILITY
        data["field_mapping"]=(p.get("asset_twfe") or {}).get("field_mapping")
        tw_full=(b.get("summary") or {}).get("asset_twfe") or {}
        if (b["phase"]=="complete" and tw_full.get("match") is True and tw_full.get("reportable") is True
                and tw_full.get("quarantined") is not True and sv.get("status")=="verified"):
            st_meta=(tw_full.get("metadata") or {}).get("stata") or {}
            st_g=st_meta.get("G")
            if asset_twfe._is_int_exact(st_g) and st_g>=p["min_clusters"]:
                data["aggregate"]=dict(
                    N=st_meta["N"],G=st_g,
                    primary_engine=tw_full.get("primary_engine") or "历史未标注",
                    estimates=tw_full.get("merged_estimates"),
                )
        return data
    dc=research_checks.project_checks((b.get("summary") or {}).get("declarative_checks"))
    if dc:
        data["declarative_checks"]=dc
    if (b.get("summary") or {}).get("slope_blocked"):
        data["slope_blocked"]=True
        data["remediation"]=(b.get("summary") or {}).get("remediation")
    if (b["phase"]=="complete" and p["pilot"] and b["summary"].get("replication")=="一致"
            and sv.get("status")=="verified"):
        stats=s.get(nodes["Python"]["parent"],ATTEMPT)["body"]["result"]["payload"]
        if stats["G"]>=p["min_clusters"]:
            data["aggregate"]={k:stats[k] for k in ("N","G","estimates")}
    return data


@router.get("/{id}")
def detail(id:str,request:Request,authorization:Authorization=None):
    with request.app.state.ledger.connection() as sql:
        s=Records(sql,identity(sql,authorization))
        p,b=flow.load(s,id)
        if s.actor.kind!="owner":
            return projection(s,p,b)
        attempts=[s.get(a,ATTEMPT) for a in b["attempts"]]
        results={a["body"]["node"]:a["body"]["result"] for a in attempts}
        if p["proof"] and b.get("summary"):
            try:
                lean_on=h_assets.addons(s).get("economics.lean",{}).get("enabled",True)
                valid=(lean_on and p["proof"]==rt.verifier() and p["code"]==flow.code()
                       and s.current(s.get(p["method"],METHOD))
                       and b.get("nodes",{}).get("lean",{}).get("state")=="done")
            except (OSError,ValueError,Problem):
                valid=False
            if not valid:
                b["summary"]["proof"]="过期 · 仅历史证明"
        hist_contradictions,hist_msg=research_checks.audit_historical_run(p,b,results)
        if hist_contradictions and b.get("summary"):
            b["summary"]=dict(b["summary"])
            b["summary"]["contract"]="旧记录口径冲突"
            b["summary"]["historical_conflict"]=True
            b["summary"]["slope_blocked"]=True
            if isinstance(b["summary"].get("declarative_checks"),dict):
                dc_copy=dict(b["summary"]["declarative_checks"])
                dc_copy["pass_status"]="旧记录口径冲突"
                dc_copy["consistency_mismatch"]=True
                dc_copy["contradictions"]=hist_contradictions
                dc_copy["reason"]=hist_msg
                b["summary"]["declarative_checks"]=dc_copy
        elif isinstance(b.get("summary"),dict) and not p.get("pilot") and b.get("phase")=="complete":
            dc_old=b["summary"].get("declarative_checks")
            if isinstance(dc_old,dict) and dc_old.get("covered") and not isinstance(dc_old.get("execution_verification"),dict):
                b["summary"]=dict(b["summary"])
                dc_copy=dict(dc_old)
                dc_copy["historical_partial_evidence"]=True
                dc_copy["numeric_verified"]=False
                dc_copy["numeric_status"]="数值未复核"
                b["summary"]["declarative_checks"]=dc_copy
        dataset_status=None
        if p.get("source_kind")=="asset" and p.get("asset"):
            ab=p["asset"]
            head=sql.execute("SELECT snapshot_id FROM dataset_heads WHERE dataset_id=?",(ab["dataset_id"],)).fetchone()
            latest_ver=None
            if head:
                hrow=sql.execute("SELECT version FROM dataset_snapshots WHERE id=?",(head[0],)).fetchone()
                latest_ver=hrow[0] if hrow else None
            dataset_status=dict(
                dataset_id=ab["dataset_id"],dataset_name=ab["dataset_name"],
                frozen_snapshot_id=ab["snapshot_id"],frozen_version=ab["snapshot_version"],
                latest_snapshot_id=head[0] if head else None,latest_version=latest_ver,
                is_head=bool(head and head[0]==ab["snapshot_id"]),
                key_fields=ab["key_fields"],key_types=ab.get("key_types"),
                allowed_columns=ab["allowed_columns"],
                key_filters=(ab.get("selector") or {}).get("key_filters",[]),
                view_hash=ab["view_hash"],materialized_rows=ab["materialized_rows"],
            )
        method_rec=assets.annotate_method(s.get(p["method"],METHOD),s.current(s.get(p["method"],METHOD)),s=s) if p.get("method") else None
        skill_rec=s.get(p["skill"],SKILL) if p.get("skill") else None
        return dict(id=id,plan=p,state=b,events=b["events"],attempts=attempts,
                    method_record=method_rec,skill_record=skill_rec,
                    dataset_status=dataset_status,
                    historical_mismatch_notice=hist_msg,
                    results=results)
