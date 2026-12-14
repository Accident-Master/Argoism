from argoism.core import now
from support import call

PURPOSE = "Evidence demo"
COLUMNS = ["city_id", "year", "gdp"]

def selector(city=None, columns=None):
    return {"schema_version": 1, "type": "table", "columns": columns or COLUMNS,
            "key_filters": [{"field": "city_id", "operator": "eq", "value": city}] if city else [],
            "purpose": PURPOSE, "destination": "local", "limit": None}

def session(service, snapshot):
    return call(service, "/sessions", {"purpose": PURPOSE, "bindings": [
        {"dataset_id": snapshot["dataset_id"], "snapshot_id": snapshot["snapshot_id"]}]})

def delegation(service, session_id, scopes=None):
    expires = now(3600)
    reply = call(service, f"/sessions/{session_id}/delegations",
                 {"requested_scope": scopes or ["catalog", "data", "workspace", "run"], "expires_at": expires})
    return reply

def grant(service, active, snapshot, principal, details, capability="compute"):
    return call(service, "/grants", {"principal_id": principal, "session_id": active["session_id"],
                                    "snapshot_id": snapshot["snapshot_id"], "capability": capability,
                                    "selector": details, "purpose": PURPOSE, "destination": "local",
                                    "expires_at": now(1800)})["grant_id"]

def prepare_body(active, snapshot, grant_id, details):
    return {"session_id": active["session_id"], "grant_id": grant_id, "snapshot_id": snapshot["snapshot_id"],
            "selector": details, "mode": "exploration"}

def setup_delegate(service, original, city=None, scopes=None):
    active = session(service, original)
    issued = delegation(service, active["session_id"], scopes)
    details = selector(city)
    grant_id = grant(service, active, original, issued["principal_id"], details)
    return active, issued, prepare_body(active, original, grant_id, details)
