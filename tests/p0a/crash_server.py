"""Test launcher that holds the real publish transaction before commit."""
import json
import os
from pathlib import Path
import sys
from threading import Event

import uvicorn

from argoism.api import create_app
from argoism.storage import atomic_write


root, marker = map(Path, sys.argv[1:])


def barrier(event):
    atomic_write(marker, json.dumps({**event, "pid": os.getpid()}).encode("utf-8"))
    if not Event().wait(60):
        raise RuntimeError("Test did not terminate the server")


uvicorn.run(create_app(root, before_publish_commit=barrier), host="127.0.0.1", port=0,
            proxy_headers=False, access_log=False)
