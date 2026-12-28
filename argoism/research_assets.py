"""Immutable versions for the personal V3 workspace. Shared append/CAS and backup paths."""
import difflib
import os
from pathlib import Path
import re
import subprocess

from argoism.core import canonical, digest, sha, now, Problem
from argoism.contracts import ImportDataset
from argoism.datasets import stage, import_dataset, load_snapshot, for_actor, object_reference
from argoism.study_service import require
from argoism import access, access_contracts, harness_assets as h_assets, research_panel as panel, research_runtime as runtime

SKILL,METHOD,PLUGIN,INPUT,PLAN,STATE,ATTEMPT = ["v1_h_research_"+s for s in
    ("skill","method","plugin","input","plan","state","attempt")]
UPSTREAM="https://github.com/maxwell2732/codex-stata-for-economists"
UPSTREAM_PACKAGE_ID="upstream:codex-stata-for-economists"
TWFE_PACKAGE_ID="builtin:spec01-twfe"
PIN="89559254db74eaabb4e7b224c338c31454c2f027"
TWFE_ONLY_DIAGS = {"singleton", "within_ss", "rank", "cluster", "replication"}
ALLOWED_SKILL_PERMS = {"guidance.read"}
PROOF_BINDING_KEYS = (
    "theorem", "source_file", "source_sha256", "checked", "lock",
    "plan", "plan_digest", "lean_attempt", "attempt", "program_sha256",
    "implementations_sha256", "assumptions", "design_digest", "code",
)


def code_digest():
    return digest({p.name: sha(p.read_bytes()) for p in runtime.HERE.glob("research_*.py")})


def import_panel(ledger,header,key):
    raw=panel.synthetic()
    panel.validate(raw)
    upload=stage(ledger,header,"v3:"+digest(key),"synthetic-panel.csv",raw.encode(),True)
    spec=ImportDataset(file_token=upload["file_token"],name="虚构企业 · 非平衡面板",data_layer="D1",
        access_tier="A0",synthetic=True,grain="panel",key_spec=dict(key_fields=["code","year"]),
        columns_meta={k:dict(unit=v) for k,v in panel.DESIGN["units"].items()},
        source_note="V3 synthetic 12017 · 仅供隔离计算验收")
    return import_dataset(ledger,header,"v3:"+digest(key),spec)


def snapshot(ledger,s,item):
    _,_,manifest=load_snapshot(s.sql,s.actor,item["snapshot_id"])
    require(manifest.synthetic and digest(manifest.model_dump(mode="json"))==item["manifest_hash"]
            and manifest.key_fields==["code","year"] and len(manifest.files)==1,"非本批合成快照")
    require([c.physical_name for c in manifest.columns]==panel.FIELDS and
            all(c.unit==panel.DESIGN["units"][c.physical_name] for c in manifest.columns),"字段或单位不符")
    require(all(c.physical_type==("integer" if c.physical_name in ("code","year") else "decimal")
                for c in manifest.columns),"快照类型变化")
    raw=for_actor(ledger,s.sql,s.actor).verify(object_reference(manifest.files[0])).read_bytes()
    require(raw==panel.synthetic().encode(),"合成输入不匹配")
    return raw


_NUMERIC_TYPES = {"integer", "decimal", "float", "number"}
_SUPPORTED_KEY_TYPES = {"integer", "string"}


def _authorized_key_types(manifest):
    col_map = {c.physical_name: c.physical_type for c in manifest.columns}
    return [col_map.get(k, "string") for k in manifest.key_fields]


def _authorize_column_meta(manifest, allowed_cols):
    col_map = {c.physical_name: c for c in manifest.columns}
    keys = set(manifest.key_fields)
    out = []
    for name in allowed_cols:
        col = col_map.get(name)
        if not col:
            continue
        out.append(dict(
            name=col.physical_name,
            physical_type=col.physical_type,
            unit=col.unit or "",
            aliases=list(col.aliases),
            definition=col.definition or "",
            role="key" if col.physical_name in keys else ("numeric" if col.physical_type in _NUMERIC_TYPES else "text"),
        ))
    return out


