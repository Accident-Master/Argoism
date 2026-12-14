from alembic import op

revision = "0001_p0a"
down_revision = None

DDL = """
CREATE TABLE principals (
 id TEXT PRIMARY KEY, namespace_id TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('owner','delegate','service')),
 display_name TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('active','revoked')),
 owner_token_digest TEXT UNIQUE, space_config_json TEXT, created_at TEXT NOT NULL,
 CHECK((kind='owner' AND owner_token_digest IS NOT NULL) OR (kind<>'owner' AND owner_token_digest IS NULL))
);
CREATE UNIQUE INDEX one_personal_owner ON principals(kind) WHERE kind='owner';
CREATE TABLE research_sessions (
 id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES principals(id), purpose TEXT NOT NULL,
 exploration_execution_policy TEXT NOT NULL DEFAULT 'auto_run_trusted_a0'
 CHECK(exploration_execution_policy IN ('auto_run_trusted_a0','require_confirm_each_run')),
 state TEXT NOT NULL CHECK(state IN ('active','closed')), data_binding_revision INTEGER NOT NULL,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE delegations (
 id TEXT PRIMARY KEY, principal_id TEXT NOT NULL REFERENCES principals(id),
 delegator_id TEXT NOT NULL REFERENCES principals(id), session_id TEXT NOT NULL REFERENCES research_sessions(id),
 token_digest TEXT NOT NULL UNIQUE, scopes_json TEXT NOT NULL, valid_from TEXT NOT NULL, expires_at TEXT NOT NULL,
 revoked_at TEXT, created_at TEXT NOT NULL, CHECK(principal_id<>delegator_id), CHECK(valid_from<expires_at)
);
CREATE TABLE staged_uploads (
 file_token TEXT PRIMARY KEY, uploader_id TEXT NOT NULL REFERENCES principals(id),
 logical_filename TEXT NOT NULL, staged_path TEXT NOT NULL, sha256 TEXT NOT NULL, size_bytes INTEGER NOT NULL,
 access_tier TEXT NOT NULL CHECK(access_tier='A0'), synthetic INTEGER NOT NULL CHECK(synthetic IN (0,1)),
 expires_at TEXT NOT NULL, consumed_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE datasets (
 id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES principals(id), namespace_id TEXT NOT NULL,
 node_id TEXT NOT NULL, security_domain TEXT NOT NULL, name TEXT NOT NULL,
 asset_type TEXT NOT NULL CHECK(asset_type IN ('csv','dta','other')),
 data_layer TEXT NOT NULL CHECK(data_layer IN ('D0','D1','D2','D3')), access_tier TEXT NOT NULL CHECK(access_tier='A0'),
 synthetic INTEGER NOT NULL CHECK(synthetic IN (0,1)), grain TEXT NOT NULL, key_spec_json TEXT NOT NULL,
 lifecycle_state TEXT NOT NULL CHECK(lifecycle_state IN ('active','restricted','withdrawn')),
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE dataset_snapshots (
 id TEXT PRIMARY KEY, dataset_id TEXT NOT NULL REFERENCES datasets(id), version INTEGER NOT NULL CHECK(version>0),
 parent_id TEXT, manifest_hash TEXT NOT NULL, manifest_json TEXT NOT NULL, dictionary_hash TEXT NOT NULL,
 created_from_revision TEXT REFERENCES change_revisions(id), sealed_at TEXT NOT NULL, created_at TEXT NOT NULL,
 UNIQUE(dataset_id,version), UNIQUE(dataset_id,id),
 CHECK((version=1 AND parent_id IS NULL) OR (version>1 AND parent_id IS NOT NULL)),
 FOREIGN KEY(dataset_id,parent_id) REFERENCES dataset_snapshots(dataset_id,id)
);
CREATE TABLE dataset_heads (
 dataset_id TEXT PRIMARY KEY, snapshot_id TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 FOREIGN KEY(dataset_id,snapshot_id) REFERENCES dataset_snapshots(dataset_id,id)
);
CREATE TABLE storage_objects (
 id TEXT PRIMARY KEY, backend_type TEXT NOT NULL CHECK(backend_type IN ('dvc','local_object')),
 backend_ref TEXT NOT NULL, sha256 TEXT NOT NULL, size_bytes INTEGER NOT NULL CHECK(size_bytes>=0),
 security_domain TEXT NOT NULL, retention_domain TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('staged','sealed','missing')),
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(security_domain,retention_domain,sha256)
);
CREATE TABLE snapshot_files (
 snapshot_id TEXT NOT NULL REFERENCES dataset_snapshots(id), logical_path TEXT NOT NULL,
 file_role TEXT NOT NULL CHECK(file_role IN ('authority','query_copy','metadata')),
 object_id TEXT NOT NULL REFERENCES storage_objects(id), created_at TEXT NOT NULL,
 PRIMARY KEY(snapshot_id,logical_path)
);
CREATE TABLE catalog_search_index (
 id TEXT PRIMARY KEY, dataset_id TEXT NOT NULL, snapshot_id TEXT NOT NULL,
 variable_id TEXT NOT NULL, variable_name TEXT NOT NULL, aliases_json TEXT NOT NULL, unit TEXT,
 definition TEXT, dictionary_hash TEXT NOT NULL, access_tier TEXT NOT NULL CHECK(access_tier='A0'),
 synthetic INTEGER NOT NULL CHECK(synthetic IN (0,1)), created_at TEXT NOT NULL,
 UNIQUE(snapshot_id,variable_id), FOREIGN KEY(dataset_id,snapshot_id) REFERENCES dataset_snapshots(dataset_id,id)
);
CREATE TABLE session_bindings (
 id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES research_sessions(id),
 dataset_id TEXT NOT NULL, snapshot_id TEXT NOT NULL, binding_role TEXT NOT NULL CHECK(binding_role IN ('primary','reference')),
 revision INTEGER NOT NULL CHECK(revision>0), created_at TEXT NOT NULL, UNIQUE(session_id,dataset_id,revision),
 FOREIGN KEY(dataset_id,snapshot_id) REFERENCES dataset_snapshots(dataset_id,id)
);
CREATE TABLE data_grants (
 id TEXT PRIMARY KEY, principal_id TEXT NOT NULL REFERENCES principals(id), session_id TEXT NOT NULL REFERENCES research_sessions(id),
 snapshot_id TEXT NOT NULL REFERENCES dataset_snapshots(id), capability TEXT NOT NULL CHECK(capability IN ('discover','describe','download','compute')),
 selector_json TEXT NOT NULL, purpose TEXT NOT NULL, destination TEXT NOT NULL, policy_revision INTEGER NOT NULL,
 valid_from TEXT NOT NULL, expires_at TEXT NOT NULL, revoked_at TEXT, grant_origin TEXT NOT NULL
 CHECK(grant_origin IN ('owner_fast_path','explicit_grant')), created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL, CHECK(valid_from<expires_at)
);
CREATE TABLE change_revisions (
 id TEXT PRIMARY KEY, request_family_id TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>0),
 kind TEXT NOT NULL CHECK(kind IN ('patch','file','metadata_only','restore_candidate')),
 dataset_id TEXT NOT NULL, base_snapshot_id TEXT NOT NULL, candidate_manifest_hash TEXT,
 candidate_manifest_json TEXT, diff_ref TEXT, validation_ref TEXT, payload_json TEXT NOT NULL,
 creator_id TEXT NOT NULL REFERENCES principals(id), state TEXT NOT NULL
 CHECK(state IN ('draft','staged','validated','published','needs_rebase','rejected','failed','withdrawn')),
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(request_family_id,revision),
 FOREIGN KEY(dataset_id,base_snapshot_id) REFERENCES dataset_snapshots(dataset_id,id)
);
CREATE TABLE review_decisions (
 id TEXT PRIMARY KEY, change_revision_id TEXT NOT NULL UNIQUE REFERENCES change_revisions(id),
 reviewer_id TEXT NOT NULL REFERENCES principals(id), decision TEXT NOT NULL CHECK(decision IN ('approved','rejected')),
 bound_hash TEXT NOT NULL, base_snapshot_id TEXT NOT NULL REFERENCES dataset_snapshots(id), diff_hash TEXT NOT NULL,
 policy_revision INTEGER NOT NULL, approval_mode TEXT NOT NULL CHECK(approval_mode IN ('owner_confirm','reviewer_approve')),
 reason TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE workspaces (
 id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES research_sessions(id),
 owner_id TEXT NOT NULL REFERENCES principals(id), workspace_root TEXT NOT NULL, repo_ref TEXT NOT NULL,
 registered_checkpoint_id TEXT REFERENCES workspace_checkpoints(id), observed_head TEXT,
 reconcile_state TEXT NOT NULL CHECK(reconcile_state IN ('clean','manual_ahead','diverged','untracked_sensitive')),
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE workspace_checkpoints (
 id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL REFERENCES workspaces(id), commit_id TEXT NOT NULL,
 code_bundle_sha256 TEXT NOT NULL, code_bundle_ref TEXT NOT NULL, data_lock_hash TEXT NOT NULL,
 created_by TEXT NOT NULL REFERENCES principals(id), created_at TEXT NOT NULL
);
CREATE TABLE runs (
 id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES research_sessions(id),
 requester_id TEXT NOT NULL REFERENCES principals(id), checkpoint_id TEXT NOT NULL REFERENCES workspace_checkpoints(id),
 mode TEXT NOT NULL CHECK(mode IN ('exploration','formal')),
 state TEXT NOT NULL CHECK(state IN ('queued','awaiting_owner_confirmation','ready','running','succeeded','failed','cancelled','blocked')),
 spec_hash TEXT NOT NULL, spec_json TEXT NOT NULL, env_hash TEXT NOT NULL, input_manifest_hash TEXT NOT NULL,
 approval_ref TEXT, idempotency_key TEXT NOT NULL, request_hash TEXT NOT NULL,
 started_at TEXT, ended_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(requester_id,idempotency_key)
);
CREATE TABLE run_inputs (
 run_id TEXT NOT NULL REFERENCES runs(id), input_name TEXT NOT NULL,
 snapshot_id TEXT NOT NULL REFERENCES dataset_snapshots(id), grant_id TEXT NOT NULL REFERENCES data_grants(id),
 view_hash TEXT NOT NULL, dictionary_hash TEXT NOT NULL, canonical_binding_ref TEXT, created_at TEXT NOT NULL,
 PRIMARY KEY(run_id,input_name)
);
CREATE TABLE run_artifacts (
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), object_id TEXT NOT NULL REFERENCES storage_objects(id),
 artifact_type TEXT NOT NULL CHECK(artifact_type IN ('result_table','safe_log','diagnostic')), release_state TEXT NOT NULL
 CHECK(release_state IN ('internal','released','blocked')), created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE acceptance_receipts (
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL UNIQUE REFERENCES runs(id), receipt_hash TEXT NOT NULL,
 technical_status TEXT NOT NULL CHECK(technical_status IN ('passed','failed')),
 human_decision TEXT NOT NULL CHECK(human_decision IN ('accepted','rejected','pending')),
 synthetic INTEGER NOT NULL CHECK(synthetic IN (0,1)), source_refs_json TEXT NOT NULL,
 decided_by TEXT REFERENCES principals(id), decided_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE audit_events (
 id TEXT PRIMARY KEY, actor_id TEXT NOT NULL REFERENCES principals(id), delegator_id TEXT REFERENCES principals(id),
 event_type TEXT NOT NULL, target_ref TEXT NOT NULL, outcome TEXT NOT NULL, policy_revision INTEGER NOT NULL,
 operation_id TEXT NOT NULL, detail_safe_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE operation_journal (
 id TEXT PRIMARY KEY, actor_id TEXT NOT NULL REFERENCES principals(id), operation_type TEXT NOT NULL,
 idempotency_key TEXT NOT NULL, request_hash TEXT NOT NULL, state TEXT NOT NULL,
 stage TEXT NOT NULL, target_ref TEXT, result_ref TEXT, error_code TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 UNIQUE(actor_id,operation_type,idempotency_key)
);
CREATE INDEX snapshot_catalog ON catalog_search_index(dataset_id,snapshot_id);
CREATE INDEX grant_visibility ON data_grants(principal_id,session_id,snapshot_id,capability);
"""

