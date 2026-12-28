"""Fast contract regressions. No engines, real data, accounts or authorization material."""
import pytest
from argoism.core import Problem
from argoism import research_runtime as rt, research_panel as panel, research_flow as flow
from sdk.research import package, ResearchClient


@pytest.mark.parametrize("change",[dict(api=2),dict(capabilities=["execute"]),dict(permissions=["owner"]),
                                  dict(dependencies=["pip"]),dict(adapter=""),dict(engine="R")])
def test_plugin_contract(change):
    manifest=package("external","1.0","print(PROGRAM)")
    rt.validate(manifest)
    with pytest.raises(Problem):
        rt.validate(dict(manifest,**change))


def test_arbitrary_source_is_data():
    payload="print('x')\nexit(1)"
    text=rt.prepare(package("local","1.0","print(PROGRAM)"),payload)
    assert repr(payload) in text and payload not in text
    with pytest.raises(ValueError):
        ResearchClient("http://example.invalid/api/v1","", "")


def test_projection_and_mapping():
    data=panel.synthetic()
    with pytest.raises(ValueError):
        panel.validate(data.replace(panel.X,"soe"))
    with pytest.raises(ValueError):
        panel.validate(data.replace("1,2013,","1,2013,nan,"))
    assert panel.keys([(2,1),(1,2)])==panel.keys([(1,2),(2,1)])


def test_declared_exploration_is_not_proof():
    result=flow.conclusion({"pilot":False},{"anything":{"verified":True}})
    assert "未核验" in result["contract"] and not result["accepted"]
