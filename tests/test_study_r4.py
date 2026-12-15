"""Independent review cases, reconstructed from the four 4502e48 CSVs."""
import csv
import io
import pytest

from argoism.study_input import sample,parse,csv_text
from argoism.study_policy import exposure


def examples():
    rows=list(csv.reader(io.StringIO(sample()["csv"])))[:5]
    duplicate=[["T1b",*r[1:]] for r in rows[1:3]]
    for r in duplicate:
        r[9],r[15]="未知","留出"
    extra=rows[2].copy()
    extra[7:9]=["杉","技术杉"]
    extra[10]="否"
    extra[20]="方案 杉"
    return rows,duplicate,extra


def data(rows):
    return parse(dict(sample(),csv=csv_text(rows),seen=False))


class History:
    def __init__(self,prior,attempts=()):
        self.prior=prior
        self.attempts=attempts

    def history(self,kind):
        if kind=="v1_project":
            return [dict(id="old",body=dict(spec=dict(data=self.prior,config=dict(seen=False))))]
        if kind=="v1_attempt":
            return self.attempts
        return []


@pytest.mark.parametrize("flag",["无杉","不可行","未知","缺来源","缺链接","目标缺失"])
def test_review(flag):
    rows,hold,extra=examples()
    if flag!="无杉":
        if flag!="不可行":
            extra[10]="是"
            extra[{"未知":10,"缺来源":16,"缺链接":21,"目标缺失":23}[flag]]="未知"
        rows.append(extra)
    fit=data(rows)
    later=data(rows[:1]+rows[3:5]+hold)
    assert len(fit["constraints"])==2
    assert exposure(History(fit),later)["known"]
    with pytest.raises(ValueError,match="T1b.*T1.*重叠"):
        data(rows+hold)
    if flag!="无杉":
        assert fit["excluded"][0]["row"]==6 and fit["rows"][4]["方案"]=="杉"
        with pytest.raises(ValueError,match="重叠"):
            data(rows[:1]+hold+rows[1:])


def test_independent_menus():
    rows,hold,extra=examples()
    # Same day, document and one option. Different complete menus.
    hold[1][7:9]=["柏","技术柏"]
    hold[1][20]="方案 柏"
    assert "T1b" in data(rows+[extra]+hold)["menus"]
    assert not exposure(History(data(rows+[extra])),data(rows[:1]+hold))["known"]
    rows,hold,extra=examples()
    for r in hold:
        r[4]="2024-06-18"
        r[20]+=" 第二轮"
    assert "T1b" in data(rows+[extra]+hold)["menus"]
    # Same document and exact locators identify a recycled menu despite an altered day.
    for r in hold:
        r[20]=r[20].split(" 第二轮")[0]
    with pytest.raises(ValueError,match="重叠"):
        data(rows+[extra]+hold)


def test_multi_alternative():
    rows,hold,extra=examples()
    extra[10]="是"
    fit=data(rows+[extra])
    assert len(fit["constraints"])==3
    later=data(rows[:1]+hold)
    assert not exposure(History(fit),later)["known"]
    # Only a whole observed scenario menu can match, not a single pair of a three-option menu.
    pairs=fit["constraints"][:1]
    attempt=dict(body=dict(revision="old",started="then",log=[dict(item="scenario:0",state="succeeded",
                      trace=dict(pairs=pairs))],results={}))
    seen=exposure(History(fit,[attempt]),later)
    assert seen["known"] and seen["blocked"]
