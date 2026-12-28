"""Frozen scope, authorization and durable attempts for V3. No automatic acceptance."""
from concurrent.futures import ThreadPoolExecutor
import logging
import re
import threading

from argoism.core import canonical, digest, now, sha, uid, Problem
from argoism.datasets import load_snapshot
from argoism.mixed_records import Records
from argoism.study_service import actor_for, append, require
from argoism import access, harness_assets as h_assets, research_asset_twfe as asset_twfe, research_checks as checks_mod, research_runtime as rt, research_panel as panel
from argoism.research_assets import (SKILL,METHOD,PLUGIN,INPUT,PLAN,STATE,ATTEMPT,
                                     snapshot,active,diff,UPSTREAM,PIN,code_digest,materialize_asset_grant)


def code():
    return code_digest()


def _norm_value(v):
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, list):
        return [_norm_value(x) for x in v]
    if isinstance(v, dict):
        return {str(k).strip(): _norm_value(val) for k, val in v.items() if val is not None}
    return v


def _norm_design(d):
    if not isinstance(d, dict):
        return {}
    return {str(k).strip(): _norm_value(v) for k, v in d.items() if v is not None}


def _collect_strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, list):
        for item in obj:
            yield from _collect_strings(item)
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _collect_strings(v)


def _src_digests(src):
    if not isinstance(src, str) or not src.strip():
        return []
    # Normalize CRLF/CR to LF strictly for incompatible-source comparison; preserve internal indentation & raw bytes elsewhere.
    norm = src.replace("\r\n", "\n").replace("\r", "\n")
    return sorted({
        sha(src.encode()),
        sha(src.strip().encode()),
        sha(norm.encode()),
        sha(norm.strip().encode()),
    })


def _design_diffs(bd, md, *, method_assumptions=None, tools=None, impl_keys=None):
    bd_n = _norm_design(bd)
    md_n = _norm_design(md)
    diffs = []
    if bd_n.get("estimator") != md_n.get("estimator"):
        diffs.append("估计量")
    if bd_n.get("outcome") != md_n.get("outcome"):
        diffs.append("因变量")
    if bd_n.get("sample") != md_n.get("sample"):
        diffs.append("样本条件")
    assump_target = method_assumptions if method_assumptions is not None else md_n.get("assumptions", "")
    if bd_n.get("assumptions", "").strip() != assump_target.strip() or (
            "assumptions" in md_n and bd_n.get("assumptions") != md_n.get("assumptions")):
        diffs.append("分析前提")
    extra_keys = (set(bd_n) | set(md_n)) - {"estimator", "outcome", "sample", "assumptions"}
    if any(bd_n.get(k) != md_n.get(k) for k in extra_keys):
        diffs.append("结构化设计字段")
    if tools is not None and impl_keys is not None:
        if not all(k in impl_keys for k in tools):
            diffs.append("执行引擎")
    return diffs


def _collect_run_sources(s, run_id):
    p_plan = s.get(run_id, PLAN)["body"]
    p_state = s.latest(STATE, run_id)["body"]
    collected = {}
    for tool_k in p_plan.get("tools", {}):
        digs = set()
        for src in (
            (p_plan.get("programs") or {}).get(tool_k),
            (p_state.get("nodes") or {}).get(tool_k, {}).get("source"),
        ):
            digs.update(_src_digests(src))
        for aid in p_state.get("attempts", []):
            att = s.get(aid, ATTEMPT)["body"]
            if att.get("node") == tool_k:
                digs.update(_src_digests((att.get("job") or {}).get("source")))
        if digs:
            collected[tool_k] = sorted(digs)
    if p_plan.get("method") and p_plan.get("method_binding") in ("pilot", "reused"):
        try:
            pm = s.get(p_plan["method"], METHOD)["body"]
            for tool_k, src in (pm.get("implementations") or {}).items():
                if tool_k in p_plan.get("tools", {}):
                    merged = set(collected.get(tool_k, [])) | set(_src_digests(src))
                    if merged:
                        collected[tool_k] = sorted(merged)
        except Problem:
            pass
    return collected


def _build_frozen_binding(s, design, tools, method_rec, parent_id, parent_plan):
    m = method_rec["body"] if method_rec else None
    method_diffs = []
    method_impl_digests = {}
    if m and m.get("design") and m.get("implementations"):
        if m["status"] != "registered":
            method_diffs = _design_diffs(
                design, m["design"],
                method_assumptions=m.get("assumptions"),
                tools=tools,
                impl_keys=set(m["implementations"]),
            )
        else:
            ref_design = {k: m["design"][k] for k in ("estimator", "outcome", "sample") if k in m["design"]}
            method_diffs = _design_diffs(
                design, ref_design,
                method_assumptions=m.get("assumptions"),
                tools=tools,
                impl_keys=set(m["implementations"]),
            )
        method_impl_digests = {k: _src_digests(v) for k, v in m["implementations"].items() if v}
    parent_diffs = []
    parent_source_digests = {}
    if parent_plan:
        parent_diffs = _design_diffs(
            design, parent_plan.get("design"),
            method_assumptions=parent_plan.get("assumptions"),
            tools=tools,
            impl_keys=set(parent_plan.get("tools", {})),
        )
        parent_source_digests = _collect_run_sources(s, parent_id)
    return dict(
        method_id=method_rec["id"] if method_rec else None,
        method_design=m.get("design") if m else None,
        method_assumptions=m.get("assumptions") if m else None,
        method_diffs=method_diffs,
        method_impl_digests=method_impl_digests,
        parent_id=parent_id,
        parent_design=parent_plan.get("design") if parent_plan else None,
        parent_diffs=parent_diffs,
        parent_source_digests=parent_source_digests,
    )


def _fallback_binding_for_plan(s, p):
    method_rec = s.get(p["method"], METHOD) if p.get("method") else None
    parent_plan = s.get(p["parent"], PLAN)["body"] if p.get("parent") else None
    return _build_frozen_binding(s, p["design"], list(p.get("tools", {})), method_rec, p.get("parent"), parent_plan)


def validate_program_consistency(binding_ctx, tool_k, src, *, method_binding=None, frozen_programs=None, s=None):
    if method_binding == "reused" and frozen_programs is not None and src != frozen_programs.get(tool_k):
        require(False, "原样复用研究不可在重试或补交中替换程序；请通过「关联新规格」另建派生规格")
    cand_digests = set(_src_digests(src))
    if not cand_digests:
        return
    m_diffs = binding_ctx.get("method_diffs") or []
    m_impls = binding_ctx.get("method_impl_digests") or {}
    m_digests_for_tool = set(m_impls.get(tool_k) or [])
    if m_diffs and s is not None and binding_ctx.get("method_id"):
        try:
            frozen_m = s.get(binding_ctx["method_id"], METHOD)["body"]
            m_digests_for_tool.update(_src_digests((frozen_m.get("implementations") or {}).get(tool_k)))
        except Problem:
            pass
    if m_diffs and m_digests_for_tool and (cand_digests & m_digests_for_tool):
        require(
            False,
            f"研究规格已变更（{'、'.join(m_diffs)}），禁止提交与原方法冻结实现相同的旧程序（无参数映射）；请针对新规格重新编写程序",
        )
    p_diffs = binding_ctx.get("parent_diffs") or []
    p_srcs = dict(binding_ctx.get("parent_source_digests") or {})
    if p_diffs and s is not None and binding_ctx.get("parent_id"):
        try:
            live_parent_srcs = _collect_run_sources(s, binding_ctx["parent_id"])
            for tk, digs in live_parent_srcs.items():
                p_srcs[tk] = sorted(set(p_srcs.get(tk, [])) | set(digs))
        except Problem:
            pass
    if p_diffs and tool_k in p_srcs and (cand_digests & set(p_srcs[tool_k])):
        require(
            False,
            f"研究规格相对父运行已变更（{'、'.join(p_diffs)}），禁止沿用父运行旧程序；请针对新规格重新编写程序",
        )


