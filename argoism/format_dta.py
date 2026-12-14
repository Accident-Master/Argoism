"""Native DTA conversion using a typed table and detached Stata metadata."""

from datetime import date, datetime, timedelta
from pathlib import Path
import re
from tempfile import TemporaryDirectory

import pyarrow as pa
import pyarrow.parquet as pq

from argoism.core import Problem, canonical, sha
from argoism.format_io import MAX_CELLS, MAX_COLS, MAX_ROWS, refused, write_parquet
from argoism.stata import batch, find_stata
from argoism.stata_dta import DTA_SCRIPT, unpack


NATIVE_LOAD = f"""use source.dta, clear
if _N > {MAX_ROWS} | c(k) > {MAX_COLS} | _N*c(k) > {MAX_CELLS} error 901
"""

EXPORT = DTA_SCRIPT.split('quietly datasignature')[0].replace('use source.dta, clear', NATIVE_LOAD) + r'''
local dataset_label : data label
mata:
void export_values() {
    real scalar f, j, i, v
    f = fopen("values.txt", "w")
    fput(f, "h" + hextext(st_local("dataset_label")))
    for (j=1; j<=st_nvar(); j++) {
        for (i=1; i<=st_nobs(); i++) {
            if (substr(st_vartype(j),1,3)=="str") {
                if (strlen(st_sdata(i,j))>16384 | strpos(st_sdata(i,j),char(0))) _error(3498)
                fput(f,"h"+hextext(st_sdata(i,j)))
            }
            else {
                v=st_data(i,j)
                if (missing(v)) fput(f,strofreal(v))
                else fput(f,strtrim(strofreal(v,"%21x")))
            }
        }
    }
    fclose(f)
}
export_values()
end
'''
BUILD = r'''
mata:
string scalar fromhex(string scalar text) {
    real scalar i, hi, lo
    string scalar out, digits
    out=""
    digits="0123456789abcdef"
    for (i=2; i<=strlen(text); i=i+2) {
        hi=strpos(digits,substr(text,i,1))-1
        lo=strpos(digits,substr(text,i+1,1))-1
        out=out+char(16*hi+lo)
    }
    return(out)
}
void rebuild() {
    real scalar f, n, cols, i, j, q, k, index
    real colvector codes
    string colvector labels
    string scalar typ, name, vl, fmt, label
    f=fopen("rebuild.txt","r")
    n=strtoreal(fget(f))
    cols=strtoreal(fget(f))
    st_local("ordering",fget(f))
    st_local("dataset_label",fromhex(fget(f)))
    st_addobs(n)
    for (j=1; j<=cols; j++) {
        name=fget(f)
        typ=fget(f)
        fmt=fget(f)
        label=fromhex(fget(f))
        vl=fromhex(fget(f))
        index=st_addvar(typ,name)
        st_varformat(index,fmt)
        st_varlabel(index,label)
        q=strtoreal(fget(f))
        if (q>0) {
            codes=J(q,1,.)
            labels=J(q,1,"")
            for (k=1;k<=q;k++) {
                codes[k]=strtoreal(fget(f))
                labels[k]=fromhex(fget(f))
            }
            st_vlmodify(vl,codes,labels)
            st_varvaluelabel(index,vl)
        }
        for (i=1; i<=n; i++) {
            if (substr(typ,1,3)=="str") st_sstore(i,index,fromhex(fget(f)))
            else st_store(i,index,strtoreal(fget(f)))
        }
    }
    fclose(f)
}
rebuild()
end
if `"`dataset_label'"' != "" label data `"`dataset_label'"'
if "`ordering'" != "" sort `ordering', stable
save rebuilt.dta
'''
COMPARE = r'''
use source.dta, clear
quietly datasignature
local expected = r(datasignature)
use rebuilt.dta, clear
quietly cf _all using source.dta
quietly datasignature
assert r(datasignature) == "`expected'"
file open signature using signature.txt, write text
file write signature "`expected'" _n
file close signature
'''

EPOCH = date(1960, 1, 1)
EPOCH_TIME = datetime(1960, 1, 1)
NUMERIC = {'byte': pa.int8(), 'int': pa.int16(), 'long': pa.int32(), 'float': pa.float32(), 'double': pa.float64()}


