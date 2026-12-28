"""Local, bounded grammar. Every clause must resolve before a plan can be frozen."""
import re

from argoism.core import digest
from argoism.study_policy import absent
from argoism.study_service import require


# A negative method clause is not a general-purpose instruction to discard text.
_NO_WEIGHTS = re.compile(
    r"(?:不要|不需要|不再|无需|禁止|不)(?:做|进行|运行|分析|估计|计算|求|识别)?"
    r"(?:目标)?(?:权重|偏好|偏好权重)(?:估计|识别|分析|计算)?")
_EXCLUDE = re.compile(r"(?:不要统计|不统计|排除|去掉|剔除|不包含|不含)(.+)")
_MEDIAN = re.compile(r"(?:中位数|中位值|median)$",re.I)
_JOIN = re.compile(r"、|和|与|及|以及")
_ALL = {"所有列","全部列","全列","各列","所有目标列","全部目标列","各目标列"}
_PREFIX = re.compile(r"^(?:请帮我|帮我|请)?(?:仅仅|仅|只)?(?:统计|计算|求|汇总)?")
_ROW = "原始全行（包含反事实行）"
_MISSING = "逐列略去空值"


def _fields(expression,available):
    """Recognize complete field tokens, never substrings or the known subset."""
    names=_JOIN.split(expression)
    require(not any(f in expression and _JOIN.search(f) for f in available),
            "列名含连接词，不能可靠区分单列与多列。请改用无歧义的目标列名或手动研究")
    unknown=[name for name in names if name not in available]
    require(not unknown and len(set(names))==len(names),
            ("部分匹配，" if 0<len(unknown)<len(names) else "")+f"字段不存在、未授权或表述不明确：{'、'.join(unknown) or expression}。"
            f"请从本机目标列选择：{'、'.join(available)}")
    return names


def _weight_clause(clause,fields,title):
    # The primary method only supports the entire configured objective vector.
    # A named subset must never expand to the whole vector.
    op=r"(?:估计|计算|求解|识别|检验|分析|核对|求)?"
    concept=r"(?:偏好权重|权重|偏好|目标权衡|权衡|效用|相容性?|偏序|afriat|weights?|preference)"
    expr=re.sub(r"^(?:请帮我|帮我|请)?(?:仅|只)?"+op,"",clause)
    expr=expr.removeprefix(title+"的")
    general=re.fullmatch(r"(?:虚构|修订后的)?(?:可行性未知时哪些)?"
                    r"(?:(?P<n>[二两双三四五2-5])?目标(?:选择)?的?)?"+concept+
                    r"(?:估计|识别|分析|计算|能否唯一识别|仍然成立)?"
                    r"(?:暂态失败恢复|的工具中断)?",expr,re.I)
    if general:
        if general["n"]:
            n=general["n"].translate(str.maketrans("二两双三四五","222345"))
            require(int(n)==len(fields),"权重目标数与输入不符。当前目标列："+"、".join(fields))
        return True
    city=title.removesuffix("政策组合")
    explicit=re.fullmatch(r"(?:"+re.escape(city)+r"的政策选择如何)?权衡(.+)",expr)
    listed=explicit or re.fullmatch(r"(.+?)的?(?:目标)?权重(?:分析|估计|识别)?",expr)
    if listed:
        requested=_fields(listed[1],fields)
        require(set(requested)==set(fields),"权重识别须使用全部已设目标列："+"、".join(fields))
        return True
    return False


def _scope(goal,fields,chosen,title):
    text=goal.strip().rstrip("。？！?!").strip()
    require(not re.search("访谈|主题编码|质性|采访|interview|录音|转写",text,re.I),
            "尚无自动访谈汇总工具。附件仅可作引文，请在混合研究中核对文本与编码。")
    require(not re.search("因果效应|因果识别|双重差分|工具变量|随机森林|断点回归",text),
            "超出本机规划范围，不会自动替换为权重分析")
    require(not re.search("反事实|拟合|留出|登记行|按用途|样本筛选",text),
            f"暂不支持指定反事实、拟合或留出等样本筛选。列统计仅支持{_ROW}，{_MISSING}。请核对后修订目标或使用手动研究。")
    weights=no_weights=weights_only=median=statistics=False
    include=None
    exclude=[]
    for part in re.split(r"[，,。；;]|(?<=[重好别数值])(?:并且|同时|并|且)(?=仅|只|统计|计算|估计)",text):
        clause=re.sub(r"^(?:并且|同时|并|且|再)","",part.strip()).strip()
        require(clause,"目标分句不完整，需明确研究方法及字段")
        if _NO_WEIGHTS.fullmatch(clause):
            no_weights=True
            continue
        negative=_EXCLUDE.fullmatch(clause)
        if negative:
            exclude.extend(_fields(negative[1],fields))
            continue
        if _weight_clause(clause,fields,title):
            require(not weights,"请只指定一次权重识别范围")
            weights_only=bool(re.match(r"^(?:请帮我|帮我|请)?(?:仅|只)",clause))
            weights=True
            continue
        suffix=_MEDIAN.search(clause)
        generic=chosen and re.match(r"^(?:请)?(?:仅|只)?(?:统计|计算)",clause)
        require(suffix or generic,
                f"无法确定研究方法或约束「{clause}」。请明确要求权重识别或列中位数；本机目标列：{'、'.join(fields)}")
        require(not statistics,"请在一句中列明需要统计的字段，例如：统计"+"、".join(fields)+"的中位数")
        statistics=True
        median=bool(suffix)
        names=_PREFIX.sub("",clause[:suffix.start()] if suffix else clause,count=1)
        require(not (names in fields and (names.endswith("的") or names in _ALL)),
                "字段名与统计限定词重叠，请改用无歧义的目标列名或手动研究")
        if names and names not in _ALL:
            include=_fields(names.removesuffix("的"),fields)
    require(not (weights_only and (statistics or chosen)),"仅做权重识别与附加统计冲突，请澄清目标或取消所选插件")
    require(not (weights and no_weights),"权重识别同时被请求与排除，请澄清")
    require(weights or statistics,"请明确要求权重识别或列中位数")
    require(not exclude or statistics,"请说明排除项对应的列统计；权重识别须使用全部目标列")
    require(not (exclude and weights),"组合任务的排除范围不明确，请直接列明要统计的字段")
    require(not include or not set(include)&set(exclude),"同一目标列同时被指定与排除，请澄清")
    selected=[f for f in fields if (include is None or f in include) and f not in exclude]
    require(selected,"排除后无可用字段。请从本机目标列选择："+"、".join(fields))
    return weights,median,selected