def request_plan(ledger,s,b,*,r5_admission_id=None,r5_pilot_run_id=None,allow_test_only_policy=False):
    require(not set(b)-{"batch","asset","method","skill","goal","mode","design","seconds","attempts","lean",
                        "tools","programs","delegate","parent","destination","project","binding","check_binding",
                        "field_mapping"},"存在未批准选项")
    has_batch=bool(b.get("batch"))
    has_asset=bool(b.get("asset"))
    require(has_batch ^ has_asset,"请在「内置练习批次」与「获准数据资产」中二选一，不可混用或同时为空")
    pilot=b["mode"]=="pilot"
    is_asset_twfe=b["mode"]==asset_twfe.MODE
    require(pilot or is_asset_twfe or b["mode"]=="explore","不支持该运行能力")
    if r5_admission_id is not None and not is_asset_twfe:
        raise Problem(403,"REAL_ADMISSION_SCOPE_MISMATCH","真实公开 A0 定向准入仅限 asset_twfe.v1 面板试验")
    asset_binding=None
    col_types={}
    mat=None
    if has_asset:
        require(not pilot,"固定子试验仅限内置 SPEC-01 合成练习，获准资产请使用受控或探索模式")
        require(s.actor.kind=="owner","需要研究空间所有者创建资产研究计划")
        mat=materialize_asset_grant(
            ledger,s,s.actor,b["asset"],
            r5_admission_id=r5_admission_id if is_asset_twfe else None,
            allow_test_only_policy=allow_test_only_policy if is_asset_twfe else False,
        )
        raw=mat["payload_bytes"]
        source_kind="asset"
        batch=None
        batch_cols=list(mat["allowed_columns"])
        key_fields=list(mat["key_fields"])
        key_types=list(mat["key_types"])
        col_types={c["name"]:c["physical_type"] for c in mat["column_meta"]}
        snapshot_id=mat["snapshot_id"]
        snapshot_ver=mat["manifest"].version
        view_hash=mat["view_hash"]
        expires_at=mat["grant_expires_at"]
        asset_binding=dict(
            session_id=mat["session_id"],grant_id=mat["grant_id"],snapshot_id=snapshot_id,
            dataset_id=mat["dataset"]["id"],dataset_name=mat["dataset"]["name"],
            snapshot_version=snapshot_ver,manifest_hash=mat["manifest_hash"],
            dictionary_hash=mat["dictionary_hash"],key_fields=key_fields,key_types=key_types,
            allowed_columns=batch_cols,selector=mat["selector"],
            grant_selector_json=mat["grant_selector_json"],grant_expires_at=expires_at,
            view_hash=view_hash,materialized_rows=mat["count"],
            execution_policy=mat["execution_policy"],
        )
    else:
        require(not is_asset_twfe,"资产双向固定效应仅支持从已授权数据资产发起")
        batch=active(s,b["batch"],INPUT)["body"]
        require(batch["expires"]>now() and b.get("destination","local")=="local","入库许可已失效或目标端未授权")
        raw=snapshot(ledger,s,batch)
        source_kind="batch"
        batch_cols=batch.get("columns") or panel.FIELDS
        key_fields=list(panel.DESIGN.get("key_fields") or ["code","year"])
        key_types=["integer","integer"]
        col_types={k:("integer" if k in key_fields else "decimal") for k in batch_cols}
        snapshot_id=batch.get("snapshot_id")
        snapshot_ver=1
        view_hash=None
        expires_at=batch["expires"]
    binding_req=b.get("binding")
    require(binding_req in (None,"pilot","asset_twfe","reused","derived","inspiration_only"),"方法绑定方式无效")
    method=active(s,b["method"],METHOD) if b.get("method") else None
    require(method is not None or (not pilot and not is_asset_twfe),"固定双向固定效应必须指定已登记方法")
    m=method["body"] if method else None
    skill=active(s,b["skill"],SKILL) if b.get("skill") else None
    require(skill is not None or (not pilot and not is_asset_twfe),"固定双向固定效应必须绑定固定工作流")
    cb_raw=b.get("check_binding")
    check_binding=None
    canonical_spec=None
    canonical_spec_digest=None
    if cb_raw is not None:
        require(isinstance(cb_raw,dict) and set(cb_raw)<={
            "mode","outcome","exposure","controls","controls_role","sample_filter","estimator",
            "template","template_id","spec_digest","calc_spec_digest","key_fields","key_types",
            "estimator_id","estimator_version"
        },"研究参数检查绑定格式无效")
        cb_mode=str(cb_raw.get("mode") or "controlled_a0").strip()
        require(cb_mode in ("controlled_a0","declared"),"不支持的检查绑定模式")
        cb_out=str(cb_raw.get("outcome") or "").strip()
        cb_exp=str(cb_raw.get("exposure") or "").strip()
        cb_ctrls=[str(c).strip() for c in (cb_raw.get("controls") or []) if str(c).strip()]
        cb_ctrls_role="complete_case_filter_only" if cb_ctrls else "none"
        require(cb_out and cb_exp and cb_out in batch_cols and cb_exp in batch_cols and all(c in batch_cols for c in cb_ctrls),
                "检查参数绑定的变量不在当前授权数据列范围内")
        require(cb_out!=cb_exp,"因变量与解释变量不能为同一字段")
        cb_filter=str(cb_raw.get("sample_filter") or "").strip()
        f_spec,f_err=checks_mod.parse_sample_filter(cb_filter)
        require(not f_err,f_err or "样本过滤条件无效")
        if f_spec:
            require(f_spec["column"] in batch_cols,f"样本过滤列 {f_spec['column']} 不在授权数据列范围内")
        cb_est=str(cb_raw.get("estimator") or (b.get("design") or {}).get("estimator") or "Sen slope").strip()
        if cb_mode=="controlled_a0":
            require(cb_est in checks_mod.ALLOWED_CONTROLLED_ESTIMATORS,
                    f"首版受控探索模板仅支持单变量 Sen slope（Sen 斜率 1.0），不支持「{cb_est}」")
            est_id_cb,est_ver_cb=checks_mod.canonical_estimator(cb_est)
            if cb_raw.get("estimator_id") is not None:
                require(str(cb_raw["estimator_id"]).strip()==est_id_cb,"检查绑定方法 ID 与 Sen 斜率 1.0 不一致")
            if cb_raw.get("estimator_version") is not None:
                require(str(cb_raw["estimator_version"]).strip()==est_ver_cb,"检查绑定方法版本与 1.0 不一致")
            cb_tpl=cb_raw.get("template_id") if cb_raw.get("template_id") is not None else cb_raw.get("template")
            if cb_tpl is not None:
                require(str(cb_tpl).strip()==checks_mod.CONTROLLED_TEMPLATE_ID,"检查绑定模板标识无效")
            if cb_raw.get("key_fields") is not None:
                require(list(cb_raw["key_fields"])==key_fields,"检查绑定主键列与数据资产实际主键不一致")
            if cb_raw.get("key_types") is not None:
                require(list(cb_raw["key_types"])==key_types,"检查绑定主键类型与数据资产实际类型不一致")
            if cb_raw.get("controls_role") is not None:
                require(cb_raw["controls_role"]==cb_ctrls_role,"检查绑定控制字段角色与实际结构不符")
        check_binding=dict(mode=cb_mode,outcome=cb_out,exposure=cb_exp,
                           controls=cb_ctrls,controls_role=cb_ctrls_role,sample_filter=cb_filter,estimator=cb_est)
    workflow=skill["body"] if skill else {"checks":[],"rules":[],"guidance":None,"project":"*"}
    if skill:
        require(workflow["project"] in ("*",b.get("project","SPEC-01")),"工作流不适用此项目")
    method_binding="none"
    inherited_programs={}
    req_progs_raw=b.get("programs")
    req_progs=req_progs_raw if isinstance(req_progs_raw,dict) else {}
    require(b["goal"].strip() and type(b["seconds"]) is int and 2<=b["seconds"]<=120 and
            type(b["attempts"]) is int and 1<=b["attempts"]<=4,"目标或资源预算无效")
    require(1<=len(b["tools"])<=3,"限 1–3 条计算分支")
    parent_plan=s.get(b["parent"],PLAN)["body"] if b.get("parent") else None
    frozen_binding=None
    resource_estimate=None
    asset_twfe_spec=None
    plan_design=b.get("design")
    if pilot:
        require(has_batch and batch.get("scope")!="import.custom_synthetic","固定子试验仅限 SPEC-01 标准合成数据批")
        require(binding_req in (None,"pilot"),"固定子试验不支持自定义绑定模式")
        require(b.get("design")==panel.DESIGN and m["status"]=="registered"
                and workflow["source"]==UPSTREAM and workflow.get("commit")==PIN and workflow.get("pinned")
                and workflow["checks"]==["xtreg","log","table"]
                and any(r.get("id")=="log-verification-protocol:no-log-no-claim" for r in workflow.get("rules",[])),
                "试验口径或工作流不匹配")
        require(b["tools"]==["Stata","Python"] and not b.get("programs") and b["attempts"]==1,
                "子试验仅一次受理，复算另计")
        if b.get("lean"):
            require(h_assets.addons(s).get("economics.lean",{}).get("enabled",True),
                    "Lean 4 验证插件已在扩展中心停用，不能启用证明")
        method_binding="pilot"
        inherited_programs={k:m["implementations"][k] for k in b["tools"]}
    elif is_asset_twfe:
        require(has_asset,"资产双向固定效应仅限获准数据资产")
        require(binding_req in (None,"asset_twfe","pilot"),"资产双向固定效应不支持自定义绑定模式")
        require(b.get("design") is None or b.get("design")==panel.DESIGN,"固定资产双向固定效应不允许修改冻结规格")
        require(not b.get("lean"),"本期资产双向固定效应不含 Lean 证明任务")
        require(not b.get("check_binding"),"资产双向固定效应使用专用冻结契约，不接受 Sen check_binding")
        require(m["status"]=="registered" and m.get("design")==panel.DESIGN
                and workflow["source"]==UPSTREAM and workflow.get("commit")==PIN and workflow.get("pinned")
                and workflow["checks"]==["xtreg","log","table"]
                and any(r.get("id")=="log-verification-protocol:no-log-no-claim" for r in workflow.get("rules",[])),
                "方法或固定工作流 (Stata for Economists @89559254) 不匹配")
        require(b["tools"]==["Stata","Python"] and not b.get("programs") and b["attempts"]==1,
                "固定双引擎资产试验仅一次受理，主估计与复算各执行一次")
        require(b.get("destination","local")=="local","仅允许本机 (local) 目的地执行")
        field_mapping,mapping_detail=asset_twfe.resolve_mapping(
            mat["column_meta"],key_fields,key_types,b.get("field_mapping"),
        )
        try:
            canon_bytes,entity_map,raw_rows=asset_twfe.build_engine_projection(
                raw,field_mapping,key_fields,key_types,
            )
        except ValueError as err:
            raise Problem(409,"ASSET_TWFE_INPUT_INVALID",str(err)) from err
        resource_estimate=asset_twfe.estimate_sample(canon_bytes)
        custom_aliases=[d["role"] for d in mapping_detail if d.get("is_custom_alias")]
        missing_units=[d["source_col"] for d in mapping_detail if d.get("unit_missing")]
        asset_twfe_spec=dict(
            spec_version=asset_twfe.SPEC_VERSION,
            template_id=asset_twfe.TEMPLATE_ID,
            field_mapping=field_mapping,
            mapping_detail=mapping_detail,
            custom_aliases=custom_aliases,
            missing_units=missing_units,
            outcome_source=field_mapping["outcome"],
            exposure_source=field_mapping[panel.X],
            entity_map=entity_map,
            canonical_input_sha256=sha(canon_bytes),
            raw_rows=raw_rows,
            sample_estimate=resource_estimate,
            tolerance=dict(atol=asset_twfe.ATOL,rtol=asset_twfe.RTOL),
        )
        plan_design=panel.DESIGN
        method_binding="asset_twfe"
        inherited_programs={"Stata":asset_twfe.program("do"),"Python":asset_twfe.program("py")}
    else:
        require(isinstance(b["design"],dict) and all(isinstance(b["design"].get(k),str) and
            b["design"][k].strip() for k in ("sample","estimator","outcome","assumptions")),"请先登记探索规格")
        require(not b.get("lean"),"无对应证明义务")
        design_text=" ".join(_collect_strings(b["design"])).lower()
        require("soe" not in re.findall(r"[a-z_]+",design_text),"禁止使用未获准字段 soe")
        d_flt=str(b["design"].get("sample_filter") or "").strip()
        df_spec,df_err=checks_mod.parse_sample_filter(d_flt)
        require(not df_err,df_err or "样本过滤条件无效")
        if df_spec:
            require(df_spec["column"] in batch_cols,f"样本过滤列 {df_spec['column']} 不在授权数据列范围内")
        d_out=b["design"]["outcome"].strip()
        d_exp=str(b["design"].get("exposure") or "").strip()
        if d_exp:
            require(d_out!=d_exp,"因变量与解释变量不能为同一字段")
        d_ctrls=[str(c).strip() for c in (b["design"].get("controls") or []) if str(c).strip()]
        d_est=b["design"]["estimator"].strip()
        if check_binding is not None:
            require(d_out==check_binding["outcome"],"声明因变量与检查绑定参数不一致，请重新带入受控模板")
            require((not d_exp and check_binding["mode"]!="controlled_a0") or d_exp==check_binding["exposure"],
                    "声明解释变量与检查绑定参数不一致，请重新带入受控模板")
            require(d_ctrls==check_binding["controls"],"声明控制字段与检查绑定参数不一致")
            require(d_flt==check_binding["sample_filter"],"声明样本筛选条件与检查绑定参数不一致")
            require(d_est==check_binding["estimator"],"声明估计方法与检查绑定估计器不一致")
            if check_binding["mode"]=="controlled_a0":
                require(d_est in checks_mod.ALLOWED_CONTROLLED_ESTIMATORS,
                        f"首版受控探索模板仅支持单变量 Sen slope（Sen 斜率 1.0），不支持「{d_est}」")
                require(b["tools"]==["Python"],"受控 A0 探索模板仅支持 Python 分支执行")
                est_id,est_ver=checks_mod.canonical_estimator(d_est)
                controls_role="complete_case_filter_only" if d_ctrls else "none"
                design_obj=b["design"]
                if design_obj.get("estimator_id") is not None:
                    require(str(design_obj["estimator_id"]).strip()==est_id,
                            f"声明方法 ID「{design_obj['estimator_id']}」与当前支持方法「{est_id}」矛盾")
                if design_obj.get("estimator_version") is not None:
                    require(str(design_obj["estimator_version"]).strip()==est_ver,
                            f"声明方法版本「{design_obj['estimator_version']}」与当前版本「{est_ver}」矛盾")
                d_tpl=design_obj.get("template_id") if design_obj.get("template_id") is not None else design_obj.get("template")
                if d_tpl is not None:
                    require(str(d_tpl).strip()==checks_mod.CONTROLLED_TEMPLATE_ID,
                            f"声明模板「{d_tpl}」不在受控支持范围内")
                if design_obj.get("key_fields") is not None:
                    require(list(design_obj["key_fields"])==key_fields,"声明主键列与数据资产实际主键不一致")
                if design_obj.get("key_types") is not None:
                    require(list(design_obj["key_types"])==key_types,"声明主键类型与数据资产实际主键类型不一致")
                if design_obj.get("controls_role") is not None:
                    require(design_obj["controls_role"]==controls_role,"声明控制字段角色与结构化列表不一致")
                expected_sample_txt=checks_mod.canonical_sample_label(d_flt)
                require(design_obj["sample"].strip()==expected_sample_txt,
                        f"声明样本描述「{design_obj['sample']}」与结构化筛选条件「{expected_sample_txt}」冲突")
                numeric_types={"integer","decimal","float","number"}
                for cname in [d_out,d_exp,*d_ctrls]:
                    require(col_types.get(cname,"decimal") in numeric_types,
                            f"字段「{cname}」为非数值类型，无法用于受控数值斜率估计")
                resource_estimate=checks_mod.estimate_sen_resources(
                    raw,outcome=d_out,exposure=d_exp,controls=d_ctrls,
                    sample_filter=d_flt,key_fields=key_fields,key_types=key_types,
                )
                require(resource_estimate.get("ok"),
                        resource_estimate.get("reason") or "受控 Sen 斜率规模校验未通过")
                calc_dig=checks_mod.calc_spec_digest(
                    source_kind=source_kind,snapshot_id=snapshot_id,view_hash=view_hash,
                    outcome=d_out,exposure=d_exp,controls=d_ctrls,key_fields=key_fields,key_types=key_types,
                    sample_filter=d_flt,estimator=d_est,
                )
                canonical_spec=dict(
                    spec_version="r2.spec.v1",source_kind=source_kind,snapshot_id=snapshot_id,
                    snapshot_version=snapshot_ver,view_hash=view_hash,project=b.get("project","SPEC-01"),
                    skill_id=skill["id"] if skill else None,skill_version=skill["version"] if skill else None,
                    outcome=d_out,exposure=d_exp,controls=d_ctrls,controls_role=controls_role,
                    key_fields=key_fields,key_types=key_types,key_codec=checks_mod.KEY_CODEC_VERSION,
                    allowed_columns=list(batch_cols),sample_filter=d_flt,
                    missing_policy="complete_case_listwise_row_dedup",
                    estimator_id=est_id,estimator_version=est_ver,estimator_label=d_est,
                    engine="Python",template_id=checks_mod.CONTROLLED_TEMPLATE_ID,
                    calc_digest=calc_dig,
                )
                canonical_spec_digest=digest(canonical_spec)
                if cb_raw.get("calc_spec_digest") is not None:
                    require(cb_raw["calc_spec_digest"]==calc_dig,"计算口径摘要与受控参数不一致，请重新获取模板")
                if cb_raw.get("spec_digest") is not None:
                    require(cb_raw["spec_digest"]==canonical_spec_digest,"模板规格摘要与当前数据、项目、工作流或参数不一致，请重新预演")
                check_binding.update(
                    template_id=checks_mod.CONTROLLED_TEMPLATE_ID,estimator_id=est_id,
                    estimator_version=est_ver,key_fields=key_fields,key_types=key_types,
                    calc_spec_digest=calc_dig,spec_digest=canonical_spec_digest,
                )
        frozen_binding=_build_frozen_binding(s,b["design"],b["tools"],method,b.get("parent"),parent_plan)
        if m:
            if m.get("design") and m["status"]!="registered" and m.get("implementations"):
                md=_norm_design(m["design"])
                if md.get("outcome") in panel.FIELDS:
                    require(b["design"]["outcome"] in panel.FIELDS,
                            "所选因变量不在当前批准快照字段范围内")
                diffs=frozen_binding["method_diffs"]
                if binding_req=="inspiration_only":
                    method_binding="inspiration_only"
                elif not diffs:
                    replaced=any(k in req_progs and req_progs[k]!=m["implementations"][k] for k in b["tools"])
                    if replaced:
                        require(binding_req!="reused",
                                "已更换或置空执行程序，程序摘要与原方法冻结实现不一致，不得标为原样复用；请改用关联派生")
                        method_binding="derived"
                    else:
                        require(binding_req!="derived",
                                "当前规格与程序均与原方法一致，请直接选择原样复用，或修改规格与程序后再创建关联派生")
                        method_binding="reused"
                        inherited_programs={k:m["implementations"][k] for k in b["tools"]}
                else:
                    require(binding_req!="reused",
                            f"研究规格已变更（{'、'.join(diffs)}），原方法无可执行参数映射，禁止原样复用旧程序；请改用「关联派生」或「仅供参考」，编写适配新规格的新程序后预演")
                    for k in b["tools"]:
                        if k not in req_progs:
                            require(binding_req=="derived" and bool(b.get("delegate")),
                                    f"研究规格已变更（{'、'.join(diffs)}），原方法仅针对原规格冻结（无可执行参数映射）；请改用「关联派生」另建规格并编写适配新规格的新程序（或显式留空待受托提交）后预演")
                    method_binding="derived"
            else:
                require(binding_req!="reused","所选方法为内置试点基准或缺少冻结规格，探索模式不能标为原样复用")
                method_binding="derived" if binding_req=="derived" else "inspiration_only"
        else:
            require(binding_req!="reused","未选择基准方法时不能标为原样复用")
            method_binding="derived" if (binding_req=="derived" or b.get("parent")) else "none"
    tools,env,programs={}, {}, {}
    for k in b["tools"]:
        manifest=rt.DEFAULTS.get(k) or active(s,k,PLUGIN)["body"]["manifest"]
        require(k not in tools,"重复分支")
        tools[k]=manifest
        env[k]=rt.environment(ledger,manifest)
        src=req_progs[k] if k in req_progs else inherited_programs.get(k)
        if not pilot and check_binding and check_binding.get("mode")=="controlled_a0" and not b.get("delegate"):
            require(isinstance(src,str) and bool(src.strip()),"受控探索缺少匹配的执行程序")
        if src:
            if not pilot and not is_asset_twfe and frozen_binding:
                validate_program_consistency(frozen_binding,k,src,method_binding=method_binding,s=s)
            if not pilot and not is_asset_twfe and check_binding and check_binding.get("mode")=="controlled_a0":
                expected_ctrl_src=checks_mod.controlled_a0_program(
                    outcome=canonical_spec["outcome"],exposure=canonical_spec["exposure"],
                    controls=canonical_spec["controls"],sample_filter=canonical_spec["sample_filter"],
                    estimator=canonical_spec["estimator_label"],key_fields=canonical_spec["key_fields"],
                    key_types=canonical_spec["key_types"],spec_digest=canonical_spec["calc_digest"],
                )
                require(checks_mod.normalize_eol(src)==checks_mod.normalize_eol(expected_ctrl_src),
                        "提交的执行程序与当前受控研究规格不匹配，请重新生成模板；或移除受控绑定改为自由探索")
            rt.prepare(manifest,src)
            programs[k]=src
        if pilot:
            require(src==panel.program("py" if k=="Python" else "do"),"固定程序已变更")
        if is_asset_twfe:
            require(src==asset_twfe.program("py" if k=="Python" else "do"),"资产 TWFE 固定程序已变更")
    require(set(b.get("programs",{}))<=set(tools),"程序越界")
    if b.get("delegate"):
        require(not s.sql.execute("SELECT 1 FROM delegations WHERE token_digest=?",(b["delegate"],)).fetchone(),
                "受托凭证只能绑定一个计划")
        require(re.fullmatch("[a-f0-9]{64}",b["delegate"]),"请提供本地受托令牌摘要")
    prior=s.history(PLAN)
    if pilot:
        require(not any(r["body"]["pilot"] and r["body"]["batch"]==b["batch"] for r in prior),
                "本批唯一规格已经受理，禁止改名重投")
    if is_asset_twfe:
        require(not any(r["body"].get("capability")==asset_twfe.CAPABILITY
                        and (r["body"].get("asset") or {}).get("snapshot_id")==snapshot_id
                        for r in prior),
                "该资产快照已受理固定双向固定效应规格，请使用另一获准数据快照或新建资产批次，不得改名绕过")
    proof=rt.verifier() if b.get("lean") else None
    plan_obj=dict(protocol=3,pilot=pilot,goal=b["goal"],source_kind=source_kind,
        batch=b.get("batch"),asset=asset_binding,
        spec=dict(binding=asset_binding if source_kind=="asset" else batch,environment=env),
        input=sha(raw),design=plan_design,design_digest=digest(plan_design),
        method=method["id"] if method else None,method_binding=method_binding,
        frozen_binding=frozen_binding,
        assumptions=m["assumptions"] if (m and method_binding in ("pilot","asset_twfe","reused")) else plan_design["assumptions"],
        skill=skill["id"] if skill else None,checks=workflow["checks"],skill_rules=workflow.get("rules",[]),
        tools=tools,programs=programs,program_digests={k:sha(v.encode()) for k,v in programs.items()},
        code=code(),
        capability=asset_twfe.CAPABILITY if is_asset_twfe else ("twfe.v1" if pilot else "program.explore.v1"),
        principal=b.get("delegate"),
        limits=dict(seconds=b["seconds"],attempts=b["attempts"],verification=int(pilot or is_asset_twfe),proofSeconds=45 if proof else 0),
        proof=proof,
        synthetic=bool(mat["synthetic"]) if has_asset else True,
        evidence_origin=mat.get("evidence_origin","synthetic") if has_asset else "synthetic",
        r5_admission_id=mat.get("r5_admission_id") if has_asset else None,
        r5_pilot_run_id=r5_pilot_run_id if is_asset_twfe else None,
        columns=batch_cols,key_fields=key_fields,key_types=key_types,
        destination="local",min_clusters=30,external=False,
        check_binding=check_binding,canonical_spec=canonical_spec,canonical_spec_digest=canonical_spec_digest,
        resource_estimate=resource_estimate,
        parent=b.get("parent"),seen=[r["id"] for r in prior if s.latest(STATE,r["id"])["body"]["attempts"]])
    if asset_twfe_spec is not None:
        plan_obj["asset_twfe"]=asset_twfe_spec
    return plan_obj