def list_authorized_sources(ledger, s, *, r5_admission_id=None, allow_test_only_policy=False):
    """List Owner's active sessions, bound snapshots, and active grants with strict selector projection."""
    require(s.actor.kind == "owner", "需要研究空间所有者权限")
    at = now()
    heads = {
        r["dataset_id"]: r["snapshot_id"]
        for r in s.sql.execute("SELECT dataset_id, snapshot_id FROM dataset_heads").fetchall()
    }
    sessions = s.sql.execute(
        """SELECT id AS session_id, purpose, exploration_execution_policy, data_binding_revision
           FROM research_sessions WHERE owner_id=? AND state='active' ORDER BY created_at DESC""",
        (s.owner,),
    ).fetchall()
    sources = []
    for sess in sessions:
        bindings = s.sql.execute(
            """SELECT dataset_id, snapshot_id FROM session_bindings
               WHERE session_id=? AND revision=? ORDER BY dataset_id""",
            (sess["session_id"], sess["data_binding_revision"]),
        ).fetchall()
        for bnd in bindings:
            grants = s.sql.execute(
                """SELECT * FROM data_grants
                   WHERE session_id=? AND snapshot_id=? AND principal_id=?
                   AND revoked_at IS NULL AND valid_from<=? AND expires_at>?
                   ORDER BY created_at DESC""",
                (sess["session_id"], bnd["snapshot_id"], s.owner, at, at),
            ).fetchall()
            if not grants:
                continue
            try:
                dataset, snap_row, manifest = load_snapshot(s.sql, s.actor, bnd["snapshot_id"])
            except Problem:
                continue
            for gr in grants:
                try:
                    sel = access_contracts.Selector.model_validate_json(gr["selector_json"])
                except Exception:
                    continue
                reasons = []
                if gr["capability"] != "compute":
                    reasons.append(f"当前仅授予 {gr['capability']} 权限，不能用于服务端计算（需要 compute 授权）")
                if gr["destination"] != "local":
                    reasons.append("目的地非本机 (local)")
                is_synth_pair = bool(dataset["synthetic"]) and bool(manifest.synthetic)
                ev_origin = "synthetic"
                if bool(dataset["synthetic"]) != bool(manifest.synthetic):
                    reasons.append("数据集与快照的 synthetic 分类标记不一致，拒绝访问")
                elif is_synth_pair:
                    if dataset["access_tier"] != "A0":
                        reasons.append("当前仅开放 A0 级数据资产")
                else:
                    if r5_admission_id:
                        from argoism import r5_contracts as r5c
                        try:
                            adm_chk = r5c.real_admission_policy_check(
                                ledger, s.sql, s.owner, dataset, manifest,
                                snapshot_id=bnd["snapshot_id"], manifest_hash=snap_row["manifest_hash"],
                                admission_id=r5_admission_id, required_action="compute",
                                allow_test_only_policy=allow_test_only_policy,
                            )
                            ev_origin = adm_chk["evidence_origin"]
                        except Problem as adm_err:
                            reasons.append(str(adm_err))
                    else:
                        reasons.append("R2 当前仅开放虚构 A0 数据（真实公开 A0 需在面板研究试验完成定向准入）")
                if dataset["data_layer"] != "D1" or dataset["asset_type"] != "csv" or len(manifest.files) != 1:
                    reasons.append("仅支持 D1 单文件 CSV 面板")
                if len(manifest.key_fields) != 2:
                    reasons.append(f"需要恰好 2 个主键列（当前 {len(manifest.key_fields)} 个）")
                k_types = _authorized_key_types(manifest)
                bad_kt = [f"{kf}:{kt}" for kf, kt in zip(manifest.key_fields, k_types) if kt not in _SUPPORTED_KEY_TYPES]
                if bad_kt:
                    reasons.append(f"受控研究仅支持 integer/string 主键类型，当前不支持：{', '.join(bad_kt)}")
                cols_info = _authorize_column_meta(manifest, sel.columns)
                sources.append(dict(
                    source_id=f"{gr['id']}",
                    session_id=sess["session_id"],
                    grant_id=gr["id"],
                    snapshot_id=bnd["snapshot_id"],
                    dataset_id=dataset["id"],
                    dataset_name=dataset["name"],
                    version=manifest.version,
                    is_head=(heads.get(dataset["id"]) == bnd["snapshot_id"]),
                    purpose=sess["purpose"],
                    execution_policy=sess["exploration_execution_policy"],
                    capability=gr["capability"],
                    destination=gr["destination"],
                    expires_at=gr["expires_at"],
                    key_fields=list(manifest.key_fields),
                    key_types=k_types,
                    columns=cols_info,
                    allowed_columns=list(sel.columns),
                    key_filters=[kf.model_dump(mode="json") for kf in sel.key_filters],
                    limit=sel.limit,
                    dictionary_hash=manifest.dictionary_hash,
                    manifest_hash=snap_row["manifest_hash"],
                    source_file_sha256=manifest.files[0].sha256 if manifest.files else None,
                    source_file_bytes=manifest.files[0].size_bytes if manifest.files else None,
                    source_columns_count=len(manifest.columns),
                    synthetic=is_synth_pair,
                    evidence_origin=ev_origin,
                    eligible=not reasons,
                    ineligible_reason="；".join(reasons) if reasons else None,
                ))
    return sources


