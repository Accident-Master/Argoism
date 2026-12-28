"""Bounded typed imports and deterministic Parquet encoding for D1."""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO
import json
from math import isfinite
from pathlib import PurePosixPath
import posixpath
import re
from time import monotonic
from zipfile import BadZipFile, ZipFile

from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException
from openpyxl import load_workbook
from openpyxl.utils.datetime import CALENDAR_WINDOWS_1900
from openpyxl.utils.exceptions import InvalidFileException
import pyarrow as pa
import pyarrow.parquet as pq

from argoism.core import Problem


MAX_ROWS = 50000
MAX_COLS = 128
MAX_CELLS = 250000
MAX_TEXT = 16384
MAX_LINE = 65536
MAX_EXPANDED = 48 * 1024 * 1024
MAX_ZIP_ENTRIES = 256
MAX_PARSE_SECONDS = 25
VERSION = 'b3-formats-1'
SPREADSHEET = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
REL = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
XLSX_FORMAT_TOKEN = re.compile(r'"[^"]*"|\\.|[_*].|\[[^\]]*\]|[eE][+-]|.')
XLSX_FORMAT_DIRECTIVE = re.compile(
    r'\[(?:black|blue|cyan|green|magenta|red|white|yellow|color[0-9]+|\$-[\w-]+|[<>=][^\]]*)\]', re.I)
XLSX_NUMERIC_DISPLAY = re.compile(
    r'General|@|(?:[0#?][0#?,]*(?:\.[0#?]*)?|\.[0#?]+)(?:E[+-][0#?]+|%*)'
    r'|(?:[0#?]+ )?[0#?]+/(?:[0#?]+|[1-9][0-9]*)', re.I)


class FormatProblem(Problem):
    def __init__(self, code, message, *, row=None, field=None, sheet=None, status=422):
        super().__init__(status, code, message)
        self.location = {k: v for k, v in {'row': row, 'field': field, 'sheet': sheet}.items() if v is not None}


def refused(message, **location):
    return FormatProblem('FORMAT_INVALID', message, **location)


def budget(message='File exceeds parser limits'):
    return FormatProblem('FORMAT_LIMIT', message, status=413)


def check_limits(rows, columns, clock):
    if rows > MAX_ROWS or columns > MAX_COLS or rows * columns > MAX_CELLS or monotonic() - clock > MAX_PARSE_SECONDS:
        raise budget()


def check_names(names, *, row=None, sheet=None):
    if not names or any(not isinstance(name, str) or not name or name.strip() != name or len(name) > 128
                        or any(ord(ch) < 32 for ch in name) for name in names):
        raise refused('Column names must be nonempty bounded text', row=row, sheet=sheet)
    if len(set(names)) != len(names):
        raise refused('Duplicate column name', row=row, sheet=sheet)


def classify(dtype):
    if pa.types.is_string(dtype):
        return 'string'
    if pa.types.is_signed_integer(dtype):
        return 'integer'
    if pa.types.is_decimal(dtype):
        return 'decimal'
    if pa.types.is_boolean(dtype):
        return 'boolean'
    if dtype in (pa.float32(), pa.float64()):
        return 'float'
    if dtype == pa.date32():
        return 'date'
    if dtype == pa.timestamp('ms'):
        return 'timestamp'
    raise refused('Unsupported field type')


def value_type(value):
    return {str: 'string', int: 'integer', Decimal: 'decimal', bool: 'boolean', float: 'float', date: 'date'}.get(type(value))


def check_value(value, *, row, field, sheet=None):
    if isinstance(value, str) and len(value.encode('utf-8')) > MAX_TEXT:
        raise budget('Text cell exceeds byte limit')
    if type(value) is int and not -(2**63) <= value < 2**63:
        raise refused('Integer outside signed 64-bit range', row=row, field=field, sheet=sheet)
    if type(value) is float and not isfinite(value):
        raise refused('Non-finite numbers are unsupported', row=row, field=field, sheet=sheet)
    if isinstance(value, Decimal):
        exponent = value.as_tuple().exponent
        if abs(exponent) > 38 or len(value.as_tuple().digits) > 38:
            raise refused('Decimal exceeds exact precision limit', row=row, field=field, sheet=sheet)


