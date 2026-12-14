import asyncio
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO, StringIO
import json
import stat
import sys
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from openpyxl import Workbook
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import requests

from a2_cases import completed, freeze, put_script, run_payload, stdio
from a2_support import delegation, grant, prepare_body, selector, session
from b3_support import evidence
from argoism.core import Ledger, digest, now, sha
from conftest import start
from support import call, dataset, fixture, import_request, ok, stage_file
from test_stata import PANEL, PANEL_COLUMNS, PANEL_KEYS, confirm_run, native_reference, panel_request


ROWS = [('C01', 2020, 100), ('C01', 2021, 110), ('C02', 2020, 200), ('C02', 2021, None)]
FIELDS = ['city_id', 'year', 'gdp']
KEYS = FIELDS[:2]


def json_rows(rows=ROWS):
    return b''.join((json.dumps(dict(zip(FIELDS, row, strict=True)))+'\n').encode() for row in rows)


def parquet_bytes(table, groups=2):
    stream = pa.BufferOutputStream()
    pq.write_table(table, stream, row_group_size=groups)
    return stream.getvalue().to_pybytes()


def xlsx_bytes(rows=ROWS, *, fields=FIELDS, second_name='城市数据', epoch1904=False, edits=None, merge='', external=False):
    package = 'http://schemas.openxmlformats.org/package/2006/'
    office = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
    main = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
    kinds = {'workbook': 'sheet.main', 'worksheets/sheet1': 'worksheet', 'worksheets/sheet2': 'worksheet', 'styles': 'styles'}
    content_types = ''.join(f'<Override PartName="/xl/{part}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.{ctype}+xml"/>'
                             for part, ctype in kinds.items())
    parts = {
        '[Content_Types].xml': f'<Types xmlns="{package}content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>{content_types}</Types>',
        '_rels/.rels': f'<Relationships xmlns="{package}relationships"><Relationship Id="w" Type="{office}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        'xl/workbook.xml': f'<workbook xmlns="{main}" xmlns:r="{office}"><workbookPr date1904="{int(epoch1904)}"/>'
                           f'<sheets><sheet name="说明" sheetId="1" r:id="a"/><sheet name="{second_name}" sheetId="2" r:id="b"/></sheets></workbook>',
        'xl/_rels/workbook.xml.rels': f'<Relationships xmlns="{package}relationships">'
                                     f'<Relationship Id="a" Type="{office}/worksheet" Target="worksheets/sheet1.xml"/>'
                                     f'<Relationship Id="b" Type="{office}/worksheet" Target="worksheets/sheet2.xml"/>'
                                     f'<Relationship Id="s" Type="{office}/styles" Target="styles.xml"/>'
                                     + ('<Relationship Id="x" TargetMode="External" Target="https://example.invalid"/>' if external else '') + '</Relationships>',
        'xl/styles.xml': f'<styleSheet xmlns="{main}"><fonts count="1"><font/></fonts><fills count="1"><fill><patternFill/></fill></fills>'
                         '<borders count="1"><border/></borders><cellXfs count="3"><xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="164"/></cellXfs>'
                         '<numFmts count="1"><numFmt numFmtId="164" formatCode="000"/></numFmts></styleSheet>',
        'xl/worksheets/sheet1.xml': f'<worksheet xmlns="{main}"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>说明页</t></is></c></row></sheetData></worksheet>',
    }

    def cells(index, values):
        output = []
        for col, value in zip('ABCDEFGHIJKLMNOPQRSTUVWXYZ', values):
            address = col+str(index)
            if edits and address in edits:
                output.append(edits[address])
            elif isinstance(value, str):
                output.append(f'<c r="{address}" t="inlineStr"><is><t>{escape(value)}</t></is></c>')
            elif isinstance(value, bool):
                output.append(f'<c r="{address}" t="b"><v>{int(value)}</v></c>')
            elif isinstance(value, date):
                epoch = date(1904, 1, 1) if epoch1904 else date(1899, 12, 30)
                output.append(f'<c r="{address}" s="1"><v>{(value-epoch).days}</v></c>')
            elif value is not None:
                output.append(f'<c r="{address}"><v>{value}</v></c>')
        return f'<row r="{index}">' + ''.join(output) + '</row>'

    data = cells(1, ['公开样本']) + cells(3, fields) + ''.join(cells(i, row) for i, row in enumerate(rows, 4))
    parts['xl/worksheets/sheet2.xml'] = f'<worksheet xmlns="{main}"><sheetData>{data}</sheetData>{merge}</worksheet>'
    stream = BytesIO()
    with ZipFile(stream, 'w', compression=ZIP_DEFLATED) as archive:
        for name, content in parts.items():
            archive.writestr(ZipInfo(name), content, compress_type=ZIP_DEFLATED)
    return stream.getvalue()


def stage_format(service, name, content, options=None, *, synthetic=True):
    response = service.request('POST', '/uploads/stage', params={'access_tier':'A0', 'synthetic':str(synthetic).lower()},
                               files={'file':(name, content)})
    return {'file_token': ok(response)['file_token'], 'name': name, 'synthetic': synthetic,
            'source_note': 'B3 deterministic test sample', 'options': options or {'key_fields':KEYS}}


