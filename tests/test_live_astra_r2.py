from tests import test_live_r1_gates as T
from argoism import live_collab as L
import tempfile,pytest,uuid,json
from pathlib import Path
@pytest.mark.parametrize("mode",["revoked","expired","late"])
def test_boundary(mode):
 with tempfile.TemporaryDirectory() as td,pytest.MonkeyPatch.context() as mp,T._prepared(mp,Path(td)) as (ledger,b,c,ot,oid,pid,key,rid):
    def owner(intent,**kw):return T._owner_cmd(c,ot,rid,dict(intent=intent,**kw))
    def cli(url,**kw):return T._client_post(c,key,url,dict(pilot_run_id=rid,client_id='astra',**kw))
    def view():return T._run_view(c,ot,rid)
    data={}
    def capture(name,r):
        j=r.json()
        data[name]=dict(http=r.status_code,code=j.get('error_code'),state=(j.get('msg') or {}).get('state'),ok=j.get('ok'))
    ref,gid,m=T._attach_real_csv_plan(ledger,c,oid,ot,rid)
    c,_,detail,_=T._triggered_request(c,key,ot,rid,'astra-'+uuid.uuid4().hex)
    if mode!='late':
        capture('queue',owner('verify_sample_keys'))
        msg=cli('claim').json()['msg']
        pf=cli('preflight-check')
        capture('verified',pf)
        capture('complete',cli(msg['id']+'/report',lease_epoch=msg['lease_epoch'],status='completed',summary='verified',evidence_digest=pf.json()['evidence_digest']))
        capture('takeover',owner('pause_and_handoff'))
        if mode=='expired':
            with ledger.connection(write=True) as sql:
                # Move the whole validity window into the past so the schema's
                # valid_from < expires_at check stays meaningful.
                sql.execute('UPDATE data_grants SET valid_from=?, expires_at=? WHERE id=?',(T.now(-3600),T.now(-1),gid))
        else: capture('revoke',c.post('/api/v1/grants/'+gid+'/revoke',headers=T._headers(ot)))
        data['before_return']=view()
        capture('return',owner('return_to_agent'))
        data['after_return']=view()
        capture('resume',c.post(f'/api/v1/r5/pilots/{rid}/control',headers=T._headers(ot),json={'action':'resume'}))
        assert data['resume']['http'] in (403,409) and view()['paused']
        capture('check_now',cli('preflight-check'))
        capture('trigger',c.post('/api/v1/r5/delegate/pilots/'+rid+'/execute',headers=T._hdr(b.get_token(detail['pairing_id']),'direct-'+rid),json={}))
        data['after_trigger']=view()
    if mode=='late':
        with ledger.connection(write=True) as sql:
            s=T.Records(sql,T.actor_for(sql,oid))
            rec=s.latest(T.r5c.PILOT_RUN_KIND,rid)
            rb=dict(rec['body'],phase='active',paused=False)
            for n in ['preflight_recheck','r3_execute','independent_ref']:rb['nodes'][n].update(state='done')
            s.append(T.r5c.PILOT_RUN_KIND,rb,stream=rid,previous=rec['id'])
        def blocker():
            with ledger.connection() as sql:
                s=T.Records(sql,T.actor_for(sql,oid))
                return (L.evaluate_execution_gate(s,s.latest(T.r5c.PILOT_RUN_KIND,rid)['body'],s.latest(T.r5c.PILOT_PLAN_KIND,rb['plan_id'])['body'],context='step') or {}).get('code')
        data['gate_before']=blocker()
        capture('insert',owner('verify_sample_keys',node_key='argoism_scheduler'))
        data['gate_after']=blocker()
        capture('retry',owner('verify_sample_keys',node_key='argoism_scheduler'))
        data['gate_retry']=blocker()
    if mode=='late':
        assert data['insert']['state']==data['retry']['state']=='rejected'
        assert data['gate_before']==data['gate_after']==data['gate_retry']==None
    else:
        assert data['verified']['http']==200 and data['before_return']['precheck']=='passed'
        assert data['return']['http'] in (403,409) and data['trigger']['http'] in (403,409)
        assert data['after_trigger']['paused'] and not data['after_trigger']['receipt']
        assert data['after_return']['handoff']=='handed_off'
        with ledger.connection() as sql:
            rb=T.Records(sql,T.actor_for(sql,oid)).latest(T.r5c.PILOT_RUN_KIND,rid)['body']
            assert not any(rb['budget_used'].values())
            data['budget']=rb['budget_used']
    print(mode,json.dumps(data))