def number(value):
    significand, exponent = value.split('X')
    return float.fromhex(significand + 'p' + str(int(exponent, 16)))


def encode(value):
    return 'h' + value.encode('utf-8').hex()


def decode(value):
    if not value.startswith('h'):
        raise ValueError('Invalid Stata text encoding')
    return bytes.fromhex(value[1:]).decode('utf-8')


def stata_type(variable):
    storage = variable['storage_type']
    fmt = variable['format']
    if storage.startswith('str'):
        return pa.string()
    if fmt.startswith('%td'):
        return pa.date32()
    if fmt.startswith('%tc'):
        return pa.timestamp('ms')
    if fmt.startswith('%t') or storage not in NUMERIC:
        raise refused('Unsupported Stata storage or date format', field=variable['name'])
    return NUMERIC[storage]


def read_native(executable, path, content):
    path.mkdir()
    (path / 'source.dta').write_bytes(content)
    native = batch(executable, path, EXPORT, products=('values.txt', 'original.tsv'))
    try:
        profile = unpack(path / 'original.tsv')
        lines = iter((path / 'values.txt').read_text(encoding='ascii').splitlines())
        dataset_label = decode(next(lines))
        if any(ch in dataset_label for ch in ('"', '`', '$', '\r', '\n', '\0')):
            raise refused('Unsupported syntax in Stata dataset label')
        arrays, missing = {}, {}
        for variable in profile['variables']:
            name = variable['name']
            if not name.isidentifier():
                raise refused('Unsupported Stata identifier')
            dtype = stata_type(variable)
            tokens = [next(lines) for _ in range(profile['row_count'])]
            if pa.types.is_string(dtype):
                arrays[name] = pa.array([decode(x) for x in tokens], type=dtype)
                continue
            values = [None if x.startswith('.') else number(x) for x in tokens]
            if dtype in (pa.date32(), pa.timestamp('ms')):
                if any(value is not None and int(value) != value for value in values):
                    raise refused('Stata date values must have integral date units', field=name)
                values = [None if value is None else EPOCH + timedelta(days=int(value)) if dtype == pa.date32()
                          else EPOCH_TIME + timedelta(milliseconds=int(value)) for value in values]
            elif pa.types.is_integer(dtype):
                values = [int(x) if x is not None else None for x in values]
            arrays[name] = pa.array(values, type=dtype)
            missing[name] = {str(i): x for i, x in enumerate(tokens) if re.fullmatch(r'\.[a-z]', x)}
        if next(lines, None) is not None:
            raise ValueError('Extra Stata rows')
    except (ValueError, OverflowError, StopIteration, pa.ArrowException):
        raise refused('Unsupported Stata data or metadata encoding') from None
    return pa.table(arrays), {'profile': profile, 'dataset_label': dataset_label, 'missing': missing}, native


