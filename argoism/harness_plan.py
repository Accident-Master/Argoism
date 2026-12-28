"""The executable scope is computed by the Hub. Client JSON never defines tool bodies."""
from pathlib import Path
from argoism.core import digest, sha, now
from argoism.study_service import design, epoch, require, stale, bound_session
from argoism.study_input import sample, FIELDS, csv_text
from argoism.harness_intent import resolve_goal, bind_input, verify_metrics
from argoism import harness_local
from argoism.harness_clients import CAPS, pricing, configured
from argoism.harness_assets import PLAN, ASSET, LEAN, addons


def policy():
    cfg=sample()
    fields=["减排","就业","可达性"]
    rows=[FIELDS+fields]
    # Three pairwise revealed trade-offs and a separate, unlabelled counterfactual.
    for i,(a,b,x,y) in enumerate([
        ("清洁供热;节能改造","就业补贴;实训",[4,1,1],[2,2,1]),
        ("岗位培训;园区服务","支线公交;换乘",[1,4,1],[1,2,2]),
        ("通勤快线;无障碍","屋顶光伏;储能",[1,1,4],[2,1,2]),
        ("慢行网络;接驳","低碳园区;技改",[2,1,4],[4,2,1])],1):
        e=f"P{i}"
        for j,(members,values) in enumerate([(a,x),(b,y)]):
            code=e+"AB"[j]
            rows.append([e,"澄江市（虚构）","市级","预算决策",f"2025-0{i}-15","一期","封闭比选",code,members,
                "未知" if i==4 else ["是","否"][j],"是","支出 10 ≤ 额度 10，均通过资格审核","","2024-12-18","预期",
                "反事实" if i==4 else "拟合",code,"虚构预算审查单","练习编制组","2024-12-10",f"附表 {i} 第 {j+1} 行",
                "fixture:"+code,"虚构教学",*values])
    cfg.update(title="澄江市政策组合",csv=csv_text(rows),
               goals=[dict(field=k,unit="分",sign=1,scale="1") for k in fields])
    return cfg


def code():
    return digest({p.name:sha(p.read_bytes()) for p in Path(__file__).parent.glob("harness*.py")})