def event(s,r,b,verb,node="",note=""):
    b["events"].append(dict(seq=len(b["events"])+1,verb=verb,node=node,at=now(),note=note))
    append(s,STATE,r,b)


def approve(s,p,*,hold_for_r3=False):
    r=s.append(PLAN,p)["id"]
    plan_expires=p["asset"]["grant_expires_at"] if p.get("source_kind")=="asset" else p["spec"]["binding"]["expires"]
    principal=None
    if p["principal"]:
        principal,session=uid(),uid()
        ts=now()
        s.sql.execute("INSERT INTO principals VALUES (?,?,?,?,?,?,?,?)",
                      (principal,s.actor.namespace,"delegate","V3 local protocol","active",None,None,ts))
        s.sql.execute("INSERT INTO research_sessions VALUES (?,?,?,?,?,?,?,?)",
                      (session,s.owner,"V3 synthetic","require_confirm_each_run","active",1,ts,ts))
        s.sql.execute("INSERT INTO delegations VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (uid(),principal,s.owner,session,p["principal"],canonical(["research.v3"]),
                      ts,plan_expires,None,ts))
    nodes={k:dict(kind="computation",state="waiting" if k in p["programs"] else "external",
                  deps=[],attempt=0,instructions=[],source=p["programs"].get(k)) for k in p["tools"]}
    if p["proof"]:
        nodes["lean"]=dict(kind="computation",state="waiting",attempt=0,instructions=[],deps=[])
    initial_phase="held" if hold_for_r3 else "active"
    state=dict(phase=initial_phase,principal=principal,nodes=nodes,attempts=[],events=[],expires=plan_expires,
               held_for_r3=bool(hold_for_r3))
    event(s,r,state,"held" if hold_for_r3 else "approved",note=p["capability"]+" · "+digest(p))
    return r