def rebuild(executable, directory):
    if {file.name for file in directory.iterdir()} != {'table.parquet', 'semantics.json'}:
        raise Problem(409, 'STATA_REBUILD_INPUT', 'Use only the typed table and semantic metadata')
    import json
    data = pq.read_table(directory / 'table.parquet', use_threads=False)
    meta = json.loads((directory / 'semantics.json').read_bytes())
    profile = meta['profile']
    if (any(not key.isidentifier() or key not in data.column_names for key in profile['sort_keys'])
        or any(ch in meta['dataset_label'] for ch in ('"', '`', '$', '\r', '\n', '\0'))):
        raise refused('Unsupported Stata metadata')
    lines = [str(data.num_rows), str(data.num_columns), ' '.join(profile['sort_keys']), encode(meta['dataset_label'])]
    for variable in profile['variables']:
        name = variable['name']
        labels = variable['value_labels']
        lines.extend((name, variable['storage_type'], variable['format'], encode(variable['label']),
                      encode(variable['value_label_set']), str(len(labels))))
        for code, label in labels.items():
            lines.extend((code, encode(label)))
        for i, item in enumerate(data[name].to_pylist()):
            if isinstance(item, str):
                lines.append(encode(item))
            elif item is None:
                lines.append(meta['missing'].get(name, {}).get(str(i), '.'))
            elif isinstance(item, datetime):
                delta = item - EPOCH_TIME
                lines.append(str(delta.days * 86400000 + delta.seconds * 1000 + delta.microseconds // 1000))
            elif isinstance(item, date):
                lines.append(str((item - EPOCH).days))
            else:
                lines.append(str(item))
    (directory / 'rebuild.txt').write_text('\n'.join(lines)+'\n', encoding='utf-8')
    return batch(executable, directory, BUILD, products=('rebuilt.dta',))


def rebuild_bytes(executable, path, table, semantics):
    path.mkdir()
    files = {'table.parquet': write_parquet(table), 'semantics.json': canonical(semantics).encode('utf-8')}
    for name, content in files.items():
        (path / name).write_bytes(content)
    native = rebuild(executable, path)
    return (path / 'rebuilt.dta').read_bytes(), native, {name: sha(data) for name, data in files.items()}


def compare(executable, root, original, rebuilt, keys):
    root.mkdir()
    first, expected, _ = read_native(executable, root / 'original', original)
    second, actual, _ = read_native(executable, root / 'rebuilt', rebuilt)
    diff = []
    if not first.schema.equals(second.schema) or first.num_rows != second.num_rows:
        diff.append({'kind': 'shape_or_type'})
    else:
        by_key = first.select(keys).to_pylist() if keys else [{} for _ in range(first.num_rows)]
        for name in first.column_names:
            left_missing = expected['missing'].get(name, {})
            right_missing = actual['missing'].get(name, {})
            for i, (left, right) in enumerate(zip(first[name].to_pylist(), second[name].to_pylist(), strict=True)):
                if left_missing.get(str(i)) != right_missing.get(str(i)):
                    diff.append({'kind': 'missing_code', 'key': by_key[i], 'field': name,
                                 'original': left_missing.get(str(i), '.'), 'rebuilt': right_missing.get(str(i), '.')})
                elif left != right:
                    diff.append({'kind': 'value', 'key': by_key[i], 'field': name})
                if len(diff) >= 100:
                    break
            if len(diff) >= 100:
                break
    metadata = expected['profile'] == actual['profile'] and expected['dataset_label'] == actual['dataset_label']
    if not metadata:
        diff.append({'kind': 'metadata'})
    (root / 'source.dta').write_bytes(original)
    (root / 'rebuilt.dta').write_bytes(rebuilt)
    try:
        status = batch(executable, root, COMPARE, products=('signature.txt',))
    except Problem as error:
        if error.code != 'STATA_COMMAND_FAILED':
            raise
        return {'state': 'mismatch', 'native_error': error.code, 'differences': diff}
    signature = (root / 'signature.txt').read_text(encoding='ascii').strip()
    return {'state': 'matched' if not diff else 'mismatch', 'native': status, 'datasignature': signature,
            'cf': 'matched', 'differences': diff, 'metadata_equal': metadata}


def convert(ledger, content, options):
    if not (content.startswith(b'<stata_dta>') and content.endswith(b'</stata_dta>')):
        raise refused('Expected a supported modern DTA file')
    if options.sheet is not None or options.header_row != 1 or options.types:
        raise refused('DTA reconstruction uses native fields and types')
    executable, _ = find_stata(ledger)
    with TemporaryDirectory(prefix='arg-stata-formats-') as temp:
        root = Path(temp)
        table, semantics, native = read_native(executable, root / 'extraction', content)
        if not table.num_rows:
            raise refused('DTA contains no observations')
        if options.key_fields:
            from argoism.format_io import validate_keys
            validate_keys(table, options, range(1, table.num_rows+1))
            rebuilt, rebuilt_status, hashes = rebuild_bytes(executable, root / 'clean-rebuild', table, semantics)
            report = compare(executable, root / 'native-compare', content, rebuilt, options.key_fields)
            if report['state'] != 'matched':
                raise Problem(409, 'STATA_DTA_ROUNDTRIP', 'The transformed file did not pass native semantic comparison')
            details = {'verification': report, 'reconstruction': rebuilt_status, 'reconstruction_inputs_sha256': hashes}
        else:
            details = {'verification': {'state': 'key_selection_required', 'native': native}}
    return table, list(range(1, table.num_rows+1)), details, {'stata': semantics}