def materialize_asset_grant(ledger, s, owner_actor, asset_req, *, r5_admission_id=None, allow_test_only_policy=False):
    """Enforce governance grant, session binding, snapshot integrity, and materialize isolated CSV bytes."""
    require(isinstance(asset_req, dict) and set(asset_req) <= {"session_id", "grant_id", "snapshot_id", "selector"},
            "研究资产引用格式无效")
    session_id = str(asset_req.get("session_id") or "").strip()
    grant_id = str(asset_req.get("grant_id") or "").strip()
    snapshot_id = str(asset_req.get("snapshot_id") or "").strip()
    require(session_id and grant_id and snapshot_id, "请选择完整的研究会话、数据快照版本与计算授权")
    raw_grant = s.sql.execute("SELECT capability, destination FROM data_grants WHERE id=?", (grant_id,)).fetchone()
    if raw_grant and raw_grant["capability"] != "compute":
        raise Problem(403, "ACCESS_DENIED", f"非计算授权（当前为 {raw_grant['capability']}），不可直接用于计算执行")
    grant = access.effective_grant(s.sql, owner_actor, session_id, grant_id, snapshot_id, "compute")
    require(grant["destination"] == "local", "当前仅支持本机 (local) 目的地计算授权")
    dataset, snap_row, manifest = load_snapshot(s.sql, owner_actor, snapshot_id)
    ds_syn = bool(dataset["synthetic"])
    mf_syn = bool(manifest.synthetic)
    if ds_syn and mf_syn:
        require(dataset["access_tier"] == "A0", "当前阶段仅支持 A0 数据资产")
        adm_info = dict(evidence_origin="synthetic", admission_id=None)
    else:
        from argoism import r5_contracts as r5c
        adm_info = r5c.real_admission_policy_check(
            ledger, s.sql, s.owner, dataset, manifest,
            snapshot_id=snapshot_id, manifest_hash=snap_row["manifest_hash"],
            admission_id=r5_admission_id, required_action="compute",
            allow_test_only_policy=allow_test_only_policy,
        )
    require(dataset["data_layer"] == "D1" and dataset["asset_type"] == "csv" and len(manifest.files) == 1,
            "当前阶段仅支持 D1 单文件 CSV 面板")
    require(len(manifest.key_fields) == 2, "R2 面板研究要求数据资产具备恰好 2 个主键列")
    k_types = _authorized_key_types(manifest)
    bad_kt = [f"{kf}({kt})" for kf, kt in zip(manifest.key_fields, k_types) if kt not in _SUPPORTED_KEY_TYPES]
    require(not bad_kt, f"受控研究仅支持 integer 或 string 主键类型，当前主键类型不受支持：{'、'.join(bad_kt)}")

    allowed_sel = access_contracts.Selector.model_validate_json(grant["selector_json"])
    req_sel = asset_req.get("selector")
    if req_sel is not None:
        require(isinstance(req_sel, dict), "资产切片选择器格式无效")
        chosen_sel = access_contracts.Selector(
            columns=req_sel.get("columns") or allowed_sel.columns,
            key_filters=req_sel.get("key_filters") if "key_filters" in req_sel else allowed_sel.key_filters,
            purpose=grant["purpose"],
            destination="local",
            limit=req_sel.get("limit") if "limit" in req_sel else allowed_sel.limit,
        )
    else:
        chosen_sel = allowed_sel
    prep = access_contracts.Prepare(
        session_id=session_id, grant_id=grant_id, snapshot_id=snapshot_id,
        selector=chosen_sel, mode="exploration",
    )
    payload_bytes, count, manifest, _ = access.materialize(
        ledger, s.sql, owner_actor, prep, grant, include_encoding=True,
    )
    col_meta = _authorize_column_meta(manifest, chosen_sel.columns)
    sess = access.session_for(s.sql, owner_actor, session_id)
    return dict(
        payload_bytes=payload_bytes,
        count=count,
        dataset=dataset,
        manifest=manifest,
        manifest_hash=snap_row["manifest_hash"],
        dictionary_hash=manifest.dictionary_hash,
        session_id=session_id,
        grant_id=grant_id,
        snapshot_id=snapshot_id,
        grant=grant,
        grant_selector_json=grant["selector_json"],
        selector=chosen_sel.model_dump(mode="json"),
        key_fields=list(manifest.key_fields),
        key_types=k_types,
        allowed_columns=list(chosen_sel.columns),
        column_meta=col_meta,
        view_hash=sha(payload_bytes),
        projection_sha256=sha(payload_bytes),
        projection_bytes=len(payload_bytes),
        source_file_sha256=manifest.files[0].sha256,
        source_file_bytes=manifest.files[0].size_bytes,
        source_columns_count=len(manifest.columns),
        synthetic=bool(ds_syn and mf_syn),
        evidence_origin=adm_info["evidence_origin"],
        r5_admission_id=adm_info["admission_id"],
        execution_policy=sess["exploration_execution_policy"],
        grant_expires_at=grant["expires_at"],
    )


def upstream():
    root=Path(os.environ.get("ARGOISM_SKILLS","")).resolve()
    require((root/".git").is_dir(),"请指定本地上游检出 ARGOISM_SKILLS")
    def git(*args):
        return subprocess.check_output(["git","-C",str(root),*args],timeout=10)
    require(git("remote","get-url","origin").decode().strip().removesuffix(".git")==UPSTREAM,"来源不符")
    commit=git("rev-parse","HEAD").decode().strip()
    files=[".claude/skills/stata/"+f for f in ("SKILL.md","references/panel-data.md","ATTRIBUTION.md",
                                               "UPSTREAM_DISCLAIMER.txt")]
    files.extend([".claude/rules/log-verification-protocol.md","README.md"])
    data={f:git("show",commit+":"+f) for f in files}
    skill,panel_doc,attr,notice,protocol,readme=[b.decode("utf-8-sig") for b in data.values()]
    require("name: stata" in skill and "xtreg" in panel_doc and "No log, no claim" in protocol
            and "Dylan Moore" in attr and "MIT" in readme,"上游内容变化，请人工复核")
    file_hashes={k:sha(v) for k,v in data.items()}
    rule_ver="1.0@"+commit[:12]
    rules=[
        dict(id="log-verification-protocol:no-log-no-claim",
             title="No log, no claim（数值结论须溯源至实测日志与结果表）",
             source_file=".claude/rules/log-verification-protocol.md",
             source_sha256=file_hashes[".claude/rules/log-verification-protocol.md"],
             rule_version=rule_ver, applies_to=["pilot","xtreg"],
             requires=["stata_log","stata_table","stata_sample","estimate_traceability"],
             summary="任何回归数值结论必须可在当次 Stata 日志行与结果表中逐项定位；缺失日志或结果表时标记未核验并阻止确认。"),
        dict(id="panel-data:xtset-xtreg-fe",
             title="面板双向固定效应与聚类标准误规范",
             source_file=".claude/skills/stata/references/panel-data.md",
             source_sha256=file_hashes[".claude/skills/stata/references/panel-data.md"],
             rule_version=rule_ver, applies_to=["pilot","xtreg"],
             requires=["xtset","xtreg","fe","vce_cluster"],
             summary="先执行 xtset 设定面板主键并核对唯一性，使用 xtreg ... i.year, fe vce(cluster ...) 估计固定效应与聚类方差。"),
        dict(id="stata-gotchas:missing-plus-infinity",
             title="Stata 缺失值排序按 +∞ 处理规则",
             source_file=".claude/skills/stata/SKILL.md",
             source_sha256=file_hashes[".claude/skills/stata/SKILL.md"],
             rule_version=rule_ver, applies_to=["stata"],
             requires=["explicit_missing_drop"],
             summary="Stata 缺失值(.)大于一切有限数，筛选条件或建模前须显式使用 !missing(var) 剔除缺失观测。"),
    ]
    guidance=("工作流要点（源于固定提交 "+commit[:12]+"）："
              "1) No log, no claim：仅当实际 Stata 日志行与结果表同时存在并一致时才可报告回归数值；"
              "2) 面板回归须 xtset 后使用 xtreg ... i.year, fe vce(cluster ...)；"
              "3) 缺失值在 Stata 中按 +∞ 排序，建模前必须显式过滤；非 xtreg 探索不套用回归核验。")
    return dict(kind="skill",package_id=UPSTREAM_PACKAGE_ID,name="Stata for Economists",
        author="朱晨 · 参考资料 Dylan Moore",source=UPSTREAM,
        commit=commit,version="1.0@"+commit[:8],
        description="Stata 面板回归规范与日志溯源核验工作流（本地只读提取）",
        files=file_hashes,pinned=commit==PIN,
        license="README 自述 MIT，参考资料另有声明，未取得再分发确认，仅本地提取",
        checks=["xtreg","log","table"],rules=rules,guidance=guidance,
        permissions=["guidance.read"],project="SPEC-01",enabled=True)


