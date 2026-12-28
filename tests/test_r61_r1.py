"""R6.1-R1. No research instances or simulators needed for these checks."""
import math
import pytest
from argoism import r61_evidence as ev


def table(**changes):
    row = dict(attempted=100,ols_valid=100,ols_rejections=1,ols_rate_pct=1,
               ols_failures=0,ols_mcse_pct=.995,cluster_valid=100,cluster_rejections=4,
               cluster_rate_pct=4,cluster_mcse_pct=1.96,cluster_failures=0)
    row.update(changes)
    return {"核验通过":True,"结果表":[row]}


@pytest.mark.parametrize("changes",[
    dict(ols_valid=0),dict(ols_rate_pct=95),dict(ols_rejections=True),
    dict(ols_rejections=1.0),dict(ols_failures=1),dict(cluster_mcse_pct=.2),
    dict(ols_rejections=101),dict(ols_valid=-1),dict(cluster_rate_pct=float("inf")),
    dict(paired_valid=90,paired_counts=dict(both=1,ols_only=0,cluster_only=3,n00=96)),
])
def test_contradiction(changes):
    payload=table(**changes)
    assert ev.simulation(payload)["errors"][0].startswith("第 1 行")
    assert not ev.publication(payload)


def test_pair_subset():
    x=table(attempted=120,ols_failures=20,cluster_failures=20,
            paired_valid=80,paired_counts=dict(both=0,ols_only=0,cluster_only=2,n00=78),
            paired_diff_pp=-2.5,paired_mcse_pp=round(100*math.sqrt((2-.05)/(80*79)),3))
    assert ev.simulation(x)["status"]=="consistent"
    assert ev.publication(x)["rows"]==x["结果表"]
    for key,bad in [("paired_mcse_pp",10),("paired_diff_pp",4),
                    ("paired_ci95_low_pp",0),("paired_ci95_high_pp",0)]:
        row=dict(x["结果表"][0],**{key:bad})
        assert not ev.publication({"结果表":[row]})
    x["结果表"][0]["paired_counts"].update(ols_only=2,n00=76)
    assert any("ols_rejections" in s for s in ev.simulation(x)["errors"])


def test_missing_and_ordinary():
    x=table()
    assert ev.publication(x)["consistency"]["status"]=="consistent"
    del x["结果表"][0]["ols_rejections"]
    assert ev.publication(x)["consistency"]["status"]=="unverified"
    assert ev.simulation({"结果表":[{"count":5}]}) is None
    assert ev.simulation({"table":table()}) is None


def test_structure_limit_and_unknown():
    raw=dict(exit=0,success=True,payload={"a":"x"*70000},log="private")
    cleaned,facts=ev.process_facts(raw)
    assert facts["process_ok"] and not facts["structure_ok"]
    assert "payload" not in cleaned and "log" not in cleaned
    _,facts=ev.process_facts(dict(success=False))
    assert facts["process_ok"] is None and facts["structure_ok"] is None


def test_export_requires_stable_cut():
    b=dict(phase="active",plan=dict(nodes={"r":{"deps":{}},"s":{"deps":{"r":"table"}},"t":{"deps":{"s":"table"}}}),
           state=dict(r=dict(status="failed"),s=dict(status="planned"),t=dict(status="planned")))
    assert ev.export_mode(b)=="audit"
    for status in ("claimed","running","waiting","planned"):
        b["state"]["r"]["status"]=status
        assert ev.export_mode(b) is None
    b["state"]["r"]["status"]="failed"
    b["pending"]={"plan":{}}
    assert ev.export_mode(b) is None


def test_legacy_exit_unknown():
    a = dict(engine="Python",process_ok=False,result=dict(success=False,diagnosis="空产物或超出限制"))
    assert ev.attempt_record(a)["process_ok"] is None
    assert a["process_ok"] is False
    for rc in (0,1):
        a["result"]["exit"]=rc
        assert ev.observed_process(a)==(rc==0)
        assert ev.process_facts(a["result"])[1]["process_ok"]==(rc==0)