def upgrade():
    pg = op.get_bind().dialect.name == "postgresql"
    ddl = DDL
    if pg:
        # SQLite accepts forward references. Install the two cyclic FKs after both tables exist.
        ddl = ddl.replace("created_from_revision TEXT REFERENCES change_revisions(id)", "created_from_revision TEXT")
        ddl = ddl.replace("registered_checkpoint_id TEXT REFERENCES workspace_checkpoints(id)", "registered_checkpoint_id TEXT")
    for statement in ddl.split(";"):
        if statement.strip():
            op.execute(statement)
    if pg:
        op.execute("ALTER TABLE dataset_snapshots ADD FOREIGN KEY(created_from_revision) REFERENCES change_revisions(id) DEFERRABLE")
        op.execute("ALTER TABLE workspaces ADD FOREIGN KEY(registered_checkpoint_id) REFERENCES workspace_checkpoints(id) DEFERRABLE")
        op.execute("""CREATE FUNCTION immutable() RETURNS trigger LANGUAGE plpgsql AS $$
                      BEGIN RAISE EXCEPTION 'immutable record'; END $$""")
        op.execute("""CREATE TRIGGER run_mode_immutable BEFORE UPDATE OF mode ON runs
                      FOR EACH ROW WHEN (NEW.mode<>OLD.mode) EXECUTE FUNCTION immutable()""")
        op.execute("""CREATE TRIGGER audit_immutable BEFORE UPDATE OR DELETE ON audit_events
                      FOR EACH ROW EXECUTE FUNCTION immutable()""")
        return
    op.execute("""
        CREATE TRIGGER run_mode_immutable BEFORE UPDATE OF mode ON runs
        WHEN NEW.mode<>OLD.mode BEGIN SELECT RAISE(ABORT, 'run mode is immutable'); END
    """)
    for verb in ("UPDATE", "DELETE"):
        op.execute(f"""
            CREATE TRIGGER audit_no_{verb.lower()} BEFORE {verb} ON audit_events
            BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END
        """)

def downgrade():
    raise RuntimeError("The initial ledger migration has no destructive downgrade")