def diff(a,b):
    import json
    def lines(obj):
        return json.dumps(obj,ensure_ascii=False,sort_keys=True,indent=2).replace("\\n","\n").splitlines()
    return "\n".join(difflib.unified_diff(lines(a),lines(b),lineterm=""))


FIELD_LABELS = {
    "name": "名称", "version": "版本号", "description": "用途说明", "commit": "提交摘要",
    "author": "作者", "source": "来源", "project": "适用项目", "license": "许可说明",
    "permissions": "申请权限", "checks": "检查项", "rules": "核验规则", "knowledge": "工作流指导正文",
    "guidance": "摘要指导", "enabled": "启用状态", "dependencies": "运行依赖", "engine": "运行引擎",
    "adapter": "适配代码", "runtime": "运行配置", "tool": "列统计公式", "view": "视图形式",
    "files": "文件校验指纹",
}


def structured_diff(old_obj, new_obj):
    """Structured semantic delta for extension upgrade preview (versions, checks, rules, permissions, deps)."""
    a = old_obj if isinstance(old_obj, dict) else {}
    b = new_obj if isinstance(new_obj, dict) else {}

    def _list_delta(key):
        va, vb = a.get(key), b.get(key)
        if not isinstance(va, list) or not isinstance(vb, list):
            if isinstance(va, dict) and isinstance(vb, dict):
                sa = {f"{k}:{v}" for k, v in va.items()}
                sb = {f"{k}:{v}" for k, v in vb.items()}
                return sorted(sb - sa), sorted(sa - sb), sorted(sa & sb)
            return [], [], []
        la = [str(x) for x in va]
        lb = [str(x) for x in vb]
        sa, sb = set(la), set(lb)
        return [x for x in lb if x not in sa], [x for x in la if x not in sb], [x for x in lb if x in sa]

    checks_added, checks_removed, _ = _list_delta("checks")
    perm_added, perm_removed, perm_unchanged = _list_delta("permissions")
    deps_added, deps_removed, _ = _list_delta("dependencies")
    old_rules = {r.get("id"): r for r in (a.get("rules") or []) if isinstance(r, dict)}
    new_rules = {r.get("id"): r for r in (b.get("rules") or []) if isinstance(r, dict)}
    rules_added = [dict(id=i, title=new_rules[i].get("title") or i, summary=new_rules[i].get("summary"))
                   for i in new_rules if i not in old_rules]
    rules_removed = [dict(id=i, title=old_rules[i].get("title") or i, summary=old_rules[i].get("summary"))
                     for i in old_rules if i not in new_rules]
    rules_changed = [dict(id=i, title=new_rules[i].get("title") or i)
                     for i in new_rules if i in old_rules and new_rules[i] != old_rules[i]]
    return dict(
        from_version=a.get("version"),
        to_version=b.get("version"),
        checks_added=checks_added,
        checks_removed=checks_removed,
        rules_added=rules_added,
        rules_removed=rules_removed,
        rules_changed=rules_changed,
        perm_added=perm_added,
        perm_removed=perm_removed,
        perm_unchanged=perm_unchanged,
        deps_added=deps_added,
        deps_removed=deps_removed,
        engine_changed=(a.get("engine") != b.get("engine")) if ("engine" in a or "engine" in b) else False,
        project_changed=(a.get("project") != b.get("project")) if ("project" in a or "project" in b) else False,
    )


def summarize_diff(old_obj, new_obj):
    a = old_obj if isinstance(old_obj, dict) else {}
    b = new_obj if isinstance(new_obj, dict) else {}
    order = [
        "version", "name", "description", "checks", "rules", "permissions",
        "dependencies", "project", "commit", "knowledge", "guidance",
        "adapter", "runtime", "tool", "view", "enabled", "license", "author", "source",
    ]
    keys = [k for k in order if k in a or k in b] + sorted((set(a) | set(b)) - set(order))
    items = []
    for k in keys:
        if k in ("package_id", "kind", "pinned"):
            continue
        va, vb = a.get(k), b.get(k)
        if va == vb:
            continue
        label = FIELD_LABELS.get(k, k)
        if k == "rules" and isinstance(va, list) and isinstance(vb, list):
            old_map = {r.get("id"): r for r in va if isinstance(r, dict)}
            new_map = {r.get("id"): r for r in vb if isinstance(r, dict)}
            added = [new_map[i].get("title") or i for i in new_map if i not in old_map]
            removed = [old_map[i].get("title") or i for i in old_map if i not in new_map]
            changed = [new_map[i].get("title") or i for i in new_map if i in old_map and new_map[i] != old_map[i]]
            parts = []
            if added:
                parts.append("新增：" + "、".join(added))
            if removed:
                parts.append("移除：" + "、".join(removed))
            if changed:
                parts.append("修改：" + "、".join(changed))
            summary = "；".join(parts) or f"{len(va)} 条 → {len(vb)} 条"
        elif k in ("checks", "permissions", "dependencies") and isinstance(va, list) and isinstance(vb, list):
            sa, sb = set(map(str, va)), set(map(str, vb))
            added = [str(x) for x in vb if str(x) not in sa]
            removed = [str(x) for x in va if str(x) not in sb]
            parts = []
            if added:
                parts.append("新增 " + "、".join(added))
            if removed:
                parts.append("移除 " + "、".join(removed))
            summary = "；".join(parts) or f"{', '.join(map(str, va))} → {', '.join(map(str, vb))}"
        elif k in ("knowledge", "guidance", "adapter") and isinstance(va, str) and isinstance(vb, str):
            summary = f"内容已更新（{len(va)} 字 → {len(vb)} 字）"
        elif k == "enabled":
            summary = f"{'已启用' if va else '已停用'} → {'已启用' if vb else '已停用'}"
        elif k == "files":
            summary = "内部文件摘要已更新"
        else:
            def fmt(v):
                if v is None:
                    return "无"
                s_val = str(v)
                return s_val if len(s_val) <= 60 else s_val[:57] + "..."
            summary = f"{fmt(va)} → {fmt(vb)}"
        items.append(dict(field=k, label=label, summary=summary))
    return items


