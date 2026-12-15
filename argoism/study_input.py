"""A0 decision templates. One option per row; no implied Cartesian product."""
from collections import defaultdict
import csv
from fractions import Fraction as Q
from io import StringIO
import re

from argoism.core import digest
from argoism.study_policy import absent, norm, traceable, members, check_partition, RULES, calendar_day

FIELDS = "事件 主体 层级 阶段 日期 组 规则 方案 成员 选择 可行 约束 严格依据 信息日 性质 用途 来源 标题 机构 发布日 位置 链接 复用".split()
HOLD = "留出"


def csv_text(rows):
    out = StringIO()
    csv.writer(out, lineterminator="\n").writerows(rows)
    return out.getvalue()


def sample(kind="demo"):
    if kind == "theory":
        return dict(sample(),title="有限选择理论",csv="",theory_only=True,lean=True,certificate=False)
    gov = kind != "firm"
    names = ["环境质量","就业"] if gov else ["服务质量","交付速度"]
    rows = [FIELDS+names]
    def pair(e, a, b, hold=False):
        for i,values in enumerate([a,b]):
            name = ("松","海")[(i+(e in ("T2","H1"))%2)%2]
            rows.append([e, "甲市" if gov else "甲厂", "市级" if gov else "企业", "自主比选",
                         "2024-0"+str((len(rows)+1)//2)+"-18","一期","R1",name,
                         "技术"+name if gov else "工序"+name,
                         "未知" if hold else ("是" if not i else "否"),
                         "未知" if kind=="unknown" and e=="T2" and i else "是",
                         "通过预算审查", "", "2023-12-20","预期",HOLD if hold else "拟合",
                         "S"+e,"虚构比选表 "+e,"示例机构","2023-12-01","方案 "+name,
                         "fixture:"+e,"虚构演示",*values])
        if hold:
            rows[-2:]=sorted(rows[-2:],key=lambda row:digest([e,row[7]]))
    pair("T1",[2,0],[0,1])
    pair("T2",[0,1],[1,0])
    pair("H1",[3,0],[0,1],True)
    pair("H2",[3,0],[0,2],True)
    if kind=="ols":
        pair("T3",[4,3],[2,2])
        pair("T4",[3,4],[1,1])
        pair("T5",[6,5],[1,3])
        pair("T6",[5,2],[2,1])
    if kind=="conflict":
        pair("X",[1,0],[0,2])
    if kind=="archive":
        rows=[rows[0],["XT12","国家能源局","国家","专家评审","2012-04-15","首批","评审报道",
             "规划评审稿","地热能与太阳能","未知","未知","","","","未知","登记","XT2180","湘潭新能源规划国家级评审","湘潭市人民政府",
             "2012-04-19","正文第一段","https://www.xiangtan.gov.cn/109/198/200/content_2180.html","仅事实与链接","",""],
             ["XT13","湘潭市","市级","实施","2013-09-24","首批","实施方案公开日，决定日待核",
             "实施方案","地热能与太阳能","未知","未知","多渠道投资，非市级预算","","","未知","登记","XT9088","湘潭市创建国家新能源示范城市实施方案","湘潭市人民政府",
             "2013-09-24","资金保障机制","https://www.xiangtan.gov.cn/109/198/199/content_9088.html","仅事实与链接","",""]]
    if kind=="public":
        rows = [rows[0],["XT14","国家能源局","国家","获批","2014-01-08","首批","国能新能〔2014〕14号",
            "湘潭","地热能与太阳能","是","未知","","","","未知","登记","N14","第一批创建名单","国家能源局",
            "","附件一 湖南省 湘潭行","https://zfxxgk.nea.gov.cn/auto87/201402/t20140212_1762.htm",
            "公开事实，原件许可待核","",""]]
    return dict(title={"archive":"湘潭规划沿革","ols":"六事件计量练习","firm":"工序选择","public":"湘潭制度记录","conflict":"冲突定位","unknown":"不完整菜单"}.get(kind,"目标权衡练习"),
                csv=csv_text(rows), synthetic=kind not in ("public","archive"),
                goals=[dict(field=k,unit="分",sign=1,scale="1") for k in names],
                theory=dict(definition="显式可行菜单上的线性效用，权重非负且和为一",assumption="同组偏好稳定，选择可并列最优",
                            proposition="存在满足组内全部比较的同一权重向量",alternative="时变偏好或遗漏约束",
                            reject="相容集为空",boundary="条件性目标权衡，不推断因果或福利",pool=""),
                budget=6, seconds=30, errors=["0","1/10"], lean=False, stata=kind=="ols", group="一期" if kind not in ("public","archive") else "首批",
                mode="探索", **RULES, blind="", seen=True,notes="",scenarios=[],analysis={},
                scope=["AF01","AF02","AF03","AF04","AF05"], certificate=kind!="theory",
                hypothesis=dict(question="哪些共同权重能解释观察到的选择？",mechanism="给定可行集，按加权效用最大化",
                    prediction="新选择落在相容最优集合内",target="同组共同权重的相容集合",population="所选组的决策人",
                    sample="当前分区的有效比较",restriction="目标可加，尺度与偏好稳定"),
                definitions=dict(domain="明确可行的完整方案",variables="方向调整后的事前指标",parameter="非负且和为一的权重",function="目标向量与权重内积"))


def number(v):
    s = str(v).strip()
    if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:/\d+)?",s) or len(s)>70:
        raise ValueError("请使用有限整数、小数或分数")
    try:
        return Q(s)
    except (ValueError,ZeroDivisionError):
        raise ValueError("无效数值或零分母") from None