def plan(ledger,s,d):
    goal=d["goal"].strip()
    mode=d.get("mode","local")
    template=d.get("template","policy")
    require(0<len(goal)<=500 and mode in CAPS,"请描述目标并选择客户端")
    require(set(d)<={"goal","mode","template","project","reference","location","plugin","lean","parallel","seconds","budget",
                     "principal","transmit","previous","attempts","review"},"存在未获支持的选项。自动路径不接受留出答案")
    require(template in ("policy","demo","conflict","unknown","firm","public"),"未登记的研究方法")
    cfg=policy() if template=="policy" else sample(template)
    source=None
    if d.get("project"):
        source=s.get(d["project"],"v1_project")
        cfg=source["body"]["spec"]["config"].copy()
        require(not (cfg.get("theory_only") or cfg["stata"]),"纯理论和 Stata 请使用手动研究项目")
    if d.get("previous"):
        s.get(d["previous"],PLAN)
    cfg.update(lean=d.get("lean",False),budget=20,seconds=90)
    ref=None
    if d.get("reference"):
        a=s.get(d["reference"],ASSET)
        ref=dict(id=a["id"],version=a["version"],hash=a["body"]["hash"],title=a["body"]["title"],
                 location=d["location"].strip(),compute=a["body"]["compute"])
        require(0<len(ref["location"])<=200,"请定位到页、行或时间段")
    installed=addons(s)
    spec=design(ledger,s.sql,s.actor,cfg)
    intent=resolve_goal(goal,d,installed,cfg)
    inputs=bind_input(intent,spec,source)
    scores=intent["method"]=="scores"
    locks={}
    for key in filter(None,[intent["plugin"],LEAN["id"] if cfg["lean"] else None]):
        require(key in installed and installed[key]["enabled"],"所选插件未安装或已停用")
        locks[key]=installed[key]["manifest"]
    principal=d.get("principal") if mode=="external" else None
    if mode=="external":
        require(bound_session(s.sql,principal,spec) and s.sql.execute("""SELECT 1 FROM delegations
            WHERE principal_id=? AND delegator_id=? AND revoked_at IS NULL AND expires_at>?
            AND EXISTS(SELECT 1 FROM json_each(scopes_json) WHERE value='run')""",
            (principal,s.owner,now())).fetchone(),"请先绑定有效运行委托")
    tasklimit=d.get("attempts",2)
    seconds=d.get("seconds",600)
    parallel=d.get("parallel",3)
    budget=d.get("budget",0)
    require(all(type(v) is int for v in (seconds,parallel,budget,tasklimit)) and 5<=seconds<=86400
            and 1<=parallel<=6 and 1<=tasklimit<=3 and 0<=budget<=1000000,"无效的时间、并发、费用或尝试上限")
    provider=None
    if mode=="deepseek":
        require(configured(),"未配置服务端 DEEPSEEK_API_KEY")
        require(template=="policy" and not source and d.get("transmit") is True,"只允许外发虚构政策样例的匿名计数与权重区间")
        provider=pricing()
        require(budget>=2*provider["per_call"],"费用上限不足两次调用")
    dag={}
    local_model=None
    diagnostics={}
    if mode=="model":
        require(not scores,"仅列统计请选本机自动或托管规则，模型诊断会扩大范围")
        local_model=harness_local.lock()
        diagnostics=harness_local.PROBES
    if mode not in ("local","model"):
        dag["dispatch"]=[]
    start=list(dag)
    for name in spec["items"]:
        dag[name]=["weights:0"] if name in ("lean","python") else start
    if intent["plugin"]:
        require(intent["plugin"]!=LEAN["id"],"请用证明开关选择 Lean")
        dag["metrics"]=start
    if diagnostics:
        probes=["probe:"+k for k in diagnostics]
        dag.update({k:[] for k in probes})
        dag["synthesis"]=probes
    require(not (scores and d.get("review")),"原始分数汇总无偏好排除规则，请核对目标")
    if d.get("review") or spec["data"].get("incomplete"):
        dag["review"]=start
    if provider:
        dag["summary"]=["weights:0","finite","python"]
    dag["report"]=list(dag)
    rules={"validation":"冻结输入、精确求解、Python 独立回代，保留空集与所有排除",
           "repair":"仅纯计算瞬时错误可按次数重试，外部调用结果未知须先对账",
           "stop":"撤销、到期、环境变化或费用上限，实质性调整须修订",
           "transfer":"仅虚构练习的匿名比较数、排序状态及区间" if provider else
                      "仅向绑定受托人提供任务名、状态和摘要" if principal else "无外发"}
    if scores:
        rules["validation"]="仅按冻结范围计算列统计，不估计偏好"
    if local_model:
        rules["transfer"]="只向本机离线模型提供匿名计数，三项诊断各择一工具"
    directives={"report":["appendix"]}
    if "python" in dag:
        directives["python"]=["vertices"]
    return dict(schema=2,revision=1,local_model=local_model,diagnostics=diagnostics,
                directives=directives,intent=intent,input=inputs,rules=rules,goal=goal,mode=mode,spec=spec,dag=dag,plugins=locks,engine=code(),
                principal=principal,provider=provider,epoch=epoch(s.sql,s.owner),reference=ref,
                project=source and source["id"],previous=d.get("previous"),limits=dict(seconds=seconds,
                parallel=parallel,micro_usd=budget,attempts=tasklimit),request=d,site="本机 · A0",
                deliverables=["报告","列统计" if scores else "精确计算与独立回代","证据 ZIP"],reveal=False)


def invalid(ledger,s,p):
    if "metrics" in p.get("dag",{}) and "metrics" not in p.get("input",{}):
        return "旧版统计计划未冻结独立的列和样本范围，请重新预演。已归档的结果仍可查看"
    if epoch(s.sql,s.owner)!=p["epoch"] or p["engine"]!=code():
        return "身份纪元或执行代码变化"
    if p["principal"] and not bound_session(s.sql,p["principal"],p["spec"]):
        return "会话已撤销或到期"
    if p.get("local_model"):
        try:
            if p["local_model"]!=harness_local.lock():
                return "离线模型已变化"
        except Exception:
            return "离线推理依赖不可用"
    current=addons(s)
    for key,m in p["plugins"].items():
        if not current.get(key,{}).get("enabled") or current[key]["manifest"]!=m:
            return "插件停用或版本已变化"
    return stale(ledger,s.sql,{"body":p})