def builtin(skill):
    lib_info = runtime.theorem_library_info()
    return dict(
        package_id=TWFE_PACKAGE_ID,
        name="企业与年份双向固定效应",origin="registered",source=panel.PARENT,
        location="SPEC-01 / CAND-01",author="Argoism",license="本地合成研究",
        estimand="企业内转型与生产率的条件关联",theory="共同年份冲击与企业时不变异质性",
        assumptions="企业间独立，核心变量残差非零；严格外生性未证",literature="虚构文献 A · 第 3 表",
        design=panel.DESIGN,
        diagnostics=["keys","missing","singleton","within_ss","rank","cluster","replication"],
        library_theorem=lib_info,
        proof=None,proof_obligation=lib_info["theorem"],proof_status="unverified",proof_binding=None,
        review_scope="平台预设合成 TWFE 基准；仅作条件关联合成验证，尚未绑定研究级 Lean 核验证书",
        skill=skill["id"],implementations={
            k:panel.program(ext) for k,ext in (("Stata","do"),("Python","py"))},
        counterexample="核心解释变量被企业效应完全吸收",reason="合成验证",status="registered")


def _skill_key(body):
    return (body.get("kind", "skill"), body.get("package_id") or body.get("source"))


def _is_upstream_skill(body):
    return (body.get("kind", "skill") == "skill"
            and (body.get("package_id") == UPSTREAM_PACKAGE_ID or body.get("source") == UPSTREAM))


def _find_upstream_skill(s):
    return next((h for h in s.heads(SKILL) if _is_upstream_skill(h["body"])), None)


def _find_builtin_twfe(s):
    return next((h for h in s.heads(METHOD)
                 if h["body"].get("origin") == "registered"
                 and (h["body"].get("package_id") == TWFE_PACKAGE_ID or h["body"].get("source") == panel.PARENT)), None)


def normalize_skill_package(pack):
    require(isinstance(pack, dict), "工作流清单须为 JSON 对象")
    runtime.reject_hooks(pack)
    require(pack.get("kind", "skill") == "skill", "清单类型非研究工作流 Skill")
    require(all(isinstance(pack.get(k),str) and pack[k].strip() for k in
                ("name","author","source","commit","project","license","knowledge"))
            and len(pack["knowledge"])<=32000,"缺少工作流来源、作者、提交摘要、适用项目或知识文本")
    src = pack["source"].strip()
    pkg_id = str(pack.get("id") or src).strip()
    require(src != UPSTREAM and pkg_id != UPSTREAM_PACKAGE_ID,
            "预置上游工作流 Stata for Economists 请通过一键导入或检查更新管理，不得作为本地自定义包覆盖")
    perms = pack.get("permissions", ["guidance.read"])
    require(isinstance(perms, list) and set(perms) <= ALLOWED_SKILL_PERMS, "Skill 仅允许请求只读工作流指导权限")
    checks = pack.get("checks", ["log"])
    require(isinstance(checks, list) and all(isinstance(c, str) and c.strip() for c in checks), "检查项声明无效")
    rules = pack.get("rules", [])
    require(isinstance(rules, list) and len(rules) <= 20, "规则列表无效")
    for rule in rules:
        require(isinstance(rule, dict) and all(isinstance(rule.get(k), str) and rule[k].strip()
                for k in ("id","title","summary")), "工作流规则条目须包含 id、title 与 summary")
    version = str(pack.get("version") or "1.0").strip()
    description = str(pack.get("description") or pack["knowledge"].strip().splitlines()[0][:100]).strip()
    return dict(kind="skill", package_id=pkg_id,
                name=pack["name"].strip(), author=pack["author"].strip(), source=src,
                commit=pack["commit"].strip(), project=pack["project"].strip(), license=pack["license"].strip(),
                knowledge=pack["knowledge"], version=version, description=description,
                permissions=list(perms), checks=list(checks), rules=list(rules),
                guidance=pack.get("guidance") or pack["knowledge"][:400],
                enabled=True, files={"knowledge":sha(pack["knowledge"].encode())}, pinned=False)


def _registered_twfe(s):
    return [r["body"] for r in s.heads(METHOD) if r["body"].get("status") == "registered"]


def _evidenced_twfe_diags(payload):
    supported = set()
    if isinstance(payload, dict):
        if "rounds" in payload:
            supported.add("singleton")
        if "within_ss" in payload:
            supported.add("within_ss")
        if "rank" in payload:
            supported.add("rank")
        if "cluster" in payload:
            supported.add("cluster")
    return supported