def parse(cfg):
    goals = cfg["goals"]
    if not 2<=len(goals)<=5 or len({g["field"] for g in goals})!=len(goals):
        raise ValueError("需要 2–5 个不同的最终目标")
    for g in goals:
        if not g["field"].strip() or absent(g["unit"]) or type(g["sign"]) is not int or g["sign"] not in [-1,1] or number(g["scale"])<=0 or g["field"] in FIELDS:
            raise ValueError("核对目标单位、方向、正尺度和字段")
    if not all(cfg["theory"].get(k,"").strip() for k in ("definition","assumption","proposition","alternative","reject","boundary")):
        raise ValueError("请补齐假设、定义、命题、备择解释、拒绝条件和边界")
    if cfg.get("theory_only"):
        if cfg["csv"] or cfg.get("snapshot") or not cfg["lean"] or cfg["stata"]:
            raise ValueError("纯理论需启用 Lean，清空数据并关闭 Stata")
        return dict(rows=[],excluded=[],edges=[],constraints=[],menus={},incomplete=[],allocation={},warnings=[],counter={},contacts={})
    reader = csv.DictReader(StringIO(cfg["csv"].lstrip("\ufeff")),strict=True)
    headers = reader.fieldnames or []
    missing = (set(FIELDS)|{g["field"] for g in goals})-set(headers)
    if missing or len(headers)!=len(set(headers)):
        raise ValueError("列名缺失或重复 "+"、".join(sorted(missing)))
    events, rejected, rows, edges, constraints, menus = defaultdict(list), [], [], [], [], {}
    actors, keys, sample, incomplete = set(), set(), {}, set()
    warnings, counter = [], {}
    for i,raw in enumerate(reader,2):
        if i>2001 or None in raw or None in raw.values():
            raise ValueError(f"第 {i} 行列数不符或超过 2000 行")
        r = {k:v.strip() for k,v in raw.items()}
        e,o = r["事件"],r["方案"]
        if any(absent(r[k]) for k in ("事件","方案","主体","层级","日期","组","阶段","规则")) or (e,o) in keys:
            raise ValueError(f"第 {i} 行事件与方案键重复或必要字段空白")
        keys.add((e,o))
        for f in ["选择","可行"]:
            r[f] = "未知" if absent(r[f]) else r[f]
            if r[f] not in ["是","否","未知"]:
                raise ValueError(f"第 {i} 行 {f} 只能为是、否、未知")
        if r["用途"] not in ["登记","拟合",HOLD,"反事实"] or (r["用途"] in (HOLD,"反事实") and r["选择"]!="未知"):
            raise ValueError(f"第 {i} 行用途无效，留出不得带选择标签")
        if r["严格依据"] and absent(r["严格依据"]):
            warnings.append(dict(row=i,event=e,reason="严格依据缺失，仅保留弱比较"))
        if r["用途"] in (HOLD,"反事实") and not absent(r["严格依据"]):
            raise ValueError(f"第 {i} 行留出不得带排序依据")
        if r["选择"]=="是" and r["可行"]=="否":
            raise ValueError(f"第 {i} 行选中不可行方案")
        why = []
        if r["组"]!=cfg["group"]:
            why.append("非所选稳定组")
        if r["阶段"] not in ("申报","自主比选","预算决策") or r["用途"]=="登记":
            why.append("仅登记，推荐、获批、实施或强制任务不能推断自主选择")
        if r["可行"]!="是":
            why.append("已知不可行" if r["可行"]=="否" else "可行性未知")
        for k in ("约束","来源","标题","机构","位置","复用","成员"):
            if absent(r[k]) or (k=="成员" and not members(r,i)):
                why.append(k+"缺失")
        if not traceable(r["链接"],cfg["synthetic"]):
            why.append("链接缺失或无法定位，请填完整 HTTP(S) 地址")
        try:
            day=calendar_day(r["日期"])
            if absent(r["发布日"]) or absent(r["信息日"]) or not calendar_day(r["发布日"])<=calendar_day(r["信息日"])<=day:
                why.append("信息时点未知或晚于决策")
        except ValueError:
            raise ValueError(f"第 {i} 行日期请用 YYYY-MM-DD") from None
        if r["性质"]!="预期":
            why.append("非事前预期")
        vector=[]
        for g in goals:
            x = r[g["field"]]
            if absent(x):
                why.append("缺目标 "+g["field"])
            else:
                try:
                    vector.append(str(number(x)*g["sign"]/number(g["scale"])))
                except ValueError as err:
                    raise ValueError(f"第 {i} 行 {g['field']} {err}") from None
        rows.append(r)
        events[e].append((r,vector,why,i))
    if not rows:
        raise ValueError("无事件")
    identities=[]
    for e,options in events.items():
        first=options[0][0]
        if any(any(r[k]!=first[k] for k in ("主体","层级","组","阶段","日期","用途","规则")) for r,*_ in options):
            raise ValueError(e+" 同一事件的主体、阶段、日期或样本分区不一致")
        purpose=first["用途"]
        chosen = [o for o in options if o[0]["选择"]=="是"]
        if first["用途"]=="拟合" and len(chosen)!=1:
            raise ValueError(e+" 需要且只接受一个实选方案")
        for r,x,why,i in options:
            if why:
                rejected.append(dict(event=e,option=r["方案"],row=i,reason="；".join(why)))
                incomplete.add(e)
        valid = [(r,x,i) for r,x,why,i in options if not why]
        if len(valid)<2 or (chosen and chosen[0][2]):
            rejected.append(dict(event=e,option="*",row=options[0][3],reason="没有可核实的成对可行比较"))
            continue
        if purpose in (HOLD,"反事实") and len(valid)!=len(options):
            rejected.append(dict(event=e,option="*",row=options[0][3],reason="留出菜单不完整"))
            continue
        actors.add((first["主体"],first["层级"]))
        if len({members(r) for r,_,_ in valid})!=len(valid):
            raise ValueError(e+" 同一事件存在重复组合")
        identities.extend(valid)
        if purpose in (HOLD,"反事实"):
            target=menus if purpose==HOLD else counter
            target[e]={r["方案"]:x for r,x,_ in sorted(valid,key=lambda a:digest([e,a[0]["方案"]]))}
            continue
        a,v,_,line=chosen[0]
        for b,w,i in valid:
            if b==a:
                continue
            edge=dict(event=e,chosen=a["方案"],other=b["方案"],rows=[line,i],sources=[a["来源"],b["来源"]])
            basis=b["严格依据"]
            strict=not absent(basis) and (traceable(basis,cfg["synthetic"]) or
                (cfg["synthetic"] and basis.startswith("合成严格比较") and len(basis)>6))
            if not absent(basis) and not strict:
                warnings.append(dict(row=i,event=e,reason="严格依据须另附证据 URL，目前按弱边处理"))
            edges.append(dict(edge,strict=strict,basis=basis))
            constraints.append(dict(edge,delta=[str(Q(l)-Q(r)) for l,r in zip(v,w)]))
    if len(actors)>1 and absent(cfg["theory"]["pool"]):
        raise ValueError("跨主体或跨层级需要事前可比性说明")
    contact=check_partition(dict(rows=rows,constraints=constraints),cfg.get("scenarios",[]))
    aliases,objects={},{}
    for r,_,i in identities:
        obj=members(r)
        name=r["方案"]
        if aliases.setdefault(name,obj)!=obj or objects.setdefault(obj,name)!=name:
            raise ValueError(f"第 {i} 行方案身份重叠，名称与组合成员须一一对应，请区分或统一名称")
    for e,x in contact.items():
        if "effective" in x or e in menus:
            sample.update(dict.fromkeys(x["keys"],x["purpose"]))
    return dict(rows=rows, excluded=rejected, edges=edges, constraints=constraints, menus=menus,
                incomplete=sorted(incomplete), allocation=sample,contacts=contact,counter=counter,warnings=warnings)