def preview_format(service, body, **options):
    return service.request('POST', '/formats/import/preview', json=body, **options)


def import_format(service, name, content, options=None, *, synthetic=True):
    body = stage_format(service, name, content, options, synthetic=synthetic)
    preview = ok(preview_format(service, body))
    return call(service, '/formats/import/confirm', {**body, 'expected_hash':preview['expected_hash']}), preview


def import_state(service, token):
    with Ledger(service.root).connection() as sql:
        return {
            **{layer: sql.execute('SELECT count(*) FROM datasets WHERE data_layer=?', (layer,)).fetchone()[0]
               for layer in ('D0', 'D1')},
            'snapshots': sql.execute('SELECT count(*) FROM dataset_snapshots').fetchone()[0],
            'heads': sql.execute('SELECT count(*) FROM dataset_heads').fetchone()[0],
            'consumed': sql.execute('SELECT consumed_at FROM staged_uploads WHERE file_token=?',
                                    (token,)).fetchone()[0] is not None,
        }


def exercise_display_formats(service, owner):
    scenarios = [
        ('code', 1, '00', None),
        ('code', 1, '000', None),
        ('code', 1, '00"-"0', None),
        ('code', 1, '"ID-"0', None),
        ('code', 1, r'0\-', None),
        ('code', 1, '0"-"', None),
        ('code', 1, '0-', None),
        ('code', 1, '"+"0', None),
        ('code', 1, '+0', None),
        ('code', 1, '0!', None),
        ('code', 1, '0/', None),
        ('code', 1, '0E+', None),
        ('code', 1, '[<0]0;[>0]-0;0', None),
        ('code', 1, '$0', None),
        ('code', '1-', 'General', '1-'),
        ('code', '+1', 'General', '+1'),
        ('code', '001', 'General', '001'),
        ('code', 1, 'General', 1),
        ('code', -12, '0;[Red]-0', -12),
        ('code', -12, '0;(0)', -12),
        ('code', -12, r'0;\-0', -12),
        ('code', -12, '0;0-', -12),
        ('code', 1200, '0.00E+00', 1200),
        ('code', 1200, '0.00E-00', 1200),
        ('amount', 1.25, '0.000', '1.25'),
        ('amount', 1.25, '$0.00', '1.25'),
    ]
    options = {'sheet':'panel', 'key_fields':['code']}
    cases = []
    for field, value, number_format, expected in scenarios:
        workbook = Workbook()
        worksheet = workbook.active
        worksheet.title = 'panel'
        worksheet.append(['code', 'amount'])
        worksheet.append([value, 2] if field == 'code' else [1, value])
        worksheet['A2' if field == 'code' else 'B2'].number_format = number_format
        stream = BytesIO()
        workbook.save(stream)
        body = stage_format(service, 'panel.xlsx', stream.getvalue(), options)
        before = import_state(service, body['file_token'])
        preview = preview_format(service, body)
        payload = preview.json()
        expected_hash = payload['expected_hash'] if expected is not None else '0' * 64
        confirm = service.request('POST', '/formats/import/confirm', json={**body, 'expected_hash':expected_hash})
        after = import_state(service, body['file_token'])
        case = {'field':field, 'value':value, 'number_format':number_format, 'preview_http':preview.status_code,
                'preview':payload, 'confirm_http':confirm.status_code, 'confirm':confirm.json(),
                'before':before, 'after':after}
        cases.append(case)
        if expected is None:
            for response in (preview, confirm):
                assert response.status_code == 422, response.text
                assert response.json()['error_code'] == 'FORMAT_INVALID'
                assert response.json()['location'] == {'sheet':'panel', 'row':2, 'field':field}
                assert 'stored as text in Excel' in response.json()['message']
            assert not before['consumed'] and after == before
            continue
        assert preview.status_code == 200 and payload['sample'][0]['values'][field] == expected
        assert type(payload['sample'][0]['values'][field]) is type(expected)
        published = ok(confirm)
        assert after == {'D0':before['D0']+1, 'D1':before['D1']+1, 'heads':before['heads']+2,
                         'snapshots':before['snapshots']+2, 'consumed':True}
        snapshot = ok(service.request('GET', f"/snapshots/{published['snapshot_id']}"))
        types = {col['physical_name']:col['physical_type'] for col in snapshot['columns']}
        expected_type = 'decimal' if field == 'amount' else ('integer' if type(expected) is int else 'string')
        assert types[field] == expected_type
        active = session(service, published)
        fields = selector(columns=['code','amount'])
        grant_id = grant(service, active, published, owner, fields, 'download')
        prepared = call(service, '/inputs/prepare', prepare_body(active, published, grant_id, fields))
        download = service.request('GET', f"/inputs/{prepared['view_ref']}/download")
        csv_rows = list(csv.DictReader(StringIO(download.text)))
        assert download.status_code == 200 and len(csv_rows) == 1 and csv_rows[0][field] == str(expected)
        case['persisted'] = {'physical_type':types[field], 'download_http':download.status_code, 'rows':csv_rows}
    return cases