def cast_value(value, kind, row, name, sheet):
    if value is None or value_type(value) == kind:
        return value
    if kind == 'integer' and isinstance(value, Decimal) and value == value.to_integral_value():
        return int(value)
    if kind == 'integer' and isinstance(value, str) and value and value.lstrip('-').isascii() and value.lstrip('-').isdecimal():
        try:
            return int(value)
        except ValueError:
            pass
    if kind == 'decimal' and type(value) is int:
        return Decimal(value)
    raise refused('Requested field type cannot preserve this value', row=row, field=name, sheet=sheet)


def typed_rows(names, rows, options, clock, *, sheet=None):
    check_names(names, sheet=sheet)
    if options.types.keys() - set(names):
        raise refused('Field mapping names an unknown column', sheet=sheet)
    columns = [[] for _ in names]
    kinds = [options.types.get(name) for name in names]
    locations = []
    for row_number, values in rows:
        locations.append(row_number)
        check_limits(len(locations), len(names), clock)
        for index, (name, value) in enumerate(zip(names, values, strict=True)):
            if name in options.types:
                value = cast_value(value, kinds[index], row_number, name, sheet)
            if value is not None:
                check_value(value, row=row_number, field=name, sheet=sheet)
                kind = value_type(value)
                if sheet is not None and kinds[index] == "integer" and kind == "decimal":
                    # Widen the prefix once, then cast incoming integers individually.
                    columns[index] = [Decimal(x) if x is not None else None for x in columns[index]]
                    kinds[index] = "decimal"
                elif sheet is not None and kinds[index] == "decimal" and kind == "integer":
                    value, kind = Decimal(value), "decimal"
                if not kind or kinds[index] not in (None, kind):
                    raise refused('Mixed or unsupported field type', row=row_number, field=name, sheet=sheet)
                kinds[index] = kind
            columns[index].append(value)
    if not locations:
        raise refused('Selected table has no rows', sheet=sheet)
    arrays = []
    for name, kind, values in zip(names, kinds, columns, strict=True):
        if kind == 'decimal':
            decimals = [v for v in values if v is not None]
            scale = max((max(0, -v.as_tuple().exponent) for v in decimals), default=0)
            precision = max((max(0, v.adjusted() + 1) + scale for v in decimals), default=1)
            if precision > 38:
                raise refused('Common decimal precision exceeds 38 digits', field=name, sheet=sheet)
            dtype = pa.decimal128(max(1, precision, scale), scale)
        else:
            dtype = {None: pa.string(), 'string': pa.string(), 'integer': pa.int64(), 'float': pa.float64(),
                     'boolean': pa.bool_(), 'date': pa.date32()}[kind]
        arrays.append(pa.array(values, type=dtype))
    return pa.Table.from_arrays(arrays, names=names), locations


def parse_jsonl(content, options, clock):
    def object_fields(pairs):
        result = {}
        for name, value in pairs:
            if name in result:
                raise refused('Repeated JSON property', field=name[:128])
            result[name] = value
        return result

    stream = BytesIO(content)
    names = None
    records = []
    total = 0
    for n in range(1, MAX_ROWS + 2):
        line = stream.readline(MAX_LINE + 1)
        if not line:
            break
        if len(line) > MAX_LINE:
            raise FormatProblem('FORMAT_LIMIT', 'JSON line exceeds byte limit', row=n, status=413)
        try:
            record = json.loads(line.decode('utf-8'), parse_float=Decimal, object_pairs_hook=object_fields)
        except FormatProblem as error:
            raise refused(str(error), row=n, **error.location) from None
        except (UnicodeError, ValueError, InvalidOperation, RecursionError):
            raise refused('Invalid UTF-8 JSON object', row=n) from None
        if not isinstance(record, dict) or not record or any(isinstance(v, (dict, list)) for v in record.values()):
            raise refused('Expected a flat JSON object', row=n)
        if names is None:
            names = list(record)
            check_names(names, row=n)
        if set(record) != set(names):
            raise refused('JSON properties differ from the first row', row=n,
                          field=sorted(set(record).symmetric_difference(names))[0][:128])
        check_limits(n, len(names), clock)
        total += len(line)
        records.append((n, [record[name] for name in names]))
    if not names:
        raise refused('JSONL is empty', row=1)
    return (*typed_rows(names, records, options, clock), {'source_bytes': total})


