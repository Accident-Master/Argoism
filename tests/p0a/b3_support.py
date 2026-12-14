import json


def evidence(tmp_path, name, value):
    root = tmp_path / "b3-evidence"
    root.mkdir(exist_ok=True)
    (root / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
