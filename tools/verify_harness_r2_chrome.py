"""V2-R2: verify the preview UI against one disposable local A0; never approve."""
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import sys

import verify_harness as test


def chrome(root):
    from argoism import harness_plan

    repo = Path.cwd().resolve()
    assert Path(harness_plan.__file__).resolve() == repo / "argoism" / "harness_plan.py"
    subprocess.run(["node", "build.mjs"], cwd="frontend", check=True)
    with test.start(root, test.out / "preview.log", cwd=repo) as c:
        c.init()
        test.fixture(c, root.parent)
        assert test.get(c)["runs"] == [] and test.get(c, "assets") == []
        subprocess.run(
            ["node", "frontend/r2-preview.mjs"], check=True, timeout=100,
            env=dict(os.environ, V1_URL=c.base, V1_TOKEN=c.token, V1_OUT=str(test.out)),
        )
        runs, assets = test.get(c)["runs"], test.get(c, "assets")
        assert runs == [] and assets == []
        files = [Path(__file__).resolve(), repo / "frontend" / "r2-preview.mjs",
                 repo / "frontend" / "harness" / "Desk.jsx", repo / "frontend" / "dist" / "src.js",
                 repo / "frontend" / "dist" / "src.css"]
        test.save("preview-check", {
            "git": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
            "engine": test.code(), "fresh_a0": True, "runs": len(runs), "assets": len(assets),
            "sha256": {f.relative_to(repo).as_posix(): sha256(f.read_bytes()).hexdigest() for f in files},
        })


if __name__ == "__main__":
    if len(sys.argv) != 2 or not __debug__:
        raise SystemExit("Run from the repository: python tools/verify_harness_r2_chrome.py NEW_OUTPUT")
    for key in ("DEEPSEEK_API_KEY", "OPENAI_API_KEY", "CODEX_API_KEY", "ARGOISM_LOCAL_MODEL",
                "ARGOISM_DELEGATE_TOKEN", "ARGOISM_OWNER_TOKEN"):
        os.environ.pop(key, None)
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    os.environ["PYTHONPATH"] = str(Path.cwd())
    test.chrome = chrome
    sys.argv.append("chrome")
    test.main()