def parse_parquet(content, options, clock):
    if not content.startswith(b'PAR1') or not content.endswith(b'PAR1'):
        raise refused('Parquet signature or footer is invalid')
    try:
        with pq.ParquetFile(pa.BufferReader(content), thrift_string_size_limit=256 * 1024,
                            thrift_container_size_limit=25000, arrow_extensions_enabled=False) as source:
            schema = source.schema_arrow
            check_names(schema.names)
            check_limits(source.metadata.num_rows, len(schema), clock)
            if source.num_row_groups > 128:
                raise budget('Too many Parquet row groups')
            for field in schema:
                if classify(field.type) == 'timestamp':
                    raise refused('Source timestamps require an explicit supported time contract', field=field.name)
            total = 0
            for group in range(source.num_row_groups):
                row_group = source.metadata.row_group(group)
                for index in range(row_group.num_columns):
                    column = row_group.column(index)
                    if column.file_path:
                        raise refused('External Parquet column files are unsupported')
                    if not 0 <= column.total_uncompressed_size <= MAX_EXPANDED:
                        raise budget('Invalid Parquet column size')
                    total += column.total_uncompressed_size
            if total > MAX_EXPANDED:
                raise budget('Parquet uncompressed size exceeds budget')
            batches = []
            for item in source.iter_batches(batch_size=4096, use_threads=False):
                if item.nbytes > MAX_EXPANDED:
                    raise budget()
                check_limits(item.num_rows, item.num_columns, clock)
                batches.append(item)
            data = pa.Table.from_batches(batches, schema).replace_schema_metadata(None)
            if data.nbytes > MAX_EXPANDED or not data.num_rows:
                raise refused('Expected bounded nonempty Parquet data')
            if any(name not in schema.names or classify(schema.field(name).type) != kind for name, kind in options.types.items()):
                raise refused('Parquet mappings must match the exact source types')
            for name in data.column_names:
                for i, value in enumerate(data[name].to_pylist(), 1):
                    check_value(value, row=i, field=name)
            return data, list(range(1, data.num_rows + 1)), {'row_groups': source.num_row_groups}
    except (pa.ArrowException, OSError, OverflowError, ValueError):
        raise refused('Invalid or unsupported Parquet file') from None


def xlsx_parts(content, clock):
    if not content.startswith(b'PK\x03\x04'):
        raise refused('Expected an XLSX ZIP package')
    try:
        with ZipFile(BytesIO(content)) as archive:
            entries = archive.infolist()
            total = 0
            if len(entries) > MAX_ZIP_ENTRIES:
                raise budget('Too many XLSX members')
            parts = {}
            for member in entries:
                name = member.filename
                path = PurePosixPath(name)
                if path.is_absolute() or '\\' in name or ':' in name or '..' in path.parts or name in parts or member.flag_bits & 1:
                    raise refused('Invalid XLSX member')
                if any(s in name.lower() for s in ('vbaproject', 'externallinks', 'embeddings/')):
                    raise refused('Macro, external link or embedded content is unsupported')
                if member.is_dir():
                    continue
                if member.file_size + total > MAX_EXPANDED or monotonic() - clock > MAX_PARSE_SECONDS:
                    raise budget('XLSX exceeds expansion budget')
                with archive.open(member) as stream:
                    raw = stream.read(MAX_EXPANDED - total + 1)
                total += len(raw)
                if total > MAX_EXPANDED or len(raw) != member.file_size:
                    raise budget('XLSX exceeded declared or allowed size')
                if name.endswith(('.xml', '.rels')):
                    node = fromstring(raw, forbid_dtd=True)
                    if name.endswith('.rels') and any(el.get('TargetMode', '').lower() == 'external' for el in node):
                        raise refused('XLSX external relationships are unsupported')
                    if name.startswith('xl/worksheets/') and len(node.findall('.//' + SPREADSHEET + 'c')) > MAX_CELLS:
                        raise budget('Worksheet exceeds cell budget')
                    parts[name] = node
                else:
                    parts[name] = None
            return parts
    except (BadZipFile, DefusedXmlException, OSError, RuntimeError, ValueError, SyntaxError):
        raise refused('Invalid or unsafe XLSX package') from None


