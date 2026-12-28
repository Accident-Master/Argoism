"""Offline renderer. Launched in the dedicated, locked render venv with -I."""
import hashlib,html,io,json,os,re,sys,zipfile
from pathlib import Path

import svgwrite
from PIL import Image,ImageDraw,ImageFont
from docx import Document
from docx.shared import Pt, Inches
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

def text(v):
    return json.dumps(v,ensure_ascii=False) if not isinstance(v,str) else v

def plot(t):
    points=t["points"]
    h=100+40*len(points)
    svg=svgwrite.Drawing(size=(1000,h),viewBox=f"0 0 1000 {h}")
    image=Image.new("RGB",(2000,2*h),"white")
    draw=ImageDraw.Draw(image)
    font=ImageFont.truetype(str(Path(os.environ["WINDIR"])/"Fonts/msyh.ttc"),32)
    def label(x,y,value):
        svg.add(svg.text(str(value),insert=(x,y),font_family="Microsoft YaHei, sans-serif",font_size=16))
        draw.text((2*x,2*y),str(value),font=font,fill="black",anchor="ls")
    def line(x,y,z,w):
        svg.add(svg.line((x,y),(z,w),stroke="#253c51",stroke_width="0.75pt"))
        draw.line((x*2,y*2,z*2,w*2),fill="#253c51",width=2)
    lo=min(0,min(p[2] if len(p)==4 else p[1] for p in points))
    hi=max(0,max(p[3] if len(p)==4 else p[1] for p in points))
    if hi==lo:hi+=1
    x=lambda v:260+530*(v-lo)/(hi-lo)
    label(14,24,t["unit"])
    line(260,h-46,790,h-46)
    for i in range(6):
        v=lo+(hi-lo)*i/5
        line(x(v),h-46,x(v),h-41)
        label(x(v)-10,h-18,format(v,".4g"))
    for i,(k,v,*bounds) in enumerate(points):
        y=52+40*i
        label(12,y+6,k if len(k)<=14 else "表中第 "+str(i+1)+" 项")
        if bounds:
            l,u=bounds
            line(x(l),y,x(u),y)
            for e in (l,u):line(x(e),y-6,x(e),y+6)
        svg.add(svg.circle(center=(x(v),y),r=5,fill="#244663"))
        draw.ellipse((2*x(v)-10,2*y-10,2*x(v)+10,2*y+10),fill="#244663")
        label(822,y+6,format(v,".6g"))
    buf=io.BytesIO()
    image.save(buf,format="PNG");buf.seek(0)
    return svg.tostring(),buf


def display_groups(rows):
    # Keep machine precision in table-N.json. Use short, aligned manuscript headings.
    groups=[
        ("对照与样本", "node rho_x rho_u G T N", "组别 解释变量ρ 误差ρ 企业 期数 观测"),
        ("误拒率与模拟误差（%）", "ols_rate_pct ols_mcse_pct cluster_rate_pct cluster_mcse_pct", "OLS MCSE CR1 MCSE"),
        ("配对差（百分点）", "paired_diff_pp paired_mcse_pp paired_ci95_low_pp paired_ci95_high_pp paired_valid", "差值 MCSE 下限 上限 有效配对"),
        ("常规标准误", "attempted ols_valid ols_failures ols_rejections ols_size_label", "尝试 有效 失败 拒绝 误拒判定"),
        ("聚类标准误", "attempted cluster_valid cluster_failures cluster_rejections cluster_size_label", "尝试 有效 失败 拒绝 误拒判定"),
        ("估计量", "mean_beta empirical_sd_beta ols_mean_estimated_se cluster_mean_estimated_se seed", "均值 经验标准差 OLS均值SE CR1均值SE 种子"),
        ("配对计数", "paired_counts paired_direction", "联合与单侧拒绝 配对方向")]
    keys=list(dict.fromkeys(k for row in rows for k in row))
    if not 1<=len(keys)<=60:raise ValueError
    if all(all(k in row for _,cols,_ in groups for k in cols.split()) for row in rows):
        for name,cols,labels in groups:
            yield name,cols.split(),labels.split()
        keys=[k for k in keys if not any(k in cols.split() for _,cols,_ in groups)]
    for start in range(0,len(keys),4):
        yield "",keys[start:start+4],keys[start:start+4]