def test_import_contract(tmp_path):
    root = tmp_path / 'import-instance'
    original = json_rows()
    with start(root, tmp_path / 'server.log') as service:
        service.init()
        legacy = dataset(service)
        native = ok(stage_file(service, fixture('original.dta'), 'original.dta'))
        old_dta = call(service, '/datasets/import', import_request(native['file_token'], dta=True))
        body = stage_format(service, 'panel.jsonl', original)
        preview = ok(preview_format(service, body))
        changed = ok(preview_format(service, {**body, 'options':{'key_fields':KEYS, 'types':{'gdp':'decimal'}}}))
        assert preview['expected_hash'] != changed['expected_hash']
        assert preview == ok(preview_format(service, body))
        assert service.request('POST', '/formats/import/preview', token=False, json=body).status_code == 401
        assert preview_format(service, {**body, 'access_tier':'A1'}).status_code == 403
        confirmed = {**body, 'expected_hash':preview['expected_hash']}
        assert service.request('POST', '/formats/import/confirm', json={**confirmed, 'expected_hash':'0'*64}).status_code == 409
        with ThreadPoolExecutor(max_workers=2) as pool:
            snapshots = list(pool.map(lambda _: call(service, '/formats/import/confirm', confirmed, key='publish-once'), range(2)))
        result = snapshots[0]
        assert snapshots[1] == result
        assert service.request('POST', '/formats/import/confirm', key='publish-once', json={**confirmed,'name':'different'}).status_code == 409
        assert service.request('POST', '/datasets/import', json=import_request(body['file_token'])).status_code != 200
        with Ledger(root).connection() as sql:
            assert sql.execute('SELECT count(*) FROM datasets').fetchone()[0] == 4
            assert sql.execute("SELECT count(*) FROM audit_events WHERE event_type='formatted_dataset_imported'").fetchone()[0] == 1
    with start(root, tmp_path / 'restarted.log') as service:
        for info in (legacy, old_dta, result):
            observed = ok(service.request('GET', f"/snapshots/{info['snapshot_id']}"))
            assert observed['manifest_hash'] == info['manifest_hash']
        assert observed['schema_version'] == 2 and observed['input_snapshot_refs'][0]['snapshot_id'] == result['d0_snapshot_id']
        source = ok(service.request('GET', f"/snapshots/{result['d0_snapshot_id']}"))
        assert source['files'][0]['sha256'] == sha(original)
        member = delegation(service, session(service, result)['session_id'])
        expired = stage_format(service, 'expired.jsonl', original)
        broken = stage_format(service, 'staged-tamper.jsonl', original)
        staged = stage_format(service, 'interrupted.jsonl', original)
        pending = {**staged, 'expected_hash':ok(preview_format(service, staged))['expected_hash']}
        with Ledger(root).connection(write=True) as sql:
            sql.execute("UPDATE staged_uploads SET expires_at=? WHERE file_token=?", (now(-60), expired['file_token']))
            staged_path = sql.execute("SELECT staged_path FROM staged_uploads WHERE file_token=?", (broken['file_token'],)).fetchone()[0]
        (root / 'data' / staged_path).write_bytes(original + b' ')
        rejected = [
            (preview_format(service, staged, token=member['delegate_token']), 403),
            (preview_format(service, expired), 404),
            (preview_format(service, broken), 409),
            (preview_format(service, {**staged, 'synthetic':False}), 409),
        ]
        for filename, content, options in [
            ('empty-key.jsonl', json_rows([('C01',None,100)]), {'key_fields':KEYS}),
            ('duplicate.xlsx', xlsx_bytes([ROWS[0],ROWS[0]]), {'key_fields':KEYS,'sheet':'城市数据','header_row':3}),
            ('duplicate.jsonl', json_rows([ROWS[0],ROWS[0]]), {'key_fields':KEYS}),
        ]:
            rejected.append((preview_format(service, stage_format(service, filename, content, options)), 422))
        assert [response.status_code for response,_ in rejected] == [code for _,code in rejected]
    crash = '''
from pathlib import Path
import os, sys, uvicorn
from argoism.api import create_app
def before_commit(event):
    os._exit(84)
uvicorn.run(create_app(Path(sys.argv[1]), before_publish_commit=before_commit),
            host='127.0.0.1', port=0, proxy_headers=False, access_log=False)
'''
    with start(root, tmp_path/'interrupted.log', command=[sys.executable,'-c',crash,str(root)]) as service:
        with pytest.raises(requests.ConnectionError):
            service.request('POST', '/formats/import/confirm', json=pending, key='retry-import')
        assert service.process.wait(timeout=12) == 84
    with start(root, tmp_path/'after-import-restart.log') as service:
        with Ledger(root).connection() as sql:
            assert sql.execute('SELECT count(*) FROM dataset_heads').fetchone()[0] == 4
            assert sql.execute('SELECT consumed_at FROM staged_uploads WHERE file_token=?',
                               (pending['file_token'],)).fetchone()[0] is None
        retry = call(service, '/formats/import/confirm', pending, key='retry-import')
        assert retry == call(service, '/formats/import/confirm', pending, key='retry-import')
    evidence(tmp_path, 'import-contract.json', {'published': result, 'original': source, 'analysis': observed,
        'preview': preview, 'crash_exit':84, 'restart_retry':retry,
        'rejections':[{'status':reply.status_code,'body':reply.json()} for reply,_ in rejected]})