def xlsx_code_section(tokens, *, key, negative):
    body = []
    for token in tokens:
        if token.startswith('['):
            if key and not XLSX_FORMAT_DIRECTIVE.fullmatch(token):
                return True
            continue
        if token.startswith('_'):
            continue
        if token.startswith('*'):
            if token[1:].strip():
                return True
            continue
        if token.startswith('\\') or token.startswith('"'):
            literal = token[1:] if token.startswith('\\') else token[1:-1]
            if not literal:
                continue
            if not key or not negative or literal not in ('-', '(', ')'):
                return True
            token = literal
        body.append(token)
    display = ''.join(body)
    integer = re.split(r'[./]|e[+-]', display, maxsplit=1, flags=re.I)[0]
    if integer.count('0') > 1:
        return True
    if negative:
        if display.startswith('-'):
            display = display[1:]
        elif display.endswith('-'):
            display = display[:-1]
        elif display.startswith('(') and display.endswith(')'):
            display = display[1:-1]
    # Numeric measure columns retain the existing treatment of bare decorations.
    return key and not XLSX_NUMERIC_DISPLAY.fullmatch(display)


def xlsx_code_format(number_format, *, key):
    """Recognize numeric syntax and reject additional visible tokens on keys."""
    sections = [[]]
    for token in XLSX_FORMAT_TOKEN.findall(number_format):
        if token == ';':
            if len(sections) == 3:
                break  # The fourth section applies only to text.
            sections.append([])
        else:
            sections[-1].append(token)
    conditional = any(token.startswith(('[<', '[>', '[=')) for tokens in sections for token in tokens)
    return any(xlsx_code_section(tokens, key=key, negative=index == 1 and not conditional)
               for index, tokens in enumerate(sections))


