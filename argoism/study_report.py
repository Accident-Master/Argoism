"""Reproducible study outputs for a single selected revision."""
from fractions import Fraction
from xml.sax.saxutils import escape
from argoism.core import canonical


def chart(title, rows):
    width=max([980,len(title)*17+60]+[len(s)*17+60 for s,_ in rows])
    y=64
    elements=[]
    for label,b in rows:
        elements.append(f'<text x="28" y="{y}">{escape(label)}</text>')
        y+=30
        if b:
            a,c=[36+(width-72)*float(Fraction(b[k])) for k in ("low","high")]
            elements.append(f'<path d="M36 {y-6}H{width-36}" stroke="#dbe2ee" stroke-width="6"/><path d="M{a} {y-6}H{c}" stroke="#2855e8" stroke-width="9" stroke-linecap="round"/>')
            y+=34
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{y}" viewBox="0 0 {width} {y}">'
            '<rect width="100%" height="100%" fill="white"/><g font-family="Microsoft YaHei, sans-serif" font-size="16" fill="#213656">'
            f'<text x="28" y="30" font-weight="bold">{escape(title)}</text>'+''.join(elements)+'</g></svg>')


def append_report(files,plan,run,validation,stale):
    spec=plan["body"]["spec"]
    cfg=spec["config"]
    d=spec["data"]
    result=run.get("results",{})
    prefix=("虚构演示" if cfg["synthetic"] else "公开资料，待核验")+f' · R{plan["version"]} · '+plan["id"]
    h=cfg.get("hypothesis",{})
    lines=["# "+cfg["title"],prefix,stale,"## 研究问题与识别假设",
           h.get("question","未单列问题"),h.get("mechanism",""),cfg["theory"]["assumption"],
           "备择解释为"+cfg["theory"]["alternative"]+"。拒绝条件为"+cfg["theory"]["reject"],
           "推断边界为"+cfg["theory"]["boundary"],"## 样本与来源",
           f'方案 {len(d["rows"])} 行，有效比较 {len(d["constraints"])} 条，排除说明 {len(d["excluded"])} 条。按事件及方案回查事件与来源表。']
    if cfg.get("theory_only"):
        lines[-1]="纯理论，经验样本不适用。"
    reg=spec.get("registry",{})
    lines.extend(["理论版本摘要 "+reg.get("theory_digest","旧版未记录"),"引用 "+canonical(reg.get("reference")),
                  "权限与预算核对 "+canonical(reg.get("checks")),"跨主体依据 "+cfg["theory"].get("pool","")])
    for x in d["excluded"]+d.get("warnings",[]):
        lines.append(f'- {x["event"]} 第 {x["row"]} 行　{x["reason"]}')
    lines+=["## 主分析与敏感性","误差仅用于拟合。预测要求精确最优。权重边界不表示置信水平。"]
    for k,res in result.items():
        if not k.startswith(("weights:","scenario:")):
            continue
        label=canonical(cfg["scenarios"][int(k.split(":")[1])]) if k.startswith("scenario:") else "拟合误差 "+res["tolerance"]
        lines.append("### "+label+" · "+res["status"])
        intervals=[]
        for i,(g,b) in enumerate(zip(cfg["goals"],res["bounds"]),1):
            tag=f'{i}. {g["field"]}（{g["unit"]}）　[{b["low"]}, {b["high"]}]'
            intervals.append((tag,b))
            lines.append(tag)
        if intervals:
            name="联合约束下的边际界.svg" if k=="weights:0" else "情景-"+k.replace(":","-")+".svg"
            files[name]=chart(prefix+" · "+label+" · 边际权重 0 至 1",intervals)
        if res.get("prior_only"):
            lines.append("没有额外识别信息，以下预测仅由先验和菜单推出。")
        for group in ("predictions","counter"):
            for event,r in res.get(group,{}).items():
                lines.append(("反事实" if group=="counter" else "留出预测")+f' {event}　'+("唯一支持 "+r["robust"] if r["robust"] else "不能唯一判定，可能为 "+"、".join(r["possible"])))
        if res.get("conflict"):
            edges=[(f'{r["event"]}　{r["chosen"]} ≥ {r["other"]}　Δw ≥ −{res["tolerance"]}　差向量 {r["delta"]}　来源 '+"/".join(r["sources"]),None) for r in res["conflict"]]
            files["权重矛盾-"+k.replace(":","-")+".svg"]=chart(prefix+" · 线性模型 · 无共同权重 · "+label,edges)
            lines.extend(a for a,_ in edges)
    finite=result.get("finite",{})
    lines+=["## 有限比较与反例",finite.get("status","未运行")]
    if finite.get("cycle"):
        edges=[(f'{i}. {r["chosen"]}  {"＞" if r["strict"] else "≥"}  {r["other"]}　→　{r["event"]}　来源 '+"/".join(r["sources"])+"　"+r["basis"],None) for i,r in enumerate(finite["cycle"],1)]
        files["严格矛盾环.svg"]=chart(prefix+" · 有限排序 · 末项接回首项",edges)
        lines.extend(a for a,_ in edges)
    lines+=["## 留出与基线"]
    if validation and validation[0].get("n"):
        v=validation[0]
        lines+=[v["status"],f'集合覆盖 {v["hits"]}/{v["n"]}，唯一正确 {v["unique_hits"]}/{v["n"]}，平均大小 {v["mean_size"]}，无法判定 {v["ambiguous"]}。全菜单覆盖 {v["baseline_hits"]}/{v["n"]}，平均大小 {v["baseline_mean"]}。']
    else:
        lines.append("旧口径，仅供追溯" if validation else "未验证")
    lines+=["## 命题、执行与限制",spec["proof"],"内置命题回执见命题与证明表。端点仅核可行性。无解诊断、枚举完备性、数据真实性与因果识别未形式化。",
            "计量结果只描述原单位的线性相关。少聚类须谨慎，不据此断言政策效果。"]
    for item in run.get("log",[]):
        lines.append(" · ".join([item["item"],item["state"],item.get("run_id",""),item.get("error","")]))
        t=item.get("trace")
        if t:
            lines.append("经验样本不适用，命题 "+"、".join(t["propositions"]) if t["sample"]=="不适用" else
                         f'输入 {t["input_count"]} 行，分析 {len(t["events"])} 事件 {len(t["rows"])} 行，留出菜单 {len(t["holdout"])} 行，反事实 {len(t["counter"])} 行。样本摘要 {t["sample"]}。失败项仅列计划范围。')
    if run.get("error"):
        lines.append(run["error"])
    for k in ("ols","stata"):
        if k in result:
            r=result[k]
            if k=="stata":
                r=dict(slope=r["terms"][1]["coefficient"],intercept=r["terms"][0]["coefficient"])
            lines.append(f'{k} 斜率 {r["slope"]}，截距 {r["intercept"]}。样本键和环境见研究记录，适用的原值与 Holm 见检验族。')
    lines+=["## 复核","使用相同产品代码和 uv.lock，运行 python tools/replay_study.py 证据包.zip。只复算已完成的核心数值。历史包需用对应版本。"]
    files["中文研究报告.md"]="\n\n".join(lines)