def test_xlsx_import(service, tmp_path):
    owner = service.init()['owner_id']
    date_rows = [('001', date(2020, 2, 29), False), ('1', date(2020, 3, 1), None), ('中文', date(2021, 1, 1), True)]
    options = {'sheet':'城市数据', 'header_row':3, 'key_fields':KEYS}
    previews = []
    for epoch in (False, True):
        body = stage_format(service, 'cities.xlsx', xlsx_bytes(date_rows, epoch1904=epoch))
        assert ok(preview_format(service, body))['details']['sheets'] == ['说明', '城市数据']
        assert preview_format(service, {**body,'options':{**options,'sheet':'说明'}}).status_code == 422
        previews.append(ok(preview_format(service, {**body,'options':options})))
    assert previews[0]['sample'] == previews[1]['sample']
    assert [row['values'] for row in previews[0]['sample']] == [
        {'city_id':'001','year':'2020-02-29','gdp':False}, {'city_id':'1','year':'2020-03-01','gdp':None},
        {'city_id':'中文','year':'2021-01-01','gdp':True}]
    negatives = [
        xlsx_bytes(edits={'C4':'<c r="C4"><f>1+1</f><v>2</v></c>'}),
        xlsx_bytes(edits={'C4':'<c r="C4" t="e"><v>#VALUE!</v></c>'}),
        xlsx_bytes(edits={'A4':'<c r="A4" s="2"><v>1</v></c>'}),
        xlsx_bytes(merge='<mergeCells><mergeCell ref="A4:B4"/></mergeCells>'),
        xlsx_bytes(external=True), xlsx_bytes(edits={'B4':'<c r="B4" s="1"><v>60</v></c>'}),
        b'not a workbook']
    errors = []
    for content in negatives:
        failed = preview_format(service, stage_format(service, 'bad.xlsx', content, options))
        assert failed.status_code == 422, failed.text
        errors.append(failed.json())
    assert errors[0]['location'] == {'row':4,'field':'gdp','sheet':'城市数据'}
    compressed = BytesIO()
    with ZipFile(compressed, 'w', compression=ZIP_DEFLATED) as archive:
        archive.writestr('xl/oversized.xml', b' ' * (49 * 1024 * 1024))
    oversized = preview_format(service, stage_format(service, 'oversized.xlsx', compressed.getvalue(), options))
    assert oversized.status_code == 413
    errors.append(oversized.json())
    display_formats = exercise_display_formats(service, owner)
    evidence(tmp_path, 'xlsx.json', {'previews':previews,'rejections':errors,'display_formats':display_formats})


def test_parquet_import(service, tmp_path):
    service.init()
    source = pa.table({'code': ['001','1','中文'], 'exact': [9007199254740993, 0, -9],
                       'value': pa.array([Decimal('1234567890123.4500'), None, Decimal('0.0000')], type=pa.decimal128(20,4)),
                       'day': pa.array([date(2020,2,29), None, date(2025,1,1)], type=pa.date32()),
                       'valid': [False, True, None], 'note':['',None,'a\nb']})
    result, preview = import_format(service, 'precision.parquet', parquet_bytes(source), {'key_fields':['code']})
    assert preview['details']['row_groups'] == 2 and preview['row_count'] == 3
    observed = [item['values'] for item in preview['sample']]
    assert observed[0] == {'code':'001','exact':'9007199254740993','value':'1234567890123.4500',
                          'day':'2020-02-29','valid':False,'note':''}
    assert observed[1]['note'] is None and observed[-1]['code'] == '中文'
    snapshot = ok(service.request('GET', f"/snapshots/{result['snapshot_id']}"))
    stored_date = next(column for column in snapshot['columns'] if column['physical_name'] == 'day')
    assert (stored_date['physical_type'], stored_date['encoding']) == ('date', 'date32[day]')
    invalid = [pa.table({'code':['1','2','1']}), pa.table({'code':['1'], 'nested':[[1]]}),
               pa.table({'code':['1'], 'number':[float('inf')]}), pa.table({'code':[None,'1']})]
    rejected = [preview_format(service, stage_format(service,'bad.parquet',parquet_bytes(table),{'key_fields':['code']})) for table in invalid]
    rejected.append(preview_format(service, stage_format(service,'bad.parquet',parquet_bytes(source)[:-4],{'key_fields':['code']})))
    assert all(item.status_code == 422 for item in rejected)
    time_field = pa.array([datetime(2020,2,29,12,0,0,123000)], type=pa.timestamp('ms'))
    timestamp = stage_format(service, 'time.parquet', parquet_bytes(pa.table({'code':['001'],'when':time_field})),
                             {'key_fields':['code']})
    before = import_state(service, timestamp['file_token'])
    denied = preview_format(service, timestamp)
    confirm = service.request('POST', '/formats/import/confirm', json={**timestamp, 'expected_hash':'0' * 64})
    after = import_state(service, timestamp['file_token'])
    for response in (denied, confirm):
        assert response.status_code == 422 and response.json()['error_code'] == 'FORMAT_INVALID'
        assert response.json()['location'] == {'field':'when'}
        assert 'Source timestamps' in response.json()['message']
    assert not before['consumed'] and after == before
    evidence(tmp_path, 'parquet.json', {'publication':result, 'preview':preview, 'stored_date':stored_date,
        'rejections':[r.json() for r in rejected], 'timestamp_ms':{'preview_http':denied.status_code,
        'preview':denied.json(), 'confirm_http':confirm.status_code, 'confirm':confirm.json(), 'before':before, 'after':after}})