def evaluate_proof(s, body):
    b = body if isinstance(body, dict) else {}
    proof = b.get("proof")
    obligation = b.get("proof_obligation")
    binding = b.get("proof_binding")
    stored_status = b.get("proof_status")
    if not proof:
        if stored_status == "needs_reevaluation":
            return dict(status="needs_reevaluation", verified=False, binding_valid=False,
                        reason="前提、设计或实现已变更，原证明需重新评估")
        if obligation:
            return dict(status="unverified", verified=False, binding_valid=False,
                        reason=f"已声明方法证明义务 {obligation}，尚无实测 Lean 核验证书")
        return dict(status="none", verified=False, binding_valid=False, reason="未绑定证明义务")
    if not isinstance(binding, dict) or any(k not in binding or binding[k] in (None, "") for k in PROOF_BINDING_KEYS):
        return dict(status="unverified", verified=False, binding_valid=False,
                    reason="缺少实际 Lean 核验绑定证据 (proof_binding)，不能判定为已验证")
    if proof not in runtime.KNOWN_THEOREMS or binding.get("theorem") != proof:
        return dict(status="unverified", verified=False, binding_valid=False,
                    reason="声明的定理名称未在定理库核验或与绑定记录不匹配")
    impl_hashes = {k: sha(v.encode()) for k, v in (b.get("implementations") or {}).items()}
    if (impl_hashes != binding.get("implementations_sha256")
            or digest(b.get("design")) != binding.get("design_digest")
            or (b.get("assumptions") or "").strip() != (binding.get("assumptions") or "").strip()):
        return dict(status="needs_reevaluation", verified=False, binding_valid=False,
                    reason="方法实现、研究设计或适用前提与证明绑定不一致，需重新核验")
    if s is not None:
        try:
            plan_rec = s.get(binding["plan"], PLAN)["body"]
            lean_att = s.get(binding["lean_attempt"], ATTEMPT)["body"]
            comp_att = s.get(binding["attempt"], ATTEMPT)["body"]
        except Problem:
            return dict(status="unverified", verified=False, binding_valid=False,
                        reason="引用的计划或核验尝试记录不存在")
        lean_res = lean_att.get("result") or {}
        comp_res = comp_att.get("result") or {}
        if (digest(plan_rec) != binding["plan_digest"]
                or (plan_rec.get("proof") or {}) != binding["lock"]
                or lean_att.get("plan") != binding["plan"]
                or lean_att.get("node") != "lean"
                or not lean_res.get("success")
                or lean_res.get("binding") != binding["plan_digest"]
                or lean_res.get("lock") != binding["lock"]
                or lean_res.get("checked") != binding["checked"]
                or comp_att.get("plan") != binding["plan"]
                or not comp_res.get("success")
                or comp_res.get("program") != binding["program_sha256"]):
            return dict(status="unverified", verified=False, binding_valid=False,
                        reason="核验绑定记录与实际运行或尝试摘要不符")
        if not h_assets.addons(s).get("economics.lean", {}).get("enabled", True):
            return dict(status="expired", verified=False, binding_valid=False,
                        reason="Lean 4 验证插件已停用，当前证明状态已失效")
    try:
        current_lock = runtime.verifier()
    except (OSError, ValueError, Problem):
        return dict(status="expired", verified=False, binding_valid=False,
                    reason="Lean 工具链不可用或验证依赖已变化，证明已失效")
    if current_lock != binding["lock"] or code_digest() != binding["code"]:
        return dict(status="expired", verified=False, binding_valid=False,
                    reason="Lean 定理锁、环境或核验代码已变更，原证明已失效")
    return dict(status="verified", verified=True, binding_valid=True,
                reason=f"已通过实测 Lean 证书核验：{proof}")


def annotate_method(record, current=True, s=None):
    b = record["body"]
    out = dict(record)
    ev = evaluate_proof(s, b)
    body_view = dict(b, proof_status=ev["status"], proof_evaluation=ev)
    if b.get("proof_status") and b.get("proof_status") != ev["status"]:
        body_view["_stored_proof_status"] = b.get("proof_status")
    out["body"] = body_view
    notices = []
    if not current:
        notices.append("历史只读版本，不可改写")
    if b.get("proof") and b.get("origin") != "registered":
        est = (b.get("design") or {}).get("estimator", "")
        if "Sen" in b.get("name", "") or (est and est not in ("xtreg fe", "TWFE", "双向固定效应")) or (b.get("receipt") and not ev["verified"] and ev["status"] != "expired"):
            notices.append("历史误配提示：该版本保留了非本方法验证的理论或证明引用，仅供溯源；请使用纠正后的版本")
    if b.get("proof") and not ev["verified"] and ev["status"] == "unverified" and not any("历史误配提示" in n for n in notices):
        notices.append("真实状态提示：" + ev["reason"])
    if ev["status"] == "expired":
        notices.append("证明失效提示：" + ev["reason"])
    if ev["status"] == "needs_reevaluation":
        notices.append("前提或实现已变更，证明引用待重新评估")
    out["_read_only"] = not current
    if notices:
        out["_scope_notice"] = "；".join(notices)
    return out


def active(s,key,kind):
    r=s.get(key,kind)
    require(s.current(r) and r["body"].get("enabled",True) and r["body"].get("status")!="disabled",
            "版本已变化或停用")
    return r


def initialize(s):
    skill=upstream()
    require(skill["pinned"],"首次安装需指定审阅提交")
    if _find_upstream_skill(s):
        raise Problem(409, "SKILL_ALREADY_INSTALLED", "Stata for Economists 已安装，请选择检查更新、启用或版本历史")
    sr=s.append(SKILL,skill)
    existing_twfe = _find_builtin_twfe(s)
    if existing_twfe:
        return existing_twfe
    return s.append(METHOD,builtin(sr))


