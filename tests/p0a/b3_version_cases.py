from concurrent.futures import ThreadPoolExecutor
import csv
from pathlib import Path
import stat
import sys

import pyarrow as pa
import pytest
import requests

from a2_cases import freeze, put_script, run_payload
from a2_support import delegation, grant, prepare_body, selector, session
from b3_support import evidence
from argoism.core import Ledger
from argoism.storage import DvcBackend
from conftest import start
from support import call, ok
from test_release import backend, confirm, confirm_payload, draft, preview
from test_stata import confirm_run


def partition_versions(tmp_path, parquet_bytes, import_format, stage_format):
    root = tmp_path / 'partition-instance'
    options = {'key_fields':['city_id','year'], 'partition_by':'year'}
    examples = Path(__file__).resolve().parents[2] / 'examples' / 'cda' / 'authority.csv'
    rows = list(csv.DictReader(examples.read_text(encoding='utf-8').splitlines()))
    original = pa.table({'city_id':[row['city_id'] for row in rows], 'year':[int(row['year']) for row in rows],
                         'gdp':[int(row['gdp']) if row['gdp'] else None for row in rows]})
    assert original.num_rows == 30 and sum(value for value in original['gdp'].to_pylist() if value is not None) == 9530
    values = original['gdp'].to_pylist()
    index = next(i for i,row in enumerate(rows) if row['city_id']=='C02' and row['year']=='2022')
    assert values[index] is None
    values[index]=220
    updated=original.set_column(2,'gdp',pa.array(values))
    assert sum(updated['gdp'].to_pylist()) == 9750

    def propose(service, base):
        upload = stage_format(service,'changed.parquet',parquet_bytes(updated,5), options)
        revision = draft(service,base,'file',patch_or_file_token=upload['file_token'])
        return revision, preview(service,revision)

    def describe(service, snapshot):
        return ok(service.request('GET',f"/snapshots/{snapshot['snapshot_id']}"))

    def parts(snap):
        return {file['partition_value']:file for file in snap['files'] if file['file_role']=='authority'}

    with start(root,tmp_path/'server.log') as service:
        owner = service.init()['owner_id']
        v1, _ = import_format(service,'years.parquet',parquet_bytes(original,5),options)
        old = describe(service,v1)
        assert set(parts(old)) == set(range(2020,2026))
        active = session(service,v1)
        put_script(service,active)
        cp = freeze(service,active)
        scope = selector()
        locked = call(service,'/runs',run_payload(service,active,cp,prepare_body(active,v1,grant(service,active,v1,owner,scope),scope),'formal'))
        first, diff = propose(service,v1)
        rival, rival_diff = propose(service,v1)
        assert diff['diff']['cells'] == [{'key':{'city_id':'C02','year':2022},'column':'gdp','old':None,'new':220}]
        assert sum(item['reused'] for item in diff['diff']['partitions']) == 5
        finals = [(first,confirm_payload(v1,diff)),(rival,confirm_payload(v1,rival_diff))]
        with ThreadPoolExecutor(max_workers=2) as pool:
            answers = list(pool.map(lambda pair: confirm(service,*pair,key=f'cas-{pair[0]}'), finals))
        assert sorted(answer.status_code for answer in answers) == [200,409]
        n = next(i for i,answer in enumerate(answers) if answer.ok)
        successful = answers[n].json()
        conflict = answers[1-n].json()
        assert conflict['error_code'] == 'NEEDS_REBASE'
        selected_id, selected_body = finals[n]
        assert ok(confirm(service,selected_id,selected_body,key=f'cas-{selected_id}')) == successful
        assert confirm_run(service,locked).json()['error_code'] == 'CANONICAL_REQUIRED'
        v2={**successful,'dataset_id':v1['dataset_id']}
        mid=describe(service,v2)
        reused=[year for year,item in parts(mid).items() if parts(old)[year]['object_id']==item['object_id']]
        assert reused == [2020,2021,2023,2024,2025]
        assert all(parts(old)[year]['sha256']==parts(mid)[year]['sha256'] for year in reused)
        assert describe(service,v1)['files'] == old['files']
        active2 = session(service,v2)
        years = {**scope,'key_filters':[{'field':'year','operator':'in','value':[2020,2022,2025]}]}
        key = grant(service,active2,v2,owner,years,'download')
        view = call(service,'/inputs/prepare',prepare_body(active2,v2,key,scope))
        response = service.request('GET',f"/inputs/{view['view_ref']}/download")
        visible = list(csv.DictReader(response.text.splitlines()))
        assert len(visible)==15 and {row['year'] for row in visible}=={'2020','2022','2025'}
        blob = backend(service).remote_blob(parts(mid)[2025]['sha256'])
        data = blob.read_bytes()
        blob.chmod(stat.S_IREAD | stat.S_IWRITE)
        try:
            blob.write_bytes(data+b'\n')
            denied = service.request('GET',f"/inputs/{view['view_ref']}/download")
            assert denied.status_code == 409 and denied.json()['error_code'] == 'STORAGE_INTEGRITY'
        finally:
            blob.write_bytes(data)
            blob.chmod(stat.S_IREAD)
        restore = call(service,f"/datasets/{v1['dataset_id']}/restore-candidate",
                       {'current_base':v2['snapshot_id'],'target_snapshot_id':v1['snapshot_id']})['candidate_id']
        forecast = preview(service,restore)
        v3 = {**ok(confirm(service,restore,confirm_payload(v2,forecast))),'dataset_id':v1['dataset_id']}
        restored = describe(service,v3)
        assert restored['files'] == old['files']
        pending_id, pending_diff = propose(service,v3)
        pending_body = confirm_payload(v3,pending_diff)
        extra_domain = DvcBackend(root/'data','isolated-domain','hold')
        same = parts(old)[2020]
        data = backend(service).remote_blob(same['sha256']).read_bytes()
        differently_scoped=extra_domain.seal(data)
        assert differently_scoped.sha256 == same['sha256']
        assert extra_domain.remote_blob(same['sha256']) != backend(service).remote_blob(same['sha256'])
        member=delegation(service,active2['session_id'])
        assert service.request('POST','/gc',token=member['delegate_token'],json={}).status_code==404

    crash = '''
from pathlib import Path
import os, sys, uvicorn
from argoism.api import create_app
def before(event):
    if 'candidate_id' in event:
        os._exit(83)
uvicorn.run(create_app(Path(sys.argv[1]), before_publish_commit=before), host='127.0.0.1', port=0,
            proxy_headers=False, access_log=False)
'''
    with start(root,tmp_path/'interrupted.log',command=[sys.executable,'-c',crash,str(root)]) as service:
        with pytest.raises(requests.ConnectionError):
            confirm(service,pending_id,pending_body,key='partition-retry')
        assert service.process.wait(timeout=12) == 83
    with start(root,tmp_path/'restarted.log') as service:
        history_url=f"/datasets/{v1['dataset_id']}/versions"
        assert ok(service.request('GET',history_url))['head_snapshot_id'] == v3['snapshot_id']
        with Ledger(root).connection() as sql:
            assert sql.execute('SELECT COUNT(*) FROM dataset_snapshots WHERE dataset_id=?',(v1['dataset_id'],)).fetchone()[0] == 3
        retried=ok(confirm(service,pending_id,pending_body,key='partition-retry'))
        assert retried['version']==4 and ok(confirm(service,pending_id,pending_body,key='partition-retry'))==retried
        assert ok(service.request('GET',history_url))['head_snapshot_id']==retried['snapshot_id']
    evidence(tmp_path,'partitions.json',{'V1':old,'V2':mid,'V3':restored,'diff':diff,'reused_years':reused,
             'C02_2022':{'before':None,'after':220},'cross_partition_rows':len(visible),'conflict':conflict,
             'process_exit':83,'restart_retry':retried})