def release_held(s,r,*,ledger=None):
    """Transition an R3-held run to active ONLY after R3 preflight & lock rechecks succeed."""
    p,b=load(s,r)
    require(b["phase"]=="held","运行不处于待放行状态",409)
    allowed(s,p,b,ledger=ledger)
    require(p["code"]==code(),"运行核心已变化，拒绝放行",409)
    b["phase"]="active"
    b["held_for_r3"]=False
    event(s,r,b,"released",note="R3 预检与许可复核通过，单次放行执行")
    return r


def allowed(s,p,b,*,ledger=None):
    if p.get("source_kind")=="asset":
        ab=p["asset"]
        require(b["expires"]>now() and b["phase"] not in ("revoked","expired","cancelled")
                and p["destination"]=="local"
                and p["capability"] in ("program.explore.v1",asset_twfe.CAPABILITY),"许可已失效",403)
        owner_actor=actor_for(s.sql,s.owner)
        grant=access.effective_grant(s.sql,owner_actor,ab["session_id"],ab["grant_id"],ab["snapshot_id"],"compute")
        require(grant["destination"]=="local" and grant["selector_json"]==ab["grant_selector_json"],"授权切片或范围已变更",403)
        ds_row,snap_row,manifest=load_snapshot(s.sql,owner_actor,ab["snapshot_id"])
        require(snap_row["manifest_hash"]==ab["manifest_hash"] and manifest.dictionary_hash==ab["dictionary_hash"],
                "资产快照已变化",403)
        if not p["synthetic"]:
            require(p.get("capability")==asset_twfe.CAPABILITY and bool(p.get("r5_admission_id")),
                    "真实公开 A0 许可已失效或缺少准入记录",403)
            from argoism import r5_contracts as r5c
            r5c.real_admission_policy_check(
                ledger,s.sql,s.owner,ds_row,manifest,
                snapshot_id=ab["snapshot_id"],manifest_hash=snap_row["manifest_hash"],
                admission_id=p.get("r5_admission_id"),required_action="compute",
            )
    else:
        batch=s.get(p["batch"],INPUT)
        require(s.current(batch) and p["spec"]["binding"]==batch["body"] and b["expires"]>now()
                and b["phase"] not in ("revoked","expired","cancelled") and p["destination"]=="local"
                and p["synthetic"] and p["capability"] in ("twfe.v1","program.explore.v1"),"许可已失效",403)
    # An explicit withdrawal takes effect even when an older version was pinned.
    refs=[(p["skill"],SKILL)] if p.get("skill") else []
    if p.get("method"):
        refs.append((p["method"],METHOD))
    refs.extend((k,PLUGIN) for k in p["tools"] if k not in rt.DEFAULTS)
    for key,kind in refs:
        head=s.latest(kind,s.get(key,kind)["stream"])["body"]
        require(head.get("enabled",True) and head.get("status")!="disabled","关联版本已停用",403)
    if b["principal"]:
        row=s.sql.execute("""SELECT 1 FROM delegations d JOIN principals a ON d.principal_id=a.id
            JOIN research_sessions t ON d.session_id=t.id WHERE a.id=? AND a.state='active'
            AND d.revoked_at IS NULL AND d.expires_at>? AND t.state='active' AND d.delegator_id=?""",
            (b["principal"],now(),s.owner)).fetchone()
        require(row,"委托已撤销",403)
    if s.actor.kind!="owner":
        require(s.actor.id==b["principal"] and "research.v3" in s.actor.scopes,"越权",403)


