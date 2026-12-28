from tests import test_live_r1_gates as T
from argoism import research_panel, research_flow as flow,r3_coordinator as r3,r3_contracts as R
import uuid,threading

def test_linked(tmp_path,monkeypatch):
    for mod in [T.r5_pilot,r3,flow]:
        monkeypatch.setattr(mod,"start",lambda ledger:None)
    with T._env(tmp_path) as (ledger,b,c,ot,oid,pid,key):
        ref=T._stage_import_grant(c,oid,ot,research_panel.synthetic().encode())
        req=dict(execution_trigger="delegate_mcp",batch_kind="synthetic_practice",grant_id=ref["grant_id"],allow_owner_display=True)
        with ledger.connection(write=True) as sql:
            s=T.Records(sql,T.actor_for(sql,oid))
            pv=T.r5_pilot.preview_pilot(ledger,s,pid,req)
            assert pv['status']=='preview',str(pv)[:300]
            ids=T.r5_pilot.approve_pilot(ledger,s,pid,dict(request=req,expected=pv["expected"]))
        rid,tid,run=(ids[k] for k in ("pilot_run_id","r3_task_id","r2_run_id"))
        _,_,detail,_=T._triggered_request(c,key,ot,rid,'polish-'+uuid.uuid4().hex)
        trigger=c.post('/api/v1/r5/delegate/pilots/'+rid+'/execute',headers=T._hdr(b.get_token(detail['pairing_id']),'direct-'+rid),json={})
        assert trigger.status_code==200,trigger.text[:200]
        stop=threading.Event()
        def step():T.r5_pilot.step_pilot(ledger,oid,rid,stop)
        def child():r3.step_task(ledger,oid,tid,stop)
        def view():
            with ledger.connection() as sql:
                s=T.Records(sql,T.actor_for(sql,oid))
                a=s.latest(T.r5c.PILOT_RUN_KIND,rid)["body"]
                d=s.latest(R.TASK_KIND,tid)["body"]
                assert a["r3_task_id"]==tid and d["r2_run_id"]==run
                state=flow.load(s,run)[1]
                return a["phase"],d["paused"],state["phase"],{k:n["state"] for k,n in state["nodes"].items()}
        def cmd(intent):return T._owner_cmd(c,ot,rid,dict(intent=intent))
        for _ in range(3):step()
        print('released',view())
        assert cmd("pause_and_handoff").status_code==200
        step();child()
        print("paused",view(),T._run_view(c,ot,rid))
        assert view()[1]
        reply=cmd("return_to_agent");assert reply.status_code==200,reply.text[:200]
        step();child();child()
        print('resumed',view())
        jobs=flow.claim(ledger,oid,run,False)
        assert jobs

        from concurrent.futures import ThreadPoolExecutor
        hold=threading.Event()
        barrier=threading.Barrier(len(jobs)+1,timeout=30)
        original=flow.rt.execute
        def controlled(*args,**kwargs):
            barrier.wait()
            assert hold.wait(35)
            return original(*args,**kwargs)
        monkeypatch.setattr(flow.rt,"execute",controlled)
        with ThreadPoolExecutor(len(jobs)) as pool:
            workers=[pool.submit(flow.work,ledger,stop,*j) for j in jobs]
            try:
                barrier.wait()
                assert cmd("pause_and_handoff").status_code==200
                child();step()
                print("during",view(),T._run_view(c,ot,rid))
                assert T._run_view(c,ot,rid)["handoff"]=="pause_requested"
                assert cmd("return_to_agent").status_code==409
            finally:hold.set()
            for w in workers:w.result(timeout=80)
        child();step()
        print("safe",view(),T._run_view(c,ot,rid))
        assert T._run_view(c,ot,rid)["handoff"]=="handed_off"
        assert view()[2]=="complete"
        fixed=view()
        child();step()
        assert view()==fixed
        reply=cmd("return_to_agent");assert reply.status_code==200,reply.text[:200]
        child();step()
        assert not view()[1] and not flow.claim(ledger,oid,run,False)
        print("returned",view())
        def body():
            with ledger.connection() as sql:return T.Records(sql,T.actor_for(sql,oid)).latest(T.r5c.PILOT_RUN_KIND,rid)["body"]
        for _ in range(7):
            if body()['nodes']['r3_execute']['state']=='done':break
            child();step()
        assert body()['nodes']['r3_execute']['state']=='done',body()['nodes']['r3_execute']
        step()
        assert body()['nodes']['independent_ref']['state']=='done',body()['nodes']['independent_ref']
        late=cmd('verify_sample_keys')
        assert late.status_code==200 and late.json()['msg']['state']=='rejected'
        print("late",late.json()['msg']['summary'])
        before=body()['budget_used']
        step()
        result=body()
        print("after",result['phase'],result['budget_used'])
        assert result['phase'] in ('complete','complete_with_warnings')
        assert result['nodes']['three_way_verify']['attempts']==1
        step()
        assert body()==result and before==result['budget_used'] and all(x==1 for x in before.values())