def test_jsonl_import(service, tmp_path):
    service.init()
    valid = b'{"id":"001","x":9007199254740993,"y":1234567890123.4500,"text":"","ok":false}\r\n' \
            b'{"ok":true,"id":"1","x":0,"text":null,"y":null}'
    options = {'key_fields':['id']}
    result, preview = import_format(service, 'exact.jsonl', valid, options)
    assert preview['sample'][0]['values'] == {'id':'001','x':'9007199254740993','y':'1234567890123.4500','text':'','ok':False}
    assert preview['sample'][1]['values'] == {'id':'1','x':0,'y':None,'text':None,'ok':True}
    bad_rows = [b'{"id":"A"}', b'{"id":"A","id":"B"}', b'[]', b'{"id":[1]}', b'\xff', b'{', b'',
                b'{"id":"A","x":"wrong","y":null,"text":null,"ok":true}',
                b'{"id":"A","x":NaN,"y":null,"text":null,"ok":true}']
    errors = []
    for bad in bad_rows:
        response = preview_format(service, stage_format(service,'bad.jsonl',valid+b'\n'+bad+b'\n',options))
        assert response.status_code == 422, response.text
        assert response.json()['location']['row'] == 3
        errors.append(response.json())
    too_long = preview_format(service, stage_format(service,'bad.jsonl',b'{"id":"'+b'a'*66000+b'"}',options))
    assert too_long.status_code == 413
    evidence(tmp_path, 'jsonl.json', {'publication':result,'preview':preview,'rejections':errors})


def native_dta(service, directory, payload, *, stringcols='1', post=''):
    from argoism.stata import batch, find_stata
    directory.mkdir()
    exe, _ = find_stata(Ledger(service.root))
    (directory / 'panel.csv').write_bytes(payload)
    batch(exe, directory, f'import delimited using panel.csv, stringcols({stringcols}) asdouble\n{post}\nsave panel.dta\n',
          products=('panel.dta',))
    return (directory / 'panel.dta').read_bytes()


def test_dta_roundtrip(service, tmp_path):
    from argoism.datasets import for_actor, load_snapshot
    from argoism.auth import identity
    from argoism.format_dta import compare, rebuild_bytes
    from argoism.format_service import load_data
    from argoism.stata import find_stata
    from test_release import backend

    service.init()
    original = fixture('original.dta')
    legacy = call(service, '/datasets/import', import_request(ok(stage_file(service, original, 'original.dta'))['file_token'], dta=True))
    source = {'d0_snapshot_id':legacy['snapshot_id'],'name':'F2 分析','synthetic':True,'source_note':'F2',
              'options':{'key_fields':['id']}}
    request = {**source,'expected_hash':ok(preview_format(service, source))['expected_hash']}
    existing = call(service, '/formats/import/confirm', request)
    new, forecast = import_format(service, 'original.dta', original, {'key_fields':['id']})
    assert existing['d0_snapshot_id'] == legacy['snapshot_id'] != new['d0_snapshot_id']
    assert forecast['details']['verification']['state'] == 'matched'
    sid = new['snapshot_id']
    base = f'/formats/snapshots/{sid}'
    outcome = ok(service.request('GET', base+'/stata-verification'))
    payload = service.request('GET', base+'/rebuilt-dta')
    assert payload.ok and sha(payload.content) != sha(original)
    assert service.request('GET', f"/formats/snapshots/{new['d0_snapshot_id']}/original").content == original
    assert preview_format(service, {**source,'options':{'key_fields':['reading']}}).status_code == 422
    ledger = Ledger(service.root)
    with ledger.connection() as sql:
        actor = identity(sql, 'Bearer '+service.token)
        _, _, manifest = load_snapshot(sql, actor, sid)
        table, meta = load_data(for_actor(ledger, sql, actor), manifest)
    exe, _ = find_stata(ledger)
    altered = meta['stata']
    misplaced = next(row for row, code in altered['missing']['reading'].items() if code == '.a')
    del altered['missing']['reading'][misplaced]
    wrong, _, inputs = rebuild_bytes(exe, tmp_path / 'negative-rebuild', table, altered)
    discrepancy = compare(exe, tmp_path / 'native-difference', original, wrong, ['id'])
    assert discrepancy['state'] == 'mismatch'
    assert {'kind':'missing_code','key':{'id':28},'field':'reading','original':'.a','rebuilt':'.'} in discrepancy['differences']
    annotation = next(file for file in manifest.files if file.file_role == 'metadata')
    blob = backend(service).remote_blob(annotation.sha256)
    bytes_before = blob.read_bytes()
    blob.chmod(stat.S_IREAD | stat.S_IWRITE)
    try:
        blob.write_bytes(bytes_before + b'\n')
        assert service.request('GET', base+'/rebuilt-dta').json()['error_code'] == 'STORAGE_INTEGRITY'
    finally:
        blob.write_bytes(bytes_before)
        blob.chmod(stat.S_IREAD)
    evidence(tmp_path, 'dta-roundtrip.json', {'existing': existing,'new': new,'original': sha(original),'rebuilt':sha(payload.content),
             'verification':outcome,'negative':discrepancy,'negative_rebuild_inputs':inputs})