def parse_xlsx(content, options, clock):
    parts = xlsx_parts(content, clock)
    try:
        book = load_workbook(BytesIO(content), data_only=False, keep_links=False)
        if options.sheet is None:
            return None, [], {'sheets': book.sheetnames, 'requires_sheet': True}
        if options.sheet not in book.sheetnames:
            raise refused('Selected worksheet is unavailable', sheet=options.sheet)
        sheet = book[options.sheet]
        check_limits(sheet.max_row, sheet.max_column, clock)
        rel_id = next(el.get(REL + 'id') for el in parts['xl/workbook.xml'].findall('.//' + SPREADSHEET + 'sheet')
                      if el.get('name') == sheet.title)
        target = next(el.get('Target') for el in parts['xl/_rels/workbook.xml.rels'] if el.get('Id') == rel_id)
        target = target[1:] if target.startswith('/') else posixpath.normpath('xl/' + target)
        source = parts[target]
        nodes = {el.get('r'): el for el in source.findall('.//' + SPREADSHEET + 'c')}
        if any(merged.max_row >= options.header_row for merged in sheet.merged_cells.ranges):
            raise refused('Merged cells cross selected data', sheet=sheet.title, row=options.header_row)
        if options.header_row > sheet.max_row:
            raise refused('Header row is beyond selected sheet', sheet=sheet.title, row=options.header_row)
        headers = list(sheet[options.header_row])
        while headers and headers[-1].value is None:
            headers.pop()
        names = [cell.value for cell in headers]
        check_names(names, row=options.header_row, sheet=sheet.title)
        if any(cell.data_type in ('f', 'e') for cell in headers):
            raise refused('Formula or error in header', row=options.header_row, sheet=sheet.title)

        def rows():
            for cells in sheet.iter_rows(min_row=options.header_row + 1):
                n = cells[0].row
                if not any(cell.value is not None for cell in cells):
                    continue
                if any(cell.value is not None for cell in cells[len(names):]):
                    raise refused('Data extends past the named columns', sheet=sheet.title, row=n)
                values = []
                for cell, name in zip(cells[:len(names)], names, strict=True):
                    value = cell.value
                    if cell.data_type in ('f', 'e'):
                        raise refused('Formula or error cell is unsupported', row=n, field=name, sheet=sheet.title)
                    native = nodes.get(cell.coordinate)
                    raw = native.findtext(SPREADSHEET + 'v') if native is not None else None
                    if value is None and cell.data_type == 'inlineStr':
                        value = ''
                    if type(value) in (int, float):
                        if raw is None:
                            raise refused('Numeric cell is missing its source value', row=n, field=name, sheet=sheet.title)
                        parsed = Decimal(raw)
                        if not parsed.is_finite() or len(parsed.normalize().as_tuple().digits) > 15:
                            raise refused('Excel numeric cells are limited to 15 significant digits', row=n, field=name, sheet=sheet.title)
                        if xlsx_code_format(cell.number_format, key=name in options.key_fields):
                            raise refused('Formatted numeric codes must be stored as text in Excel', row=n, field=name, sheet=sheet.title)
                        if type(value) is float or options.types.get(name) == 'decimal':
                            value = parsed
                    if isinstance(value, datetime):
                        if ((book.epoch == CALENDAR_WINDOWS_1900 and raw is not None and Decimal(raw) == 60)
                            or (raw is not None and Decimal(raw) != Decimal(raw).to_integral_value())
                            or value.time() != datetime.min.time()):
                            raise refused('Unsupported Excel date or time', row=n, field=name, sheet=sheet.title)
                        value = value.date()
                    values.append(value)
                yield n, values

        data, locations = typed_rows(names, rows(), options, clock, sheet=sheet.title)
        details = {'sheets': book.sheetnames, 'sheet': sheet.title, 'header_row': options.header_row,
                   'date_system': '1900' if book.epoch == CALENDAR_WINDOWS_1900 else '1904',
                   'hidden_rows_included': sum(sheet.row_dimensions[n].hidden is True for n in locations)}
        return data, locations, details
    except (KeyError, StopIteration, ValueError, OSError, InvalidOperation, IndexError, SyntaxError, InvalidFileException):
        raise refused('Invalid or unsupported worksheet', sheet=options.sheet) from None


def load_table(kind, content, options):
    if kind != 'xlsx' and (options.sheet is not None or options.header_row != 1):
        raise refused('Sheet and header selection apply to XLSX only')
    return {'xlsx': parse_xlsx, 'parquet': parse_parquet, 'jsonl': parse_jsonl}[kind](content, options, monotonic())


def validate_keys(data, options, locations, sheet=None):
    keys = options.key_fields
    if not keys or not set(keys).issubset(data.column_names) or len(set(keys)) != len(keys):
        raise refused('Select distinct existing key columns', sheet=sheet)
    for key in keys:
        if classify(data.schema.field(key).type) not in ('integer', 'string', 'date'):
            raise refused('Keys require an exact integer, text or date type', field=key, sheet=sheet)
    seen = {}
    for location, key in zip(locations, zip(*(data[name].to_pylist() for name in keys), strict=True), strict=True):
        for name, value in zip(keys, key, strict=True):
            if value is None or isinstance(value, str) and not value.strip():
                raise refused('Empty key', row=location, field=name, sheet=sheet)
        if key in seen:
            raise refused(f'Duplicate key also appears at row {seen[key]}', row=location, field=', '.join(keys), sheet=sheet)
        seen[key] = location
    by = options.partition_by
    if by is not None:
        if by not in keys or not pa.types.is_signed_integer(data.schema.field(by).type):
            raise refused('Annual partition requires an explicitly selected integer key', field=by)
        years = data[by].to_pylist()
        if len(set(years)) > 128 or any(not 1 <= year <= 9999 for year in years):
            raise refused('Invalid annual partition values or count', field=by)


def write_parquet(table):
    out = pa.BufferOutputStream()
    pq.write_table(table, out, compression='zstd', version='2.6', row_group_size=4096)
    return out.getvalue().to_pybytes()
