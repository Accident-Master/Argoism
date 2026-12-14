"""Shared A0 script validation for Hub and portable compute Node."""
import ast

MODULES = {"csv", "json", "sys", "math", "statistics", "decimal", "collections"}
FUNCTIONS = {"int", "float", "str", "len", "sum", "list", "dict", "min", "max", "range", "enumerate", "abs",
             "round", "sorted", "zip", "print", "bool", "set", "tuple", "all", "any", "open"}
METHODS = {"argv", "get", "items", "keys", "values", "append", "strip", "split", "writerow", "writerows",
           "writeheader", "DictReader", "DictWriter", "reader", "writer", "dump", "dumps", "load", "loads",
           "sqrt", "mean", "median", "stdev", "Decimal", "Counter", "defaultdict"}


def unsafe():
    return ValueError("Script outside the P-Public profile")


def check_open(node):
    if not node.args or not isinstance(node.args[0], ast.Subscript):
        raise unsafe()
    value, index = node.args[0].value, node.args[0].slice
    if (not isinstance(value, ast.Attribute) or value.attr != "argv"
        or not isinstance(value.value, ast.Name) or value.value.id != "sys"
        or not isinstance(index, ast.Constant) or type(index.value) is not int or index.value < 1):
        raise unsafe()
    mode = node.args[1] if len(node.args) > 1 else ast.Constant(value="r")
    for arg in node.keywords:
        if arg.arg not in {"mode", "encoding", "newline"}:
            raise unsafe()
        if arg.arg == "mode":
            mode = arg.value
    if len(node.args) > 2 or not isinstance(mode, ast.Constant) or mode.value not in {"r", "rt", "w", "wt"}:
        raise unsafe()
    if (mode.value.startswith("w")) != (index.value == 2):
        raise unsafe()


def validate_script(source):
    try:
        tree = ast.parse(source)
    except SyntaxError:
        raise unsafe() from None
    permitted_sys = set()
    for call in ast.walk(tree):
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "open":
            check_open(call)
            permitted_sys.add(id(call.args[0].value.value))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            raise unsafe()
        if isinstance(node, ast.Import) and any(alias.name not in MODULES or alias.asname for alias in node.names):
            raise unsafe()
        if isinstance(node, ast.Name) and (node.id.startswith("_") or (node.id == "sys" and id(node) not in permitted_sys)):
            raise unsafe()
        if isinstance(node, ast.Attribute) and (node.attr not in METHODS or not isinstance(node.ctx, ast.Load)):
            raise unsafe()
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                if node.func.id not in FUNCTIONS:
                    raise unsafe()
            elif not isinstance(node.func, ast.Attribute):
                raise unsafe()