def modify(s,b,ledger=None):
    action=b["action"]
    if action=="install":
        return initialize(s)
    if action=="plugin":
        m=b["manifest"]
        runtime.validate(m)
        require("adapter" in m or m.get("kind")=="runtime","需要独立适配程序或运行提供者配置")
        probe_info=None
        if m.get("kind")=="runtime" and ledger is not None:
            probe_info=runtime.probe(ledger,m)
        existing=next((h for h in s.heads(PLUGIN) if h["body"]["manifest"]["name"]==m["name"]),None)
        body=dict(manifest=m,enabled=True)
        if probe_info:
            body["probe"]=probe_info
        if existing:
            if b.get("expected"):
                require(b["expected"]!="__new__" and existing["id"]==b["expected"],"插件版本已变化，请刷新后再试")
            require(existing["body"]["manifest"]!=m,"该插件版本与当前版本内容完全相同")
            return s.append(PLUGIN,body,existing["stream"],existing["id"])
        require(b.get("expected") in (None,"__new__"),"插件已被安装或状态已变化，请刷新后在更新预览中操作")
        return s.append(PLUGIN,body)
    if action=="skill":
        body=normalize_skill_package(b["package"])
        existing=next((h for h in s.heads(SKILL) if _skill_key(h["body"])==_skill_key(body)),None)
        if existing:
            if b.get("expected"):
                require(b["expected"]!="__new__" and existing["id"]==b["expected"],"工作流版本已变化，请刷新后再试")
            require(existing["body"]!=body,"该工作流版本与当前版本内容完全相同")
            return s.append(SKILL,body,existing["stream"],existing["id"])
        require(b.get("expected") in (None,"__new__"),"工作流已被安装或状态已变化，请刷新后在更新预览中操作")
        return s.append(SKILL,body)
    if action=="method":
        m=b["method"]
        require(isinstance(m, dict),"方法数据格式无效")
        runtime.reject_hooks(m)
        require(all(isinstance(m.get(k),str) and m[k].strip() for k in
                    ("name","author","source","location","license","estimand","assumptions","theory",
                     "reason","counterexample","literature")) and m.get("origin") in ("paper","user","agent"),
                "请补齐来源、估计对象、理论和反例")
        programs=m.get("implementations",{})
        require(isinstance(programs,dict) and all(isinstance(v,str) for v in programs.values()),"实现无效")
        if m.get("skill"):
            active(s,m["skill"],SKILL)
        source=b.get("attempt")
        twfe_refs=_registered_twfe(s)
        design=m.get("design")
        inspiration=m.get("inspiration")
        proof=m.get("proof")
        proof_obligation=m.get("proof_obligation")
        if proof is not None:
            require(isinstance(proof,str) and proof.strip(),"证明名称格式无效")
            proof=proof.strip()
        if proof_obligation is not None:
            require(isinstance(proof_obligation,str),"证明义务格式无效")
            proof_obligation=proof_obligation.strip() or None
        proof_status="none"
        proof_binding=None
        library_theorem=m.get("library_theorem")
        diags=m.get("diagnostics",[])
        require(isinstance(diags,list) and all(isinstance(x,str) for x in diags),"诊断条件格式无效")
        parent=s.get(b["parent"],METHOD) if b.get("parent") else None
        if source:
            a=s.get(source,ATTEMPT)["body"]
            require(a["result"]["success"],"只能引用实际完成的尝试")
            plan_rec=s.get(a["plan"],PLAN)["body"]
            state_rec=s.latest(STATE,a["plan"])["body"]
            is_pilot=bool(plan_rec.get("pilot"))
            programs={a["node"]:a["job"]["source"]}
            m=dict(m,source=source,location=a["plan"],receipt=a["result"]["receipt"])
            if not is_pilot:
                design=plan_rec["design"]
                require(m["assumptions"].strip()==design["assumptions"].strip(),
                        "候选适用前提须与实际冻结探索规格一致，不得继承无关前提")
                est=design.get("estimator","")
                if est not in ("xtreg fe","TWFE","双向固定效应"):
                    for ref in twfe_refs:
                        require(m["theory"].strip()!=ref["theory"].strip(),"不得自动继承无关的双向固定效应理论")
                        require(m["literature"].strip()!=ref["literature"].strip(),"不得自动继承无关预设文献")
                require(not proof,"当前探索尝试未通过对应 Lean 证明，不得挂接证明证书")
                supported=_evidenced_twfe_diags(a["result"].get("payload",{}))
                bad_diags=[d for d in diags if d in TWFE_ONLY_DIAGS and d not in supported]
                require(not bad_diags,"诊断条件与当前运行产物不匹配，不得继承 TWFE 诊断："+"、".join(bad_diags))
            else:
                design=plan_rec["design"]
                expected_assump=(design.get("assumptions") or plan_rec.get("assumptions") or "").strip()
                require(m["assumptions"].strip()==expected_assump,
                        "子试验候选适用前提须与冻结试验规格一致")
                library_theorem=library_theorem or runtime.theorem_library_info()
                if not proof_obligation:
                    proof_obligation=library_theorem["theorem"]
                if proof:
                    require(proof in runtime.KNOWN_THEOREMS,"未知的 Lean 定理名称，不能绑定证书")
                    lean_node=state_rec["nodes"].get("lean",{})
                    require(plan_rec.get("proof") and lean_node.get("state")=="done" and lean_node.get("latest")
                            and proof==plan_rec["proof"].get("theorem"),"未启用 Lean 或证明未完成，不得授予已证明状态")
                    lean_att=s.get(lean_node["latest"],ATTEMPT)["body"]
                    lean_res=lean_att.get("result") or {}
                    require(lean_att.get("plan")==a["plan"] and lean_att.get("node")=="lean"
                            and lean_res.get("success") is True
                            and lean_res.get("binding")==digest(plan_rec)
                            and lean_res.get("lock")==plan_rec["proof"]
                            and lean_res.get("checked"),"Lean 核验凭据与当前计划不匹配")
                    if a["node"]=="Python":
                        pl=a["result"].get("payload") or {}
                        require(pl.get("diagnostic")=="ok" and pl.get("residual_ss",0)>0,
                                "残差平方和未通过非退化诊断，不能绑定斜率唯一性证书")
                    proof_obligation=proof
                    proof_binding=dict(
                        theorem=proof,
                        source_file=runtime.KNOWN_THEOREMS[proof]["file"],
                        source_sha256=plan_rec["proof"]["source"],
                        checked=lean_res["checked"],
                        axioms=list(runtime.KNOWN_THEOREMS[proof]["axioms"]),
                        lock=plan_rec["proof"],
                        plan=a["plan"],
                        plan_digest=digest(plan_rec),
                        lean_attempt=lean_node["latest"],
                        attempt=source,
                        program_sha256=a["result"]["program"],
                        implementations_sha256={k:sha(v.encode()) for k,v in programs.items()},
                        assumptions=m["assumptions"],
                        design_digest=digest(design),
                        code=plan_rec["code"],
                    )
            if plan_rec.get("method") and not inspiration:
                orig=s.get(plan_rec["method"],METHOD)["body"]
                note=("关联派生来源，采用新规格与独立实现，不自动继承原证明"
                      if plan_rec.get("method_binding")=="derived"
                      else "仅运行上下文来源，不自动继承理论与证明")
                inspiration=dict(method_id=plan_rec["method"],name=orig["name"],
                                 binding=plan_rec.get("method_binding"),note=note)
        else:
            require(m["origin"]!="agent","Agent 候选需有实际尝试")
            if proof:
                require(proof in runtime.KNOWN_THEOREMS,
                        f"未知的 Lean 定理名称：{proof}；客户端不可自行伪造定理或声明已证明")
                require(parent is not None,"手工或复制方法没有实测 Lean 运行证书绑定，不得直接声明 proof；请仅声明 proof_obligation 或先完成含 Lean 的子试验")
                pb=parent["body"]
                parent_ev=evaluate_proof(s,pb)
                same_core=all(k_val==pb.get(k_name) for k_name,k_val in (
                    ("implementations",programs),("assumptions",m["assumptions"]),
                    ("estimand",m["estimand"]),("theory",m["theory"]),("design",design)))
                require(same_core,"模板、适用前提、理论、估计对象或实现已变更，原 Lean 证明需重新评估，不得直接沿用")
                require(parent_ev["verified"] and pb.get("proof")==proof,
                        "父方法本身缺少有效的实测 Lean 证书绑定，复制方法不能授予已证明状态")
                proof_obligation=proof
                proof_binding=pb["proof_binding"]
        if parent and not source:
            pb=parent["body"]
            changed=any(k_val!=pb.get(k_name) for k_name,k_val in (
                ("implementations",programs),("assumptions",m["assumptions"]),
                ("estimand",m["estimand"]),("theory",m["theory"]),("design",design)))
            if (pb.get("proof") or pb.get("proof_obligation")) and not proof and changed:
                proof_obligation=proof_obligation or pb.get("proof_obligation") or pb.get("proof")
                proof_status="needs_reevaluation"
        data={k:m[k] for k in ("name","author","source","location","license","estimand","assumptions",
                                  "theory","reason","counterexample","literature","origin")}
        data.update(status="candidate",parent=b.get("parent"),implementations=programs,skill=m.get("skill"),
                    diagnostics=diags,proof=proof,proof_obligation=proof_obligation,
                    proof_status=proof_status,proof_binding=proof_binding,
                    library_theorem=library_theorem,design=design,inspiration=inspiration)
        if source:
            data["receipt"]=m["receipt"]
        ev=evaluate_proof(s,data)
        data["proof_status"]=ev["status"]
        if parent and not b.get("fork"):
            return s.append(METHOD,data,parent["stream"],parent["id"])
        return s.append(METHOD,data)
    r=s.get(b["id"])
    require(r["kind"] in (SKILL,METHOD,PLUGIN) and s.current(r),"请选择最新版本")
    data=r["body"]
    if action=="review":
        require(r["kind"]==METHOD and data["status"]=="candidate" and b["note"].strip(),"需要人工审阅")
        require(not b.get("proof") and not b.get("proof_status"),"人工审阅仅核对来源与复用性，禁止直接晋升 Lean 证明状态")
        scope=str(b.get("review_scope") or "仅人工核对来源、适用条件与程序可复用性；不构成数学证明或因果接纳").strip()
        ev=evaluate_proof(s,data)
        data=dict(data,status="reviewed",proof_status=ev["status"],review=b["note"],review_scope=scope,reviewer=s.actor.id)
    elif action=="rollback":
        old=s.get(b["version"],r["kind"])
        require(old["stream"]==r["stream"] and old["id"]!=r["id"],"不能跨身份或回退至当前正在使用的版本")
        data=old["body"]
        if r["kind"]==METHOD:
            ev=evaluate_proof(s,data)
            data=dict(data,proof_status=ev["status"])
    elif action=="update":
        require(r["kind"]==SKILL and _is_upstream_skill(data),"选择上游工作流")
        if b.get("expected_version"):
            require(b["expected_version"]==r["id"],"工作流版本已变化，请刷新后再试")
        data=upstream()
        require(digest(data)==b["expected"],"请先查阅更新差异")
    elif action=="toggle":
        data=dict(data,status="disabled") if r["kind"]==METHOD else dict(data,enabled=not data["enabled"])
    else:
        raise ValueError("未知操作")
    return s.append(r["kind"],data,r["stream"],r["id"])