def load(s,r):
    return s.get(r,PLAN)["body"],s.latest(STATE,r)["body"]


def change(s,d,*,ledger=None):
    r=d["run"]
    p,b=load(s,r)
    op=d["action"]
    k=d.get("node","")
    if op=="revoke":
        require(s.actor.kind=="owner","需要负责人",403)
        b["phase"]="revoked"
    else:
        allowed(s,p,b,ledger=ledger)
        if op=="submit":
            node_item=b["nodes"].get(k)
            if (b.get("budget_exhausted") or b.get("terminal_reason")=="attempts_budget_exhausted"
                    or (node_item and node_item["attempt"]>=p["limits"]["attempts"])):
                raise Problem(409,"ATTEMPT_BUDGET_EXHAUSTED","尝试预算已用尽，不可继续提交")
        require(b["phase"] in ("active","held"),"本批已结束")
        if op=="cancel":
            b["phase"]="cancelled"
            b["held_for_r3"]=False
        elif b["phase"]=="held" and op in ("pause","resume"):
            pass  # Held run is already strictly blocked from executing until released by R3
        else:
            n=b["nodes"][k]
            state=n["state"]
            if op=="pause":
                require(state in ("waiting","running") and k!="lean","分支不可暂停")
                n.update(before=state,state="paused")
            elif op=="resume":
                require(state=="paused","分支未暂停")
                n["state"]=n.pop("before")
            elif op=="guide":
                require(d["note"].strip() and len(d["note"])<=500,"请填写批注")
                n["instructions"].append(d["note"])
            elif op=="submit":
                require(not p["pilot"] and p.get("capability")!=asset_twfe.CAPABILITY
                        and k in p["tools"] and d["design"]==p["design"]
                        and state in ("external","failed") and n["attempt"]<p["limits"]["attempts"]
                        and d.get("parent")==n.get("latest"),"规格变化、父尝试错误或已达到预算")
                require(isinstance(d.get("source"),str) and d["source"].strip(),"程序内容不能为空")
                binding_ctx=p.get("frozen_binding") or _fallback_binding_for_plan(s,p)
                validate_program_consistency(
                    binding_ctx,k,d["source"],
                    method_binding=p.get("method_binding"),
                    frozen_programs=p.get("programs"),
                    s=s,
                )
                if (p.get("check_binding") or {}).get("mode")=="controlled_a0":
                    cs=p.get("canonical_spec") or {}
                    exp_ctrl=checks_mod.controlled_a0_program(
                        outcome=cs.get("outcome") or p["check_binding"]["outcome"],
                        exposure=cs.get("exposure") or p["check_binding"]["exposure"],
                        controls=cs.get("controls",p["check_binding"].get("controls")),
                        sample_filter=cs.get("sample_filter",p["check_binding"].get("sample_filter")),
                        estimator=cs.get("estimator_label",p["check_binding"].get("estimator","Sen slope")),
                        key_fields=cs.get("key_fields") or p.get("key_fields"),
                        key_types=cs.get("key_types") or p.get("key_types"),
                        spec_digest=cs.get("calc_digest") or p.get("canonical_spec_digest"),
                    )
                    require(checks_mod.normalize_eol(d["source"])==checks_mod.normalize_eol(exp_ctrl),
                            "补交/重试程序与受控研究规格不匹配，拒绝提交")
                rt.prepare(p["tools"][k],d["source"])
                n.update(state="waiting",changes=diff(n["source"] or "",d["source"]),source=d["source"],
                         author=s.actor.id,error="")
            else:
                raise ValueError("未知分支操作")
    if b["phase"] in ("cancelled","revoked"):
        for n in b["nodes"].values():
            if n["state"]!="done":
                n["state"]="cancelled"
    event(s,r,b,op,k,d.get("note","")[:500])
    return r