def value(v):
    return format(v,".7g") if isinstance(v,float) and len(str(v))>11 else text(v)


def render(d):
    doc=Document()
    style=doc.styles["Normal"]
    style.font.name="Times New Roman"
    style._element.rPr.rFonts.set(qn("w:eastAsia"),"宋体")
    journal=d["style"]=="journal"
    style.font.size=Pt(10.5 if journal else 11)
    small=9 if journal else 10
    esc=html.escape
    files={}
    web=['<!doctype html><meta charset=utf-8><title>本机研究复审</title><style>body{font:16px/1.65 "Microsoft YaHei";margin:5% auto;max-width:1000px;color:#202835;overflow-wrap:anywhere}table,svg{width:100%;height:auto}table{border-collapse:collapse;border-block:1pt solid}td,th{padding:6px;text-align:left}th{border-bottom:.75pt solid}</style>']
    def para(value,head=False,caption=False):
        v=text(value)
        tag="h2" if head else "p"
        web.append("<"+tag+">"+esc(v)+"</"+tag+">")
        run=doc.add_paragraph().add_run(v)
        if head:run.bold=True;run.font.size=Pt(14)
        if caption:run.font.size=Pt(small)
    para("本机复审稿 · 虚构 A0 · 未接纳，禁止外发",True)
    para("《工业技术经济》投稿参考排版，非期刊认证" if journal else "学术研究记录")
    notice = "不完整研究 · 仅供审计，禁止用作完整结论" if d["incomplete"] else "本机成果复审 · 未接纳"
    para(notice,True)
    source = f'研究 {d["study"]} · R{d["revision"]} · 快照 {d["snapshot"]}'
    para(source)
    def state_line(k, item):
        return (f'{k} · {item["status"]} · 依赖 {", ".join(item["deps"]) or "无"}'
                f' · 执行 {item["attempt"] or "未执行"} · 回执 {item["receipt"] or "无"}')
    lines = [state_line(k, v) for k, v in d["sources"].items()]
    for issue in d["issues"]:para(issue)
    for line in lines:para(line,caption=True)
    para(d["goal"],True)
    para(d["target"]);para(d["assumptions"])
    para("计算成功仅为执行记录。程序自检不代表独立验证，数学引理不证明现实识别。")
    for k,v in (d.get("protocol") or {}).items():para(k+"　"+text(v))
    for i,t in enumerate(d["tables"],1):
        ref=f'R{t["revision"]} / {t["node"]} / {t["receipt"]}'
        para(f'表 {i}　{t["title"]}（{t["unit"]}）',caption=True)
        rows=t["rows"]
        for name,fields,labels in display_groups(rows):
            if name:para(name,caption=True)
            cols=["序号"]+labels
            table=doc.add_table(rows=len(rows)+1,cols=len(cols))
            borders=OxmlElement("w:tblBorders")
            for side in ("top","bottom","left","right","insideV","insideH"):
                edge=OxmlElement("w:"+side)
                edge.set(qn("w:val"),"single" if side in ("top","bottom") else "nil")
                edge.set(qn("w:sz"),"8");borders.append(edge)
            table._tbl.tblPr.append(borders)
            web.append("<table>")
            for j,line in enumerate([cols]+[[str(n)]+[value(row.get(k,"")) for k in fields] for n,row in enumerate(rows,1)]):
                tag="th" if not j else "td"
                web.append("<tr>"+"".join(f"<{tag}>{esc(c)}</{tag}>" for c in line)+"</tr>")
                tr=table.rows[j]
                if not j:tr._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
                for cell,v in zip(tr.cells,line):
                    if not j:
                        cell._tc.get_or_add_tcPr().append(doc_border())
                    run=cell.paragraphs[0].add_run(v)
                    run.font.size=Pt(small);run.bold=not j
            web.append("</table>")
        para("注　"+t["note"]+"　长小数以七位有效数字展示，精确值见随附 JSON。",caption=True);para("来源　"+ref,caption=True)
        for k,v in t["context"].items():para(k+"　"+text(v))
        svg,png=plot(t)
        files[f"figure-{i}.svg"]=svg.encode()
        web.append(svg)
        doc.add_picture(png,width=Inches(5.7))
        para(f'图 {i}　{t["title"]}（{t["unit"]}）　'+t["note"],caption=True)
        para("来源　"+ref,caption=True)
        files[f"table-{i}.json"]=text(t).encode()
    para("研究记录与限制",True)
    para("最终节点状态　"+text(d["states"]))
    para("负责人操作　"+"、".join(e["action"] for e in d["decisions"]))
    para("AI 用途及版本　"+(d.get("protocol") or {}).get("ai","未知，未声明"))
    para("方法证明　"+d["proof"]["status"]+"。人工复核、外部复现及因果识别均未确认。")
    para("历次计算（含失败）")
    def verdict(v):
        return {True:"成功",False:"失败",None:"未知"}[v]
    for a in d["attempts"]:
        para(f'R{a["revision"]}　{a["node"]}　{a["engine"]}　{a["status"]}　{a.get("diagnostic","")}')
        if a["engine"]!="join":
            para(f'退出码 {a["exit"] if a["exit"] is not None else "未知"} · 进程 {verdict(a.get("process_ok"))}'
                 f' · 结构 {verdict(a.get("structure_ok"))} · 程序自检 {a.get("self_check","unknown")}')
            for warning in (a.get("consistency") or {}).get("warnings",[]):para(warning)
    for plan in d["plans"]:
        for k,n in plan["nodes"].items():
            if n["engine"] in ("Python","Stata"):
                files[f'code/R{plan["version"]}/{k}.'+("py" if n["engine"]=="Python" else "do")]=n["source"].encode()
    files["report.html"]="".join(web).encode()
    word=io.BytesIO();doc.save(word);files["report.docx"]=word.getvalue()
    files["provenance.json"]=text(d).encode()
    summary="\n".join([notice,source,*d["issues"],*lines])+"\n"
    files["README.txt"]=(summary+"""本机 Owner 复审材料，未获公开或共享许可。仅限原虚构 A0 研究。
原始数据与密钥未附。按 provenance.json 的 snapshot 和 selector 申请同一投影，核对 input 摘要。
按 plans 各版本 nodes.deps 拓扑、种子、引擎锁在受限环境复演，输入 ../input.csv 和 ../dependencies.json。
attempts 为实际顺序、失败、依赖及回执。如有合格表，可对照 table-N.json 完整精度值与 figure-N.svg。
未附商业运行软件、字体和原始日志。Word 默认宋体，图形微软雅黑，缺少字体时替换可能影响排版。
用 SHA256SUMS.txt 对照每个文件的 SHA256。未独立复现，不代表预注册或接纳。""").encode()
    files["SHA256SUMS.txt"]="".join(hashlib.sha256(v).hexdigest()+"  "+k+"\n" for k,v in files.items()).encode()
    z=io.BytesIO()
    with zipfile.ZipFile(z,"w",zipfile.ZIP_DEFLATED) as pack:
        for path,data in files.items():pack.writestr(path,data)
    return z.getvalue()


def doc_border():
    borders=OxmlElement("w:tcBorders")
    e=OxmlElement("w:bottom");e.set(qn("w:val"),"single");e.set(qn("w:sz"),"6");borders.append(e)
    return borders


if __name__=="__main__":
    data=sys.stdin.buffer.read().decode()
    if re.search(r'(?i)[a-z]:/|[a-z]:\\\\|/users/|/home/|/private/|bearer [\w.-]+|sk-[a-z0-9]{16,}',data):
        raise ValueError("private path or credential")
    sys.stdout.buffer.write(render(json.loads(data)))