from tests import test_live_r1_gates as T
from argoism import r3_contracts as R
from pathlib import Path
import tempfile,pytest,uuid,json,threading
@pytest.mark.parametrize('busy',[False,True])
def test_child(busy):
 with tempfile.TemporaryDirectory() as td,pytest.MonkeyPatch.context() as mp,T._prepared(mp,Path(td)) as (ledger,b,c,ot,oid,pid,key,rid):
    T._attach_real_csv_plan(ledger,c,oid,ot,rid)
    c,_,detail,_=T._triggered_request(c,key,ot,rid,'astra-'+uuid.uuid4().hex)
    tid,p3=str(uuid.uuid4()),str(uuid.uuid4())
    with ledger.connection(write=True) as sql:
        s=T.Records(sql,T.actor_for(sql,oid))
        rec=s.latest(T.r5c.PILOT_RUN_KIND,rid)
        s.append(R.PLAN_KIND,dict(id=p3),stream=p3)
        s.append(R.TASK_KIND,dict(id=tid,phase='active',plan_id=p3,budget=dict(expires_at=rec['body']['expires_at']),paused=True,pause_requested=False,nodes={'estimate_python':{'state':'running' if busy else 'waiting'}},expires_at=rec['body']['expires_at']),stream=tid)
        s.append(T.r5c.PILOT_RUN_KIND,dict(rec['body'],r3_task_id=tid),stream=rid,previous=rec['id'])
    def read():
        v=T._run_view(c,ot,rid)
        with ledger.connection() as sql:
            s=T.Records(sql,T.actor_for(sql,oid))
            rb=s.latest(T.r5c.PILOT_RUN_KIND,rid)['body']
            tb=s.latest(R.TASK_KIND,tid)['body']
            v.update(parent_r3=rb['nodes']['r3_execute']['state'],child_paused=tb['paused'],child_pause_requested=tb['pause_requested'],child_running=[k for k,n in tb['nodes'].items() if n['state']=='running'])
        return v
    def step():T.r5_pilot.step_pilot(ledger,oid,rid,threading.Event())
    data={}
    r=c.post('/api/v1/r5/delegate/pilots/'+rid+'/execute',headers=T._hdr(b.get_token(detail['pairing_id']),'direct-'+rid),json={})
    data['trigger']=r.status_code
    step()
    data['released']=read()
    data['pause']=T._owner_cmd(c,ot,rid,dict(intent='pause_and_handoff')).status_code
    data['requested']=read()
    step()
    if busy:
        assert read()['handoff']=='pause_requested'
        assert T._owner_cmd(c,ot,rid,dict(intent='return_to_agent')).status_code==409
        with ledger.connection(write=True) as sql:
            s=T.Records(sql,T.actor_for(sql,oid))
            task=s.latest(R.TASK_KIND,tid)
            body=task['body']
            body['nodes']['estimate_python']['state']='waiting'
            s.append(R.TASK_KIND,body,stream=tid,previous=task['id'])
    for i in range(5):step()
    data['after_5_steps']=read()
    assert read()['handoff']=='handed_off' and read()['child_paused']
    assert T._owner_cmd(c,ot,rid,dict(intent='return_to_agent')).status_code==200
    step()
    data['returned']=read()
    assert not read()['child_paused'] and not read()['paused']
    with ledger.connection() as sql:
        rb=T.Records(sql,T.actor_for(sql,oid)).latest(T.r5c.PILOT_RUN_KIND,rid)['body']
        assert rb['nodes']['r3_execute']['attempts']==1 and not any(rb['budget_used'].values())
    print('busy',busy,json.dumps(data))