def verify_skill_rule(p,results):
    rules=p.get("skill_rules",[])
    rule=next((r for r in rules if r.get("id")=="log-verification-protocol:no-log-no-claim"),None)
    estimator=str((p.get("design") or {}).get("estimator","")).lower()
    applicable=bool(p.get("pilot") or p.get("capability")==asset_twfe.CAPABILITY or ("Stata" in p.get("tools",{}) and "xtreg" in estimator))
    if not applicable:
        return dict(applicable=False,status="not_applicable",
                    rule_id=rule["id"] if rule else None,
                    rule_version=rule.get("rule_version") if rule else None,
                    source_file=rule.get("source_file") if rule else None,
                    source_sha256=rule.get("source_sha256") if rule else None,
                    reason="非适用探索（非 xtreg 面板回归），不套用 Stata xtreg 日志核验规则")
    if not rule:
        return dict(applicable=True,status="unverified",rule_id="log-verification-protocol:no-log-no-claim",
                    rule_version=None,source_file=".claude/rules/log-verification-protocol.md",
                    source_sha256=None,evidence={},reason="未绑定上游 No log, no claim 核验规则")
    stata_res=results.get("Stata") or {}
    log_text=stata_res.get("log") or ""
    table_text=stata_res.get("table") or ""
    sample_text=stata_res.get("sample") or ""
    payload=stata_res.get("payload") or {}
    is_atwfe=p.get("capability")==asset_twfe.CAPABILITY
    target=(p.get("design") or {}).get("exposure") or panel.X
    log_target=asset_twfe.ROLE_TO_CANON[panel.X] if is_atwfe else target
    estimates=payload.get("estimates") or {}
    payload_est=estimates.get(target)
    line_no,line_text,log_b,log_se=None,None,None,None
    pattern=re.compile(r"^\s*"+re.escape(log_target[:12])+r"[^\s|]*\s*\|\s*([-+]?(?:\d+\.?\d*|\.\d+))\s+([-+]?(?:\d+\.?\d*|\.\d+))")
    for idx,line in enumerate(log_text.splitlines(),1):
        m=pattern.match(line)
        if m:
            line_no,line_text,log_b,log_se=idx,line,float(m[1]),float(m[2])
            break
    table_rows=[ln for ln in table_text.splitlines() if ln.split() and ln.split()[0]==log_target]
    table_row=table_rows[0] if len(table_rows)==1 else None
    tbl_b,tbl_se=None,None
    if table_row:
        parts=table_row.split()
        if len(parts)>=3:
            try:
                cand_b,cand_se=float(parts[1]),float(parts[2])
                if asset_twfe._is_finite_real(cand_b) and asset_twfe._is_finite_real(cand_se):
                    tbl_b,tbl_se=cand_b,cand_se
            except ValueError:
                pass
    est_valid=(isinstance(payload_est,list) and len(payload_est)>=2
               and asset_twfe._is_finite_real(payload_est[0]) and asset_twfe._is_finite_real(payload_est[1]))
    g_clust=payload.get("G")
    clust_var=asset_twfe.ENTITY_COL if is_atwfe else (p.get("design") or {}).get("cluster","code")
    g_pat=(rf"(?:{re.escape(str(g_clust))}|{re.escape(f'{g_clust:,}')})" if asset_twfe._is_int_exact(g_clust) and g_clust>0 else "")
    cluster_match=bool(g_pat and re.search(rf"\(Std\.\s*err\.\s*adjusted\s+for\s+{g_pat}\s+clusters\s+in\s+{re.escape(str(clust_var))}\)",log_text))
    coef_delta=abs(log_b-float(payload_est[0])) if (log_b is not None and est_valid) else None
    se_delta=abs(log_se-float(payload_est[1])) if (log_se is not None and est_valid) else None
    tbl_match=bool(len(table_rows)==1 and tbl_b is not None and tbl_se is not None and est_valid
                   and abs(tbl_b-float(payload_est[0]))<=1e-12 and abs(tbl_se-float(payload_est[1]))<=1e-12)
    missing=[]
    if not log_text.strip():
        missing.append("缺少 Stata 执行日志")
    elif "xtreg" not in log_text or "ARGOISM_TWFE_COMPLETE" not in log_text:
        missing.append("日志中缺少完整 xtreg 命令或完成标记")
    if line_no is None:
        missing.append("日志中未找到目标变量回归行")
    if len(table_rows)>1:
        missing.append("结果表 (report.txt) 存在重复的目标变量行")
    elif not table_text.strip() or not tbl_match:
        missing.append("缺少匹配的结果表 (report.txt)")
    if not sample_text.strip():
        missing.append("缺少估计样本键文件 (keys.csv)")
    if not cluster_match:
        missing.append("日志中缺少匹配的聚类自由度声明")
    if coef_delta is None or coef_delta>1e-5 or se_delta is None or se_delta>1e-5:
        missing.append("日志打印系数或标准误与结果表不一致")
    evidence=dict(has_log=bool(log_text.strip()),has_xtreg_in_log="xtreg" in log_text,
                  has_table=bool(table_text.strip()),has_sample=bool(sample_text.strip()),
                  matched_log_line=line_no,matched_log_excerpt=line_text.strip() if line_text else None,
                  matched_table_row=table_row.strip() if table_row else None,
                  log_coef=log_b,log_se=log_se,coef_delta=coef_delta,se_delta=se_delta,
                  cluster_note_matched=cluster_match)
    verified=not missing
    reason=(f"已通过上游规则 [{rule['id']}@{rule.get('rule_version')}] 核验：第 {line_no} 行 Stata 日志与结果表一致"
            if verified else f"未核验（触发 No log, no claim [{rule['id']}] 阻断）："+"、".join(missing))
    return dict(applicable=True,status="verified" if verified else "unverified",
                rule_id=rule["id"],rule_version=rule.get("rule_version"),
                source_file=rule.get("source_file"),source_sha256=rule.get("source_sha256"),
                evidence=evidence,reason=reason)