def resolve_goal(goal,request,installed,cfg):
    fields=[g["field"] for g in cfg["goals"]]
    chosen=request.get("plugin")
    weights,median,selected=_scope(goal,fields,chosen,cfg["title"])
    discovery=[]
    for key,record in sorted(installed.items()):
        m=record["manifest"]
        if not record["enabled"] or "scores.read" not in m["permissions"]:
            continue
        discovery.append(dict(id=key,version=m["version"],tool=m["tool"],lock=digest(m)))
    matches=[m["id"] for m in discovery if m["tool"] in ("median",["median"])]
    if median:
        if not chosen:
            require(matches,"需要已启用的中位数扩展，请安装 SDK 中位数示例")
            require(len(matches)==1,"存在多个中位数扩展，请指定要使用的版本")
            chosen=matches[0]
        require(chosen in matches,"指定扩展不能计算中位数")
    if not weights:
        require(not cfg["lean"] and request.get("mode")!="deepseek","列统计不调用证明或外部模型，请取消相冲突的选项")
    return dict(method="preference" if weights else "scores",plugin=chosen,
                discovery=discovery if chosen else [],selection="explicit" if request.get("plugin") else
                "median" if median else "preference",fields=fields if weights else selected,
                metric_fields=selected if chosen else [])


def metric_input(intent,rows):
    fields=intent["metric_fields"]
    columns=[[row[f] for row in rows if not absent(row[f])] for f in fields]
    require(fields and all(columns),"缺少可计算的目标列，请核对所选字段及缺失值")
    counts=list(map(len,columns))
    return columns,dict(plugin=intent["plugin"],fields=fields,scope=_ROW,missing=_MISSING,
                        rows=len(rows),counts=counts,omitted=[len(rows)-n for n in counts],
                        input=digest(columns))


def verify_metrics(scope,result,manifest):
    values=result.get("values")
    require(all(result.get(k)==value for k,value in scope.items()) and result.get("manifest")==manifest
            and type(values) is list and len(values)==len(scope["fields"])
            and result.get("receipt")==dict(input=scope["input"],counts=scope["counts"],output=digest(values)),
            "列统计回执与冻结插件、输入或结果不一致，停止归档")


def bind_input(intent,spec,source):
    data=spec["data"]
    b=spec["binding"]
    info=dict(project=source and source["id"],snapshot=b["snapshot"],rows=len(data["rows"]),
              dictionary=b["dictionary"],title=spec["config"]["title"])
    if intent["plugin"]:
        _,info["metrics"]=metric_input(intent,data["rows"])
    if intent["method"]=="scores":
        # Keep the V1 authorization/binding checks, never hand the identification spec to this branch.
        spec["items"]=[]
        spec["limits"]=dict(items=1,max_seconds=spec["config"]["seconds"])
        spec["data"]={"rows":[{k:r[k] for k in intent["metric_fields"]} for r in data["rows"]]}
        for k in ("analysis","theorems","registry","proof","tests","exposure"):
            spec.pop(k,None)
    else:
        fit_rows=len({i for c in data["constraints"] for i in c["rows"]})
        comparisons=len(data["constraints"])
        info["preference"]=dict(fields=intent["fields"],rows=len(data["rows"]),fit_rows=fit_rows,
            comparisons=comparisons,scope=f"有效拟合 {fit_rows} 行、{comparisons} 项比较；反事实与留出仅用于预测")
    info["digest"]=digest(spec["data"])
    return info