def city_sources(service, root):
    fields = [*FIELDS, 'hidden']
    rows = [(*row, 'restricted-example') for row in ROWS]
    csv_text = ','.join(fields)+'\n'+'\n'.join(','.join('' if item is None else str(item) for item in row) for row in rows)+'\n'
    originals = [
        ('panel.xlsx', xlsx_bytes(rows, fields=fields), {'key_fields':KEYS,'sheet':'城市数据','header_row':3}),
        ('panel.parquet', parquet_bytes(pa.table({name:[row[i] for row in rows] for i, name in enumerate(fields)})), {'key_fields':KEYS}),
        ('panel.jsonl', ('\n'.join(json.dumps(dict(zip(fields,row))) for row in rows)+'\n').encode(), {'key_fields':KEYS}),
        ('panel.dta', native_dta(service, root / 'stata-cities', csv_text.encode(), stringcols='1 4',
                                post='recast long year gdp\nlabel variable hidden "restricted-label"'), {'key_fields':KEYS}),
    ]
    for name, data, options in originals:
        result, _ = import_format(service, name, data, options)
        yield name, result


def test_scoped_views(service, tmp_path):
    service.init()
    outcomes = []
    narrow = selector('C01')
    for name, asset in city_sources(service, tmp_path):
        active = session(service, asset)
        member = delegation(service, active['session_id'])
        token = member['delegate_token']
        principal = member['principal_id']
        download = grant(service, active, asset, principal, narrow, 'download')
        compute_id = grant(service, active, asset, principal, narrow, 'compute')
        read = prepare_body(active, asset, download, selector())
        calculate = prepare_body(active, asset, compute_id, selector())
        view = call(service, '/inputs/prepare', read, token=token, key='formatted-download')
        url = f"/inputs/{view['view_ref']}/download"
        content = service.request('GET', url, token=token)
        assert content.ok and content.text == ('city_id,year,gdp\nC01,2020,100\nC01,2021,110\n')
        description = ok(service.request('GET', f"/snapshots/{asset['snapshot_id']}", token=token))
        assert not description['files'] and not description['source_refs'] and not description['input_snapshot_refs']
        assert 'hidden' not in json.dumps(description)
        computed = call(service, '/inputs/prepare', calculate, token=token)
        assert computed['row_count'] == 2 and 'csv' not in computed
        assert service.request('GET', f"/inputs/{computed['view_ref']}/download", token=token).status_code == 403
        download_run = service.request('POST','/stata/preview',json={**read,'outcome':'gdp','predictor':'year','cluster':'city_id'},token=token)
        assert download_run.status_code == 403
        for bad in (selector('C02'),selector(columns=[*FIELDS,'hidden']),{**selector(),'purpose':'unapproved'}):
            assert service.request('POST','/inputs/prepare',json={**read,'selector':bad},token=token).status_code == 403
        if name.endswith('jsonl'):
            _, values = asyncio.run(stdio(service, token, [('dataset_prepare_input',{**read,'idempotency_key':'mcp-format'},True),
                                                            ('dataset_prepare_input',{**calculate,'idempotency_key':'mcp-compute'},True)]))
            assert values[0]['csv'] == content.text and 'csv' not in values[1]
            foreign = session(service, asset)
            cross = service.request('POST','/inputs/prepare',json={**read,'session_id':foreign['session_id']},token=token)
            assert cross.status_code in (403,404)
            limited = {**narrow,'limit':1}
            limit_id = grant(service, active, asset, principal, limited, 'download')
            limit_view = call(service, '/inputs/prepare', prepare_body(active,asset,limit_id,selector()), token=token)
            assert limit_view['row_count'] == 1
            with Ledger(service.root).connection(write=True) as sql:
                sql.execute('UPDATE data_grants SET valid_from=?,expires_at=? WHERE id=?', (now(-120),now(-1),limit_id))
            assert service.request('GET', f"/inputs/{limit_view['view_ref']}/download", token=token).status_code == 403
        call(service, f'/grants/{download}/revoke', {})
        assert service.request('GET', url, token=token).status_code == 403
        assert service.request('POST','/inputs/prepare',json=read,token=token,key='formatted-download').status_code == 403
        outcomes.append({'format': name,'rows':list(csv.DictReader(StringIO(content.text))), 'compute_lock':computed,
                         'hidden_fields_removed':True,'revoked_status':403,
                         'download_only_run_denial':download_run.json()})
    f2, _ = import_format(service, 'original.dta', fixture('original.dta'), {'key_fields':['id']})
    active = session(service, f2)
    member = delegation(service, active['session_id'])
    token = member['delegate_token']
    columns = selector(columns=['id','reading'])
    ref = grant(service, active, f2, member['principal_id'], columns, 'download')
    view = call(service, '/inputs/prepare', prepare_body(active,f2,ref,columns), token=token)
    response = service.request('GET', f"/inputs/{view['view_ref']}/download", token=token)
    raw = list(csv.DictReader(StringIO(response.text)))
    assert response.ok and raw[0] == {'id':'1','reading':'0.0'}
    assert {item['reading'] for item in raw[1:]} == {'.',*('.'+chr(i) for i in range(97,123))}
    assert view['fields'][1]['missing_semantics'] == 'stata_native'
    text_data, _ = import_format(service,'typed.jsonl',b'{"id":"001","value":""}\n{"id":"1","value":null}\n',{'key_fields':['id']})
    active = session(service,text_data)
    member = delegation(service,active['session_id'])
    token = member['delegate_token']
    fields = selector(columns=['id','value'])
    download = grant(service,active,text_data,member['principal_id'],fields,'download')
    read = call(service,'/inputs/prepare',prepare_body(active,text_data,download,fields),token=token)
    downloaded = service.request('GET',f"/inputs/{read['view_ref']}/download",token=token)
    assert downloaded.headers['Content-Type'] == 'application/json'
    assert downloaded.json()['rows'] == [{'id':'001','value':''},{'id':'1','value':None}]
    compute = grant(service,active,text_data,member['principal_id'],fields,'compute')
    denied = service.request('POST','/inputs/prepare',json=prepare_body(active,text_data,compute,fields),token=token)
    assert denied.status_code == 422 and denied.json()['error_code'] == 'FORMAT_LOSSY_PROJECTION'
    call(service,f"/delegations/{member['delegation_id']}/revoke",{})
    assert service.request('GET',f"/inputs/{read['view_ref']}/download",token=token).status_code == 401
    evidence(tmp_path,'scoped-views.json',{'sources':outcomes,'F2':raw,'F2_encoding':view['fields'],
             'typed_view':downloaded.json(),'lossy_projection_refused':denied.json()})