def conclusion(p,results,*,raw_csv=None,executed_sources=None,allowed_fields=None):
    sv=verify_skill_rule(p,results)
    if p.get("capability")==asset_twfe.CAPABILITY:
        tw=asset_twfe.evaluate_comparison(p,results,sv)
        return dict(
            execution="完成" if tw["statuses"]["execution_status"]=="完成" else "异常",
            contract=tw["contract"],
            replication=tw["replication"],
            proof=tw["proof"],
            interpretation=tw["interpretation"],
            direction=tw["direction"],
            significance=tw["significance"],
            slope_blocked=bool(tw["quarantined"]),
            accepted=False,
            skill_verification=sv,
            declarative_checks={},
            asset_twfe=tw,
        )
    dc=checks_mod.evaluate_declarative_checks(
        p,results,raw_csv=raw_csv,executed_sources=executed_sources,sv=sv,
        allowed_fields=allowed_fields or p.get("columns"),
    )
    out=dict(execution="完成",contract="自主程序 · 未核验",replication="未独立复算",
             proof="未选择",interpretation="探索结果，待人工判断",accepted=False,
             skill_verification=sv,declarative_checks=dc)
    if not p["pilot"]:
        if dc.get("receipt_incomplete"):
            out.update(contract=dc.get("pass_status") or "样本证据缺失，结果已隔离",
                       interpretation=dc.get("reason") or "执行回执不完整或缺少样本摘要，已隔离输出",
                       slope_blocked=True,remediation=dc.get("remediation"),
                       blocked_output=dict(slope=None,reason=dc.get("reason")))
        elif dc.get("consistency_mismatch"):
            out.update(contract=dc.get("pass_status") or "声明与复算不符，结果已隔离",
                       interpretation=dc.get("reason") or "检测到研究声明、检查绑定、估计方法或实算产出互相矛盾，已隔离结果",
                       slope_blocked=True,remediation=dc.get("remediation"),
                       blocked_output=dict(slope=None,reason=dc.get("reason")))
        elif dc["execution_status"]=="检查已执行":
            if dc.get("slope_blocked"):
                fail_codes={item.get("code") for item in (dc.get("results") or []) if item.get("status")=="failed"}
                if "zero_obs" in fail_codes:
                    blk_contract="有效观测为空，请放宽筛选"
                elif "insufficient_obs" in fail_codes:
                    blk_contract="有效观测不足（仅 1 条），请放宽筛选"
                elif "zero_variance" in fail_codes:
                    blk_contract="解释变量零变异（无变化），请更换变量"
                else:
                    blk_contract="检查未通过，已拦截斜率"
                out.update(contract=blk_contract,
                           interpretation="声明式检查已拦截无效结果，请调整变量或筛选条件后重跑",
                           slope_blocked=True,remediation=dc.get("remediation"),
                           blocked_output=dict(slope=None,reason=dc.get("reason")))
            elif dc["pass_status"]=="检查通过":
                num_st=(dc.get("execution_verification") or {}).get("numeric_status") or "数值未复核"
                out.update(contract=f"受控探索 · {num_st}",
                           slope_blocked=False)
        elif p.get("skill"):
            out.update(contract=f"提供指导 · {dc['pass_status']}")
        if not out.get("slope_blocked"):
            for r in results.values():
                pl=r.get("payload") if isinstance(r,dict) else None
                if isinstance(pl,dict) and ((pl.get("diagnostic") and pl.get("diagnostic")!="ok") or pl.get("pairs")==0):
                    out["contract"]="隔离 · 输入或结果不满足探索条件"
                    break
        return out
    out.update(contract="已核对冻结程序、日志与快照",interpretation=panel.DESIGN["interpretation"])
    a,b=results["Stata"]["payload"],results["Python"]["payload"]
    if sv["status"]!="verified":
        out.update(contract="未核验 · "+sv["reason"],replication="隔离（缺少技能规则日志或结果表）",accepted=False)
    elif b.get("diagnostic")!="ok":
        out.update(replication="隔离",reason=b.get("diagnostic"))
    else:
        report=panel.compare(a,b)
        out.update(replication="一致" if report["match"] else "隔离",report=report)
        if report["match"]:
            coef,se,pval,lo,hi=b["estimates"][panel.X]
            out.update(direction="正向" if coef>0 else "负向" if coef<0 else "零",
                       significance="双侧显著" if pval<.05 else "未达 5%")
    if p["proof"]:
        cert=results.get("lean",{})
        out["proof"]=("有理向量斜率命题通过；浮点残差平方和仅作诊断" if
            cert.get("binding")==digest(p) and cert.get("lock")==p["proof"] and
            b.get("residual_ss",0)>0 and b.get("diagnostic")=="ok" else "缺失或过期")
    return out

def _terminal_phase_for_problem(s,p,b,err):
    """Distinguish explicit grant/delegation/snapshot revocation from natural expiry."""
    if p.get("source_kind")=="asset" and p.get("asset"):
        row_g=s.sql.execute("SELECT revoked_at FROM data_grants WHERE id=?",(p["asset"]["grant_id"],)).fetchone()
        if (row_g and row_g["revoked_at"]) or "撤销" in str(err) or "revoked" in str(err).lower() or "变更" in str(err) or "变化" in str(err):
            return "revoked"
    elif b.get("expires","")>now() and ("撤销" in str(err) or "停用" in str(err)):
        return "revoked"
    return "expired"


def claim(ledger,who,r,recover):
    with ledger.connection(write=True) as sql:
        s=Records(sql,actor_for(sql,who))
        p,b=load(s,r)
        if b["phase"]!="active":
            return []
        try:
            allowed(s,p,b,ledger=ledger)
            require(p["code"]==code(),"运行核心已变化")
        except Problem as e:
            phase=_terminal_phase_for_problem(s,p,b,e)
            b["phase"]=phase
            event(s,r,b,phase,note=str(e))
            return []
        from .intent63 import locked
        paused=locked(s)
        jobs=[]
        for k,n in b["nodes"].items():
            if recover and (n["state"]=="running" or n.get("before")=="running"):
                n.pop("before",None)
                n.update(state="failed",error="运行中断，已计入尝试预算",end=now())
                a=s.append(ATTEMPT,dict(plan=r,node=k,job=n["job"],result=dict(success=False,diagnosis="interrupted")))
                n["latest"]=a["id"]
                b["attempts"].append(a["id"])
                if k=="lean" or n["attempt"]>=p["limits"]["attempts"]:
                    exhausted=k!="lean" and n["attempt"]>=p["limits"]["attempts"]
                    b.update(phase="failed",budget_exhausted=exhausted,
                             terminal_reason="attempts_budget_exhausted" if exhausted else "interrupted")
                event(s,r,b,"failed",k,n["error"])
            if paused or n["state"]!="waiting" or b["phase"]!="active":
                continue
            job=dict(id=uid(),parent=n.get("latest"),author=n.get("author",s.owner),input=p["input"],
                     seconds=p["limits"]["seconds"],pilot=p["pilot"],changes=n.get("changes",""))
            if k!="lean":
                job.update(manifest=p["tools"][k],environment=p["spec"]["environment"][k],source=n["source"])
            n.update(job=job,state="running",attempt=n["attempt"]+1,start=now(),end=None)
            event(s,r,b,"claimed",k,job["id"])
            jobs.append((who,r,k,job))
        return jobs