def summary(p,results):
    result=results["weights:0"]
    return dict(status=result["status"],bounds=[[b["low"],b["high"]] for b in result["bounds"]],
                comparisons=len(result["constraints"]),ordering=results["finite"]["status"])


def report(p,results,nodes):
    data=p["spec"]["data"]
    scores=p["intent"]["method"]=="scores"
    lines=[p["goal"],"研究报告 · "+p["spec"]["config"]["mode"]+" · 未接纳",p["input"]["title"]]
    if p["intent"]["plugin"]:
        verify_metrics(p["input"]["metrics"],results["metrics"],p["plugins"][p["intent"]["plugin"]])
    if scores:
        lines.append(p["rules"]["validation"])
    else:
        a=summary(p,results)
        main=p["input"]["preference"]
        lines.extend(["权重识别 · "+"、".join(main["fields"])+" · "+main["scope"],
                      "有限菜单排序："+a["ordering"],
                      f'{a["comparisons"]} 项有效比较，{len(data["excluded"])} 条排除记录。'])
    for k,r in results.items():
        if k.startswith(("weights:","scenario:")):
            label="基准权重" if k=="weights:0" else "误差 "+k.split(":")[1] if k.startswith("weights:") else "情景 "+k.split(":")[1]
            lines.append(label+" · "+r["status"]+" "+"   ".join(
                f'{g["field"]} [{b["low"]}, {b["high"]}]' for g,b in zip(p["spec"]["config"]["goals"],r["bounds"])))
            if r.get("conflict"):
                lines.append("冲突比较 · "+"、".join(x["event"] for x in r["conflict"]))
            for typ,caption in [("predictions","留出预测"),("counter","反事实")]:
                for e,choice in r.get(typ,{}).items():
                    lines.append(caption+" "+e+" · "+"、".join(choice["possible"]))
        elif k=="summary":
            lines.append("模型解读（未经核实） "+r["message"]["content"])
        elif k=="metrics":
            pairs=zip(r["fields"],r["values"],r["counts"],r["omitted"],strict=True)
            lines.extend([f'列统计 · {r["manifest"]["name"]} · {r["scope"]} {r["rows"]} 行 · {r["missing"]}',
                          "、".join(f"{f} {v}（有效 {n}，略去 {missing}）" for f,v,n,missing in pairs),
                          "统计输入 SHA-256 · "+r["receipt"]["input"]])
        elif k=="ols":
            lines.append("描述性回归 · "+str(r))
        elif k not in ("dispatch","finite"):
            lines.append({"lean":"形式证明","python":"独立核验","review":"研究者说明"}.get(k,k)+" · "+r.get("status",""))
    for row in data.get("excluded",[]):
        lines.append(f'排除 · {row["event"]} 第 {row["row"]} 行 · {row["reason"]}')
    for k,v in nodes.items():
        lines.extend(k+" · 研究者批注 · "+text for text in v["instructions"])
    if not scores:
        lines+=["有限菜单相容不等于一般预算上的凹效用识别。权重以可行菜单、尺度、可加性与偏好稳定为条件。预测为集合，不能解释为因果。"]
    if p["reference"]:
        ref=p["reference"]
        lines.append("引文（仅定位） "+ref["title"]+" · "+ref["location"]+" · "+ref["hash"])
    appendix=None
    if nodes["report"].get("direction",{}).get("choice")=="appendix":
        # No new hypothesis or input. Reconcile each reported artifact against its immutable node.
        appendix=[dict(task=k,artifact=nodes[k]["artifact"],sha256=digest(results[k])) for k in sorted(results)]
        lines.append("核验附录 · 各分支结果 SHA-256")
        lines.extend(x["task"]+" "+x["sha256"] for x in appendix)
    return dict(text="\n\n".join(lines),appendix=appendix,links={k:v.get("artifact") for k,v in nodes.items() if v.get("artifact")})
