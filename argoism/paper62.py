"""Stateless offline renderer. Only the authorized evidence adapter supplies data."""
import csv, hashlib, io, json, re, sys, zipfile
from html import escape
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parent))
from r61_render import plot,doc_border
from docx import Document
from docx.shared import Inches,Pt
from docx.oxml import OxmlElement as X
from docx.oxml.ns import qn


def render(d):
    f={}
    def serialize(x):
        return json.dumps(x,ensure_ascii=False,sort_keys=True,allow_nan=False).encode()
    o=d["options"]
    n=o["digits"]
    doc=Document()
    normal=doc.styles["Normal"]
    normal.font.name="Times New Roman"
    normal.font.size=Pt(10.5)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"),"宋体")
    mark=d["mark"]+" · R"+str(d["revision"])+" / 稿 "+str(d["edition"])
    html=['<!doctype html><meta charset=utf-8><style>body{margin:3em auto;max-width:920px;font:16px/1.65 serif}table{border-collapse:collapse;border-block:2px solid}td,th{padding:.25em .6em;text-align:right}th{border-bottom:1px solid}img{width:100%}</style>']
    def para(s,h=False):
        doc.add_heading(s,1) if h else doc.add_paragraph(s)
        tag="h2" if h else "p"
        html.append(f"<{tag}>{escape(s)}</{tag}>")
    def fmt(x,p=False):
        if isinstance(x,str):return x
        if p and 0<=x<10**-n:return "<"+format(10**-n,f".{n}f")
        return format(x,f".{n}f")
    def csv_safe(v):
        if isinstance(v,str) and v.lstrip().startswith(("=","-","+","@")):return "'"+v
        return v
    def table(name,title,heads,rows):
        para(title,True)
        buf=io.StringIO(newline="")
        w=csv.writer(buf)
        tab=doc.add_table(rows=0,cols=len(heads))
        html.append("<table>")
        for j,r in enumerate([heads]+rows):
            w.writerow([csv_safe(mark)]+[csv_safe(x) for x in r])
            tr=tab.add_row()
            if not j:tr._tr.get_or_add_trPr().append(X("w:tblHeader"))
            tag="td" if j else "th"
            html.append("<tr>")
            for k,(cell,v) in enumerate(zip(tr.cells,r)):
                s=fmt(v,heads[k]=="p" or (j and r[1]=="p" and k>=2))
                cell.text=s
                cell.paragraphs[0].alignment=2 if k else 0
                if j in (0,len(rows)):
                    borders=doc_border()
                    if not j:
                        top=X("w:top")
                        top.set(qn("w:val"),"single")
                        top.set(qn("w:sz"),"10")
                        borders.append(top)
                    cell._tc.get_or_add_tcPr().append(borders)
                html.append(f"<{tag}>{escape(s)}</{tag}>")
            html.append("</tr>")
        html.append("</table>")
        f[name+".csv"]=buf.getvalue().encode("utf-8-sig")
    para(mark+" · "+o["title"],True)
    para(d["method"])
    if d.get("snapshot"):
        para("SPEC-01/TFP_LP-PILOT · 研究 "+d["id"]+" · 快照 "+d["snapshot"]+" · 计划 "+d["plan"])
    para(d["sample"])
    if d.get("flow"):
        flow=" → ".join(d["flow"])
        para(flow)
        f["sample.svg"]=('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1150 80"><text x="20" y="24">'+escape(mark)+'</text><text x="20" y="60">'+escape(flow)+'</text></svg>').encode()
        html.append('<img src="sample.svg">')
    for i,t in enumerate(d["tables"],1):
        label=o["caption"] or t["title"]
        def fig():
            para(f"图 {i}　{label}（{t['unit']}）")
            svg,png=plot(dict(t,unit=mark+" · "+t["unit"]))
            name=f"plot-{i}.svg"
            f[name]=svg.encode()
            f[f"plot-{i}.json"]=serialize(dict(mark=mark,unit=t["unit"],points=t["points"]))
            doc.add_picture(png,width=Inches(6))
            html.append('<img src="'+name+'">')
        if o["figureFirst"]:fig()
        table(f"table-{i}",f"表 {i}　{label}",t["heads"],t["rows"])
        para(t["note"]+"　单位为"+t["unit"]+"。"+o["note"])
        if not o["figureFirst"]:fig()
    if d.get("matrix"):
        doc.add_page_break()
        para("S 为主 Stata，P 为 Python，R 为独立 Stata。各对按 |差值| ≤ 10⁻⁸ + 10⁻⁶ × 两值绝对值最大者逐项判断。")
        table("comparison","附表　三路一致性核验",["变量","指标","S","P","R","判断"],
              [[m["variable"],m["metric"],*[str(m[k]) for k in ("stata","python","reference")],
                "一致" if m["matched"] else "不符"] for m in d["matrix"]])
        table("tolerances","逐对绝对差与上限（科学计数显示，按原精度核验）",
              ["变量","指标","SP 差","上限","SR 差","上限","PR 差","上限"],
              [[m["variable"],m["metric"],*[format(m[a+k],".3e") for k in ("sp","sr","pr")
                for a in ("diff_","limit_")]] for m in d["matrix"]])
    para("来源为本机冻结回执 "+d["evidence"]+"。仅供复核，未据此认定因果关系。")
    buf=io.BytesIO()
    doc.save(buf)
    f.update({"report.docx":buf.getvalue(),"preview.html":"".join(html).encode(),"evidence.json":serialize(d),
              "README.txt":(mark+"　中文经济学论文·通用草稿。核对原始精度请查 evidence.json 和 CSV。外部编辑不回写，摘要不证明使用权或因果识别。").encode()})
    sha=lambda b:hashlib.sha256(b).hexdigest()
    f["manifest.json"]=serialize(dict(mark=mark,study=d["id"],evidence=d["evidence"],files={k:sha(v) for k,v in f.items()}))
    f["SHA256SUMS.txt"]="".join(sha(v)+"  "+k+"\n" for k,v in f.items()).encode()
    out=io.BytesIO()
    with zipfile.ZipFile(out,"w",zipfile.ZIP_DEFLATED) as z:
        for k,v in f.items():z.writestr(k,v)
    return out.getvalue()


if __name__=="__main__":
    raw=sys.stdin.buffer.read().decode()
    if re.search(r'(?i)[a-z]:/|[a-z]:\\\\|/users/|/home/|/private/|bearer [\w.-]+|sk-[a-z0-9]{16,}',raw):
        raise ValueError("private path or credential")
    sys.stdout.buffer.write(render(json.loads(raw)))