def work(ledger,stop,who,r,k,job):
    def control():
        if stop.is_set():
            return "cancelled"
        with ledger.connection() as sql:
            s=Records(sql,actor_for(sql,who))
            plan,state=load(s,r)
            try:
                allowed(s,plan,state,ledger=ledger)
            except Problem:
                return "cancelled"
            n=state["nodes"][k]
            return n["state"] if n["job"]["id"]==job["id"] else "cancelled"

    try:
        with ledger.connection() as sql:
            s=Records(sql,actor_for(sql,who))
            p,b=load(s,r)
            allowed(s,p,b,ledger=ledger)
            if p.get("source_kind")=="asset":
                ab=p["asset"]
                mat=materialize_asset_grant(ledger,s,s.actor,{
                    "session_id":ab["session_id"],"grant_id":ab["grant_id"],
                    "snapshot_id":ab["snapshot_id"],"selector":ab["selector"],
                },r5_admission_id=p.get("r5_admission_id"))
                raw=mat["payload_bytes"]
                require(sha(raw)==p["input"],"授权投影内容已变化，禁止执行漂移输入")
            else:
                raw=snapshot(ledger,s,p["spec"]["binding"])
        while control()=="paused":
            stop.wait(.1)
        require(control()=="running" and p["code"]==code(),"任务已停止或环境已变化")
        if k=="lean":
            result=dict(success=True,**rt.prove(p["proof"],digest(p)))
        elif p.get("capability")==asset_twfe.CAPABILITY:
            tw_spec=p["asset_twfe"]
            canon_bytes,_,_=asset_twfe.build_engine_projection(
                raw,tw_spec["field_mapping"],p["asset"]["key_fields"],p["asset"]["key_types"],
                frozen_entity_map=tw_spec["entity_map"],
            )
            require(sha(canon_bytes)==tw_spec["canonical_input_sha256"],"规范化引擎投影摘要漂移")
            job_exec=dict(job,input=tw_spec["canonical_input_sha256"],asset_twfe=True,entity_map=tw_spec["entity_map"])
            result=rt.execute(ledger,job_exec,canon_bytes,control)
        else:
            result=rt.execute(ledger,job,raw,control)
    except Exception as e:
        result=dict(success=False,diagnosis=str(e)[:150] if isinstance(e,Problem) else type(e).__name__)
        logging.exception("V3 job %s",job["id"])
    with ledger.connection(write=True) as sql:
        s=Records(sql,actor_for(sql,who))
        p,b=load(s,r)
        n=b["nodes"][k]
        if n["job"]["id"]!=job["id"]:
            return
        try:
            allowed(s,p,b,ledger=ledger)
        except Problem as err:
            if b["phase"]=="active":
                b["phase"]=_terminal_phase_for_problem(s,p,b,err)
            result=dict(success=False,diagnosis="revoked" if b["phase"]=="revoked" else "stopped")
        a=s.append(ATTEMPT,dict(plan=r,node=k,job=job,result=result))
        b["attempts"].append(a["id"])
        n.pop("before",None)
        n.update(latest=a["id"],end=now(),state=("done" if result["success"] else
            "cancelled" if b["phase"]!="active" else "failed"),error=result.get("diagnosis",""))
        if all(item["state"]=="done" for item in b["nodes"].values()):
            results={key:s.get(item["latest"],ATTEMPT)["body"]["result"] for key,item in b["nodes"].items()}
            exec_sources={key:item.get("source") or (s.get(item["latest"],ATTEMPT)["body"].get("job") or {}).get("source")
                          for key,item in b["nodes"].items()}
            raw_text=raw.decode("utf-8-sig",errors="replace") if isinstance(raw,(bytes,bytearray)) else str(raw or "")
            try:
                summ=conclusion(p,results,raw_csv=raw_text,executed_sources=exec_sources,allowed_fields=p.get("columns"))
                next_phase="complete"
                next_term=None
            except Exception as exc:
                logging.exception("V3 conclusion %s",r)
                next_phase="failed"
                next_term="verification_error"
                if p.get("capability")==asset_twfe.CAPABILITY:
                    summ=asset_twfe.safe_error_summary(p,exc)
                else:
                    summ=dict(execution="异常",contract=f"核验或汇总异常（{type(exc).__name__}），已隔离",
                              replication="隔离",proof="无验证声明",slope_blocked=True,accepted=False)
            b.update(phase=next_phase,summary=summ)
            if next_term:
                b["terminal_reason"]=next_term
            if p.get("capability")==asset_twfe.CAPABILITY:
                tw=summ.get("asset_twfe") or {}
                b["events"].append(dict(
                    seq=len(b["events"])+1,verb="twfe_evaluated",node=k,at=now(),
                    note=f"{tw.get('replication') or '核验'} · {tw.get('headline_reason') or ''}",
                ))
            else:
                dc=summ.get("declarative_checks") or {}
                b["events"].append(dict(
                    seq=len(b["events"])+1,verb="checks_evaluated",node=k,at=now(),
                    note=" · ".join(x for x in (dc.get("guidance_status"),dc.get("binding_status"),
                                               dc.get("execution_status"),dc.get("pass_status")) if x),
                    checks=checks_mod.project_checks(dc),
                ))
        elif all(item["state"] in ("failed","done") for item in b["nodes"].values()) and any(
                item["state"]=="failed" and (key=="lean" or item["attempt"]>=p["limits"]["attempts"])
                for key,item in b["nodes"].items()):
            exhausted=any(item["state"]=="failed" and key!="lean" and item["attempt"]>=p["limits"]["attempts"]
                          for key,item in b["nodes"].items())
            if p.get("capability")==asset_twfe.CAPABILITY:
                failed_results={key:s.get(item["latest"],ATTEMPT)["body"]["result"]
                                for key,item in b["nodes"].items() if item.get("latest")}
                try:
                    summ_fail=conclusion(p,failed_results)
                except Exception as exc:
                    logging.exception("V3 failure conclusion %s",r)
                    summ_fail=asset_twfe.safe_error_summary(p,exc)
                summ_fail["execution"]="失败，单侧或双侧未完成"
                b.update(phase="failed",budget_exhausted=exhausted,
                         terminal_reason="attempts_budget_exhausted" if exhausted else "branch_failed",
                         summary=summ_fail)
            else:
                b.update(phase="failed",budget_exhausted=exhausted,
                         terminal_reason="attempts_budget_exhausted" if exhausted else "lean_failed",
                         summary=dict(execution="失败，尝试预算已用尽" if exhausted else "失败，留存诊断",
                                      proof="无验证声明",accepted=False))
        event(s,r,b,n["state"],k,n["error"] or result.get("receipt",""))


def start(ledger):
    stop=threading.Event()
    def loop():
        known=set()
        pending=set()
        with ThreadPoolExecutor(max_workers=4) as pool:
            while not stop.wait(.32):
                try:
                    for f in list(pending):
                        if f.done():
                            pending.remove(f)
                            try:
                                f.result()
                            except Exception:
                                logging.exception("V3 worker future")
                    with ledger.connection() as sql:
                        rows=sql.execute("""SELECT owner_id,stream FROM mixed_records e WHERE kind=?
                            AND NOT EXISTS(SELECT 1 FROM mixed_records n WHERE n.previous=e.id)
                            AND json_extract(body,'$.phase')='active'""",(STATE,)).fetchall()
                    for who,r in rows:
                        if len(pending)>=4:
                            break
                        for args in claim(ledger,who,r,r not in known):
                            pending.add(pool.submit(work,ledger,stop,*args))
                        known.add(r)
                except Exception:
                    logging.exception("V3 dispatch")
    thread=threading.Thread(target=loop,daemon=True)
    thread.start()
    def close():
        stop.set()
        thread.join(6)
    return close