def test_formal_analysis(service, tmp_path):
    owner = service.init()['owner_id']
    fractional = b'{"city_id":"C01","year":2010,"gdp":0.123456789123456789123456789}\n'
    precise, _ = import_format(service,'binary64-boundary.jsonl',fractional)
    active = session(service,precise)
    scope = selector()
    body = prepare_body(active,precise,grant(service,active,precise,owner,scope),scope)
    unrepresentable = service.request('POST','/stata/preview',
                                      json={**body,'outcome':'gdp','predictor':'year','cluster':'city_id'})
    assert unrepresentable.status_code == 422 and unrepresentable.json()['error_code'] == 'STATA_DOUBLE_RANGE'
    results = []
    for name, snapshot in city_sources(service, tmp_path):
        active = session(service,snapshot)
        put_script(service,active).write_bytes(fixture('format_analyze.py'))
        checkpoint = freeze(service,active)
        columns = selector()
        grant_id = grant(service, active, snapshot, owner, columns)
        request = prepare_body(active,snapshot,grant_id,columns)
        formal = name.endswith('jsonl')
        run_body = run_payload(service,active,checkpoint,request,'formal' if formal else 'exploration')
        run = call(service,'/runs',run_body)
        if formal:
            ok(confirm_run(service,run))
        obtained = completed(service,run)
        assert obtained['result'] == {'count':3,'sum':410} and obtained['format_locks']['table']['selected_rows'] == 4
        narrow = {**request,'selector':selector('C01')}
        subset = completed(service, call(service,'/runs',run_payload(service,active,checkpoint,narrow)))
        assert subset['result'] == {'count':2,'sum':210}
        results.append({'format':name,'full':obtained,'C01':subset})
    census = fixture(PANEL)
    public = native_dta(service, tmp_path / 'census-native-source', census,
                        post='recast long year resident_population post2020')
    dta_public, _ = import_format(service,'census.dta',public,{'key_fields':PANEL_KEYS},synthetic=False)
    panel = pa.table({name:[row[name] if name == 'area_id' else int(row[name])
                           for row in csv.DictReader(StringIO(census.decode()))] for name in PANEL_COLUMNS})
    parquet_public, _ = import_format(service,'census.parquet',parquet_bytes(panel),{'key_fields':PANEL_KEYS},synthetic=False)
    independent = native_reference(service, tmp_path / 'native-csv', census)
    from argoism.stata import batch, find_stata
    exe, _ = find_stata(Ledger(service.root))
    native_dir = tmp_path / 'native-rebuilt'
    native_dir.mkdir()
    dta_file = service.request('GET', f"/formats/snapshots/{dta_public['snapshot_id']}/rebuilt-dta")
    assert dta_file.ok
    (native_dir / 'rebuilt.dta').write_bytes(dta_file.content)
    script = fixture('census_table_e_reference.do').decode().replace(
        'import delimited using panel.csv, varnames(1) stringcols(1) asdouble', 'use rebuilt.dta, clear')
    native_status = batch(exe, native_dir, script, products=('reference.txt','keys.csv'))
    nums = [float(value) for value in (native_dir / 'reference.txt').read_text().split()]
    assert nums[:2] == [102,51]
    assert digest(sorted((row['area_id'], row['year']) for row in csv.DictReader((native_dir/'keys.csv').read_text().splitlines()))) == independent['sample_keys_sha256']
    for actual, expected in zip(nums[2:], [item for pair in zip(independent['coefficients'],independent['std_errors']) for item in pair], strict=True):
        assert abs(actual-expected) <= 1e-6+1e-9*abs(expected)
    comparisons = []
    for snapshot in (dta_public, parquet_public):
        _, request = panel_request(service,owner,snapshot)
        if comparisons:
            crossed = service.request('POST','/stata/preview',json={**request,'mode':'formal',
                'exploration_run_id':comparisons[0]['exploration']['run_id']})
            assert crossed.status_code == 409 and crossed.json()['error_code'] == 'STATA_EXPLORATION_MISMATCH'
        explored = completed(service, call(service,'/stata/runs',request))
        formal_request = {**request,'mode':'formal','exploration_run_id':explored['run_id']}
        preview = call(service,'/stata/preview',formal_request)
        run = call(service,'/stata/runs',{**formal_request,'expected_preview_hash':preview['preview_hash']})
        assert run['state'] == 'awaiting_owner_confirmation'
        ok(confirm_run(service,run))
        formal = completed(service,run)
        outcome = formal['result']
        assert outcome['observations'] == independent['observations'] == 102
        assert outcome['clusters'] == independent['clusters'] == 51
        assert outcome['sample_keys_sha256'] == independent['sample_keys_sha256']
        for idx, term in enumerate(outcome['terms']):
            for got, wanted in ((term['coefficient'], independent['coefficients'][idx]), (term['std_error'], independent['std_errors'][idx])):
                assert abs(got-wanted) <= 1e-6+1e-9*abs(wanted)
        accepted = call(service,f"/runs/{run['run_id']}/accept",{'expected_receipt_hash':formal['receipt_hash'],
                        'decision':'accepted','reason':'Public Table E native verification'})
        assert accepted['human_decision'] == 'accepted'
        comparisons.append({'exploration':explored,'formal':formal,'acceptance':accepted})
    pattern = [{'area_id':f'{area:03}','year':2010+post*10,'resident_population':100+offset*offset+post*(10+offset),
                'post2020':post} for area in range(1,9) for offset in [(area-1)%4] for post in (0,1)]
    sample, _ = import_format(service,'scope.jsonl', ('\n'.join(json.dumps(row) for row in pattern)+'\n').encode(),{'key_fields':PANEL_KEYS})
    _, broad = panel_request(service,owner,sample)
    scopes = [{**broad['selector'],'key_filters':[{'field':'area_id','operator':'in','value':[f'{i:03}' for i in range(first,first+4)]}]}
              for first in (1,5)]
    first = completed(service,call(service,'/stata/runs',{**broad,'selector':scopes[0]}))
    alternate = {**broad,'mode':'formal','selector':scopes[1]}
    normalized = call(service,'/stata/preview',alternate)['data']
    assert first['stata_lock']['prepared_sha256'] == normalized['prepared_sha256']
    assert first['result']['sample_keys_sha256'] != normalized['eligible_sample_keys_sha256']
    negatives = []
    for path in ('/stata/preview','/stata/runs'):
        denial = service.request('POST',path,json={**alternate,'exploration_run_id':first['run_id']})
        assert denial.status_code == 409 and denial.json()['error_code'] == 'STATA_EXPLORATION_MISMATCH'
        negatives.append(denial.json())
    evidence(tmp_path,'formal-analysis.json',{'python':results,'reference':independent,'comparisons':comparisons,
             'rebuilt_native':{'stats':nums,'completion':native_status,'sha256':sha(dta_file.content)},
             'cross_snapshot':crossed.json(),'same_snapshot_different_keys':negatives,
             'binary64_precision_denial':unrepresentable.json()})


def test_partition_versions(tmp_path):
    from b3_version_cases import partition_versions
    partition_versions(tmp_path, parquet_bytes, import_format, stage_format)


def test_workbench_recovery(tmp_path):
    from b3_workbench_cases import workbench_recovery
    workbench_recovery(tmp_path, xlsx_bytes, json_rows, ROWS)
