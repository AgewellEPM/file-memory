use anyhow::{Context, Result, anyhow};
use chrono::Utc;
use list_contracts::{
    BridgeEvidenceSubmissionV1, BridgeSystemV1, ClaimV1, CreateJobRequest, EvidenceV1,
    JOB_EVENT_SCHEMA_V1, JOB_SCHEMA_V1, JobEventV1, JobStage, JobStatus, PermissionMode,
    QueryJobV1,
};
use rusqlite::{Connection, OptionalExtension, params};
use serde::Serialize;
use serde_json::{Value, json};
use std::{
    collections::HashSet,
    path::{Path, PathBuf},
    sync::{Arc, Mutex},
};
use uuid::Uuid;

#[derive(Clone)]
pub(crate) struct Database {
    path: PathBuf,
    // Keep one transaction-free connection alive for the process lifetime so
    // SQLite's WAL coordination files are not torn down and recreated by the
    // 350 ms worker poll loop. Request operations still use independent
    // connections and normal transaction boundaries.
    _wal_anchor: Arc<Mutex<Connection>>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct AuditRecord {
    pub id: String,
    pub job_id: Option<String>,
    pub action: String,
    pub actor: String,
    pub details: Value,
    pub created_at: String,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct BridgeStatus {
    pub bridge_id: String,
    pub last_heartbeat_at: String,
    pub systems_observed: u64,
    pub version: String,
    pub authenticated: bool,
}

impl Database {
    pub fn open(path: &Path) -> Result<Self> {
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent)
                .with_context(|| format!("create {}", parent.display()))?;
        }
        let connection = open_connection(path)?;
        connection.execute_batch(
            r#"
            PRAGMA journal_mode = WAL;
            PRAGMA foreign_keys = ON;
            PRAGMA busy_timeout = 5000;

            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY,
                payload TEXT NOT NULL,
                status TEXT NOT NULL,
                stage TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_jobs_status_created
                ON jobs(status, created_at);

            CREATE TABLE IF NOT EXISTS job_events (
                id TEXT PRIMARY KEY,
                job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                sequence INTEGER NOT NULL,
                payload TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(job_id, sequence)
            );

            CREATE TABLE IF NOT EXISTS evidence (
                id TEXT PRIMARY KEY,
                job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                position INTEGER NOT NULL DEFAULT 0,
                payload TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_evidence_job ON evidence(job_id);

            CREATE TABLE IF NOT EXISTS claims (
                id TEXT PRIMARY KEY,
                job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                position INTEGER NOT NULL DEFAULT 0,
                payload TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_claims_job ON claims(job_id, position);

            CREATE TABLE IF NOT EXISTS audit_events (
                id TEXT PRIMARY KEY,
                job_id TEXT,
                action TEXT NOT NULL,
                actor TEXT NOT NULL,
                details TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_audit_job_created
                ON audit_events(job_id, created_at);

            CREATE TABLE IF NOT EXISTS systems (
                id TEXT PRIMARY KEY,
                payload TEXT NOT NULL,
                state TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_systems_state_updated
                ON systems(state, updated_at);

            CREATE TABLE IF NOT EXISTS bridge_evidence (
                id TEXT PRIMARY KEY,
                system_id TEXT NOT NULL REFERENCES systems(id),
                content_hash TEXT NOT NULL,
                payload TEXT NOT NULL,
                bridge_id TEXT NOT NULL,
                ingested_at TEXT NOT NULL,
                UNIQUE(system_id, content_hash)
            );
            CREATE INDEX IF NOT EXISTS idx_bridge_evidence_system
                ON bridge_evidence(system_id, ingested_at);

            CREATE TRIGGER IF NOT EXISTS evidence_is_immutable_update
            BEFORE UPDATE ON evidence BEGIN SELECT RAISE(ABORT, 'evidence is immutable'); END;
            CREATE TRIGGER IF NOT EXISTS evidence_is_immutable_delete
            BEFORE DELETE ON evidence BEGIN SELECT RAISE(ABORT, 'evidence is immutable'); END;
            CREATE TRIGGER IF NOT EXISTS claims_are_immutable_update
            BEFORE UPDATE ON claims BEGIN SELECT RAISE(ABORT, 'claims are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS claims_are_immutable_delete
            BEFORE DELETE ON claims BEGIN SELECT RAISE(ABORT, 'claims are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS audit_is_append_only_update
            BEFORE UPDATE ON audit_events BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
            CREATE TRIGGER IF NOT EXISTS audit_is_append_only_delete
            BEFORE DELETE ON audit_events BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
            CREATE TRIGGER IF NOT EXISTS bridge_evidence_is_immutable_update
            BEFORE UPDATE ON bridge_evidence BEGIN SELECT RAISE(ABORT, 'bridge evidence is immutable'); END;
            CREATE TRIGGER IF NOT EXISTS bridge_evidence_is_immutable_delete
            BEFORE DELETE ON bridge_evidence BEGIN SELECT RAISE(ABORT, 'bridge evidence is immutable'); END;
            "#,
        )?;
        let evidence_columns = connection
            .prepare("PRAGMA table_info(evidence)")?
            .query_map([], |row| row.get::<_, String>(1))?
            .collect::<rusqlite::Result<HashSet<_>>>()?;
        if !evidence_columns.contains("position") {
            connection.execute(
                "ALTER TABLE evidence ADD COLUMN position INTEGER NOT NULL DEFAULT 0",
                [],
            )?;
        }
        let database = Self {
            path: path.to_owned(),
            _wal_anchor: Arc::new(Mutex::new(connection)),
        };
        database.recover_interrupted_jobs()?;
        Ok(database)
    }

    fn connection(&self) -> Result<Connection> {
        open_connection(&self.path)
    }

    fn recover_interrupted_jobs(&self) -> Result<()> {
        let mut connection = self.connection()?;
        let payloads = {
            let mut statement =
                connection.prepare("SELECT payload FROM jobs WHERE status='running'")?;
            statement
                .query_map([], |row| row.get::<_, String>(0))?
                .collect::<rusqlite::Result<Vec<_>>>()?
        };
        if payloads.is_empty() {
            return Ok(());
        }
        let transaction = connection.transaction()?;
        for payload in payloads {
            let mut job: QueryJobV1 = serde_json::from_str(&payload)?;
            job.status = JobStatus::Queued;
            job.current_stage = JobStage::Queued;
            job.updated_at = Utc::now();
            job.warnings.push(
                "Recovered after LIST Core restarted; no source write was in progress.".to_owned(),
            );
            update_job_tx(&transaction, &job)?;
            insert_event_tx(
                &transaction,
                &job.id,
                JobStage::Queued,
                "Recovered interrupted job after service restart",
                json!({"recovered": true}),
            )?;
            insert_audit_tx(
                &transaction,
                Some(&job.id),
                "job.recovered",
                "list-core",
                json!({"previousStatus": "running"}),
            )?;
        }
        transaction.commit()?;
        Ok(())
    }

    pub fn create_job(&self, request: CreateJobRequest) -> Result<QueryJobV1> {
        request.validate()?;
        if request.permission_policy.mode != PermissionMode::Observe {
            return Err(anyhow!("list-core v1 only accepts observe jobs"));
        }
        let now = Utc::now();
        let job = QueryJobV1 {
            schema_version: JOB_SCHEMA_V1.to_owned(),
            id: format!("job-{}", Uuid::new_v4()),
            organization_id: request.organization_id,
            question: request.question.trim().to_owned(),
            status: JobStatus::Queued,
            current_stage: JobStage::Queued,
            time_range: request.time_range,
            project_ids: request.project_ids,
            person_ids: request.person_ids,
            system_ids: request.system_ids,
            permission_policy: request.permission_policy,
            created_at: now,
            updated_at: now,
            sources_consulted: 0,
            records_examined: 0,
            warnings: Vec::new(),
            answer: None,
            evidence_ids: Vec::new(),
        };
        job.validate()?;
        let payload = serde_json::to_string(&job)?;
        let mut connection = self.connection()?;
        let transaction = connection.transaction()?;
        transaction.execute(
            "INSERT INTO jobs(id,payload,status,stage,created_at,updated_at) VALUES(?,?,?,?,?,?)",
            params![
                job.id,
                payload,
                "queued",
                "queued",
                now.to_rfc3339(),
                now.to_rfc3339()
            ],
        )?;
        insert_event_tx(
            &transaction,
            &job.id,
            JobStage::Queued,
            "Question queued",
            json!({}),
        )?;
        insert_audit_tx(
            &transaction,
            Some(&job.id),
            "job.created",
            "local-user",
            json!({"permissionPolicy": job.permission_policy}),
        )?;
        transaction.commit()?;
        Ok(job)
    }

    pub fn list_jobs(&self, limit: usize) -> Result<Vec<QueryJobV1>> {
        let connection = self.connection()?;
        let mut statement = connection
            .prepare("SELECT payload FROM jobs ORDER BY datetime(created_at) DESC LIMIT ?")?;
        let rows = statement.query_map([limit.min(250) as i64], |row| row.get::<_, String>(0))?;
        deserialize_rows(rows)
    }

    pub fn get_job(&self, id: &str) -> Result<Option<QueryJobV1>> {
        let connection = self.connection()?;
        let payload = connection
            .query_row("SELECT payload FROM jobs WHERE id=?", [id], |row| {
                row.get::<_, String>(0)
            })
            .optional()?;
        payload
            .map(|value| Ok(serde_json::from_str(&value)?))
            .transpose()
    }

    pub fn list_events(&self, job_id: &str) -> Result<Vec<JobEventV1>> {
        let connection = self.connection()?;
        let mut statement = connection
            .prepare("SELECT payload FROM job_events WHERE job_id=? ORDER BY sequence ASC")?;
        let rows = statement.query_map([job_id], |row| row.get::<_, String>(0))?;
        deserialize_rows(rows)
    }

    pub fn list_evidence(&self, job_id: &str) -> Result<Vec<EvidenceV1>> {
        let connection = self.connection()?;
        let mut statement = connection
            .prepare("SELECT payload FROM evidence WHERE job_id=? ORDER BY position ASC")?;
        let rows = statement.query_map([job_id], |row| row.get::<_, String>(0))?;
        deserialize_rows(rows)
    }

    pub fn list_claims(&self, job_id: &str) -> Result<Vec<ClaimV1>> {
        let connection = self.connection()?;
        let mut statement = connection
            .prepare("SELECT payload FROM claims WHERE job_id=? ORDER BY position ASC")?;
        let rows = statement.query_map([job_id], |row| row.get::<_, String>(0))?;
        deserialize_rows(rows)
    }

    pub fn get_evidence(&self, id: &str) -> Result<Option<EvidenceV1>> {
        let connection = self.connection()?;
        let payload = connection
            .query_row("SELECT payload FROM evidence WHERE id=?", [id], |row| {
                row.get::<_, String>(0)
            })
            .optional()?;
        payload
            .map(|value| Ok(serde_json::from_str(&value)?))
            .transpose()
    }

    pub fn list_audit(&self, job_id: Option<&str>, limit: usize) -> Result<Vec<AuditRecord>> {
        let connection = self.connection()?;
        let sql = if job_id.is_some() {
            "SELECT id,job_id,action,actor,details,created_at FROM audit_events WHERE job_id=? ORDER BY datetime(created_at) DESC LIMIT ?"
        } else {
            "SELECT id,job_id,action,actor,details,created_at FROM audit_events WHERE ? IS NULL ORDER BY datetime(created_at) DESC LIMIT ?"
        };
        let mut statement = connection.prepare(sql)?;
        let rows = statement.query_map(params![job_id, limit.min(500) as i64], |row| {
            let raw_details: String = row.get(4)?;
            Ok(AuditRecord {
                id: row.get(0)?,
                job_id: row.get(1)?,
                action: row.get(2)?,
                actor: row.get(3)?,
                details: serde_json::from_str(&raw_details)
                    .unwrap_or_else(|_| json!({"raw": raw_details})),
                created_at: row.get(5)?,
            })
        })?;
        rows.collect::<rusqlite::Result<Vec<_>>>()
            .map_err(Into::into)
    }

    pub fn append_audit(
        &self,
        job_id: Option<&str>,
        action: &str,
        actor: &str,
        details: Value,
    ) -> Result<()> {
        let mut connection = self.connection()?;
        let transaction = connection.transaction()?;
        insert_audit_tx(&transaction, job_id, action, actor, details)?;
        transaction.commit()?;
        Ok(())
    }

    pub fn latest_bridge_status(&self) -> Result<Option<BridgeStatus>> {
        let connection = self.connection()?;
        let row = connection
            .query_row(
                "SELECT actor,details,created_at FROM audit_events WHERE action='bridge.heartbeat' ORDER BY datetime(created_at) DESC LIMIT 1",
                [],
                |row| {
                    Ok((
                        row.get::<_, String>(0)?,
                        row.get::<_, String>(1)?,
                        row.get::<_, String>(2)?,
                    ))
                },
            )
            .optional()?;
        let Some((bridge_id, raw_details, created_at)) = row else {
            return Ok(None);
        };
        let details: Value = serde_json::from_str(&raw_details).unwrap_or_default();
        Ok(Some(BridgeStatus {
            bridge_id,
            last_heartbeat_at: created_at,
            systems_observed: details["systemsObserved"].as_u64().unwrap_or(0),
            version: details["version"].as_str().unwrap_or("unknown").to_owned(),
            authenticated: details["authenticated"].as_bool().unwrap_or(false),
        }))
    }

    pub fn create_system(&self, system: &BridgeSystemV1) -> Result<BridgeSystemV1> {
        system.validate()?;
        let mut connection = self.connection()?;
        let transaction = connection.transaction()?;
        transaction.execute(
            "INSERT INTO systems(id,payload,state,updated_at) VALUES(?,?,?,?)",
            params![
                system.id,
                serde_json::to_string(system)?,
                serde_json::to_value(&system.state)?
                    .as_str()
                    .unwrap_or("discovered"),
                system.last_observed_at.to_rfc3339()
            ],
        )?;
        insert_audit_tx(
            &transaction,
            None,
            "system.discovered",
            "local-user",
            json!({
                "systemId": system.id,
                "networkId": system.network_id,
                "machineId": system.machine_id,
                "state": system.state,
            }),
        )?;
        transaction.commit()?;
        Ok(system.clone())
    }

    pub fn import_system(&self, system: &BridgeSystemV1, actor: &str) -> Result<BridgeSystemV1> {
        system.validate()?;
        let mut connection = self.connection()?;
        let transaction = connection.transaction()?;
        let changed = transaction.execute(
            "INSERT OR IGNORE INTO systems(id,payload,state,updated_at) VALUES(?,?,?,?)",
            params![
                system.id,
                serde_json::to_string(system)?,
                serde_json::to_value(&system.state)?
                    .as_str()
                    .unwrap_or("identified"),
                system.last_observed_at.to_rfc3339()
            ],
        )?;
        if changed == 1 {
            insert_audit_tx(
                &transaction,
                None,
                "system.imported",
                actor,
                json!({
                    "systemId": system.id,
                    "networkId": system.network_id,
                    "machineId": system.machine_id,
                    "sourceMutated": false,
                }),
            )?;
        }
        transaction.commit()?;
        self.get_system(&system.id)?
            .ok_or_else(|| anyhow!("imported system not found"))
    }

    pub fn list_systems(&self) -> Result<Vec<BridgeSystemV1>> {
        let connection = self.connection()?;
        let mut statement =
            connection.prepare("SELECT payload FROM systems ORDER BY datetime(updated_at) DESC")?;
        let rows = statement.query_map([], |row| row.get::<_, String>(0))?;
        deserialize_rows(rows)
    }

    pub fn get_system(&self, id: &str) -> Result<Option<BridgeSystemV1>> {
        let connection = self.connection()?;
        let payload = connection
            .query_row("SELECT payload FROM systems WHERE id=?", [id], |row| {
                row.get::<_, String>(0)
            })
            .optional()?;
        payload
            .map(|value| Ok(serde_json::from_str(&value)?))
            .transpose()
    }

    pub fn save_system_transition(
        &self,
        system: &BridgeSystemV1,
        action: &str,
        actor: &str,
        details: Value,
    ) -> Result<BridgeSystemV1> {
        system.validate()?;
        let mut connection = self.connection()?;
        let transaction = connection.transaction()?;
        let changed = transaction.execute(
            "UPDATE systems SET payload=?,state=?,updated_at=? WHERE id=?",
            params![
                serde_json::to_string(system)?,
                serde_json::to_value(&system.state)?
                    .as_str()
                    .unwrap_or("offline"),
                system.last_observed_at.to_rfc3339(),
                system.id,
            ],
        )?;
        if changed != 1 {
            return Err(anyhow!("system not found"));
        }
        insert_audit_tx(
            &transaction,
            None,
            action,
            actor,
            json!({
                "systemId": system.id,
                "state": system.state,
                "readOnlyStatus": system.read_only_status,
                "details": details,
            }),
        )?;
        transaction.commit()?;
        Ok(system.clone())
    }

    pub fn ingest_bridge_evidence(&self, submission: &BridgeEvidenceSubmissionV1) -> Result<bool> {
        submission.validate()?;
        let content_hash = submission
            .evidence
            .content_hash
            .as_deref()
            .ok_or_else(|| anyhow!("bridge evidence content hash is required"))?;
        let mut connection = self.connection()?;
        let transaction = connection.transaction()?;
        let changed = transaction.execute(
            "INSERT OR IGNORE INTO bridge_evidence(id,system_id,content_hash,payload,bridge_id,ingested_at) VALUES(?,?,?,?,?,?)",
            params![
                submission.evidence.id,
                submission.system_id,
                content_hash,
                serde_json::to_string(&submission.evidence)?,
                submission.bridge_id,
                Utc::now().to_rfc3339(),
            ],
        )?;
        insert_audit_tx(
            &transaction,
            None,
            if changed == 1 {
                "bridge.evidence-ingested"
            } else {
                "bridge.evidence-duplicate"
            },
            &submission.bridge_id,
            json!({
                "systemId": submission.system_id,
                "evidenceId": submission.evidence.id,
                "contentHash": content_hash,
                "readOnlyStatus": submission.evidence.read_only_status,
                "sourceWriteOccurred": false,
                "authenticated": true,
            }),
        )?;
        transaction.commit()?;
        Ok(changed == 1)
    }

    pub fn list_bridge_evidence(&self, system_ids: &[String]) -> Result<Vec<EvidenceV1>> {
        let connection = self.connection()?;
        let mut statement = connection.prepare(
            "SELECT system_id,payload FROM bridge_evidence ORDER BY datetime(ingested_at) DESC LIMIT 1000",
        )?;
        let rows = statement.query_map([], |row| {
            Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))
        })?;
        let selected = system_ids.iter().collect::<HashSet<_>>();
        let mut evidence = Vec::new();
        for row in rows {
            let (system_id, payload) = row?;
            if !selected.is_empty() && !selected.contains(&system_id) {
                continue;
            }
            evidence.push(serde_json::from_str(&payload)?);
        }
        Ok(evidence)
    }

    pub fn transition_control(&self, id: &str, action: &str) -> Result<QueryJobV1> {
        let mut job = self.get_job(id)?.ok_or_else(|| anyhow!("job not found"))?;
        match action {
            "pause" if matches!(job.status, JobStatus::Queued | JobStatus::Running) => {
                job.status = JobStatus::Paused;
                job.current_stage = JobStage::Paused;
            }
            "resume" if job.status == JobStatus::Paused => {
                job.status = JobStatus::Queued;
                job.current_stage = JobStage::Queued;
            }
            "cancel" if !job.status.is_terminal() => {
                job.status = JobStatus::Cancelled;
                job.current_stage = JobStage::Cancelled;
            }
            _ => {
                return Err(anyhow!(
                    "invalid transition: {action} from {:?}",
                    job.status
                ));
            }
        }
        let stage = job.current_stage.clone();
        let status = job.status.clone();
        self.save_job_with_event(
            &mut job,
            stage,
            &format!("Job {action}d"),
            json!({"control": action}),
            Some((format!("job.{action}"), json!({"status": status}))),
        )?;
        Ok(job)
    }

    pub fn claim_next_job(&self) -> Result<Option<QueryJobV1>> {
        let mut connection = self.connection()?;
        let queued = connection.query_row(
            "SELECT EXISTS(SELECT 1 FROM jobs WHERE status='queued' LIMIT 1)",
            [],
            |row| row.get::<_, bool>(0),
        )?;
        if !queued {
            return Ok(None);
        }
        let transaction =
            connection.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
        let payload = transaction
            .query_row(
                "SELECT payload FROM jobs WHERE status='queued' ORDER BY datetime(created_at) LIMIT 1",
                [],
                |row| row.get::<_, String>(0),
            )
            .optional()?;
        let Some(payload) = payload else {
            transaction.commit()?;
            return Ok(None);
        };
        let mut job: QueryJobV1 = serde_json::from_str(&payload)?;
        job.status = JobStatus::Running;
        job.current_stage = JobStage::DiscoveringSources;
        job.updated_at = Utc::now();
        transaction.execute(
            "UPDATE jobs SET payload=?,status='running',stage='discovering-sources',updated_at=? WHERE id=? AND status='queued'",
            params![serde_json::to_string(&job)?, job.updated_at.to_rfc3339(), job.id],
        )?;
        if transaction.changes() == 0 {
            transaction.rollback()?;
            return Ok(None);
        }
        insert_event_tx(
            &transaction,
            &job.id,
            JobStage::DiscoveringSources,
            "Discovering authorized sources",
            json!({}),
        )?;
        transaction.commit()?;
        Ok(Some(job))
    }

    pub fn save_stage(&self, job: &mut QueryJobV1, stage: JobStage, message: &str) -> Result<()> {
        job.current_stage = stage.clone();
        self.save_job_with_event(job, stage, message, json!({}), None)
    }

    pub fn complete_job(
        &self,
        job: &mut QueryJobV1,
        evidence: &[EvidenceV1],
        claims: &[ClaimV1],
        answer: String,
        records_examined: u64,
        warnings: Vec<String>,
    ) -> Result<()> {
        for item in evidence {
            item.validate()?;
        }
        let valid_evidence_ids = evidence
            .iter()
            .map(|item| item.id.as_str())
            .collect::<HashSet<_>>();
        for claim in claims {
            claim.validate()?;
            if claim.job_id != job.id {
                return Err(anyhow!("claim belongs to a different job"));
            }
            if claim
                .evidence_ids
                .iter()
                .any(|id| !valid_evidence_ids.contains(id.as_str()))
            {
                return Err(anyhow!("claim references evidence outside its job"));
            }
        }
        job.answer = Some(answer);
        job.records_examined = records_examined;
        job.sources_consulted = evidence
            .iter()
            .map(|item| item.source_system.as_str())
            .collect::<HashSet<_>>()
            .len() as u64;
        job.evidence_ids = evidence.iter().map(|item| item.id.clone()).collect();
        job.warnings = warnings;
        job.status = if job.warnings.is_empty() {
            JobStatus::Complete
        } else {
            JobStatus::CompleteWithWarnings
        };
        job.current_stage = JobStage::Complete;
        job.updated_at = Utc::now();

        let mut connection = self.connection()?;
        let transaction = connection.transaction()?;
        for (position, item) in evidence.iter().enumerate() {
            transaction.execute(
                "INSERT INTO evidence(id,job_id,position,payload,created_at) VALUES(?,?,?,?,?)",
                params![
                    item.id,
                    job.id,
                    position as i64,
                    serde_json::to_string(item)?,
                    Utc::now().to_rfc3339()
                ],
            )?;
        }
        for (position, claim) in claims.iter().enumerate() {
            transaction.execute(
                "INSERT INTO claims(id,job_id,position,payload,created_at) VALUES(?,?,?,?,?)",
                params![
                    claim.id,
                    job.id,
                    position as i64,
                    serde_json::to_string(claim)?,
                    claim.created_at.to_rfc3339()
                ],
            )?;
        }
        update_job_tx(&transaction, job)?;
        insert_event_tx(
            &transaction,
            &job.id,
            JobStage::Complete,
            "Analysis complete",
            json!({
                "evidenceItems": evidence.len(),
                "claims": claims.len(),
                "recordsExamined": records_examined
            }),
        )?;
        insert_audit_tx(
            &transaction,
            Some(&job.id),
            "readonly.receipt",
            "list-core",
            json!({
                "readOnlyVerified": evidence.iter().all(|item| item.read_only_status == list_contracts::ReadOnlyStatus::Verified),
                "isolatedCopies": evidence.iter().filter(|item| item.read_only_status == list_contracts::ReadOnlyStatus::IsolatedCopy).count(),
                "sourceRecordsModified": 0,
                "recordsExamined": records_examined,
                "evidenceItems": evidence.len(),
                "claims": claims.len(),
                "systemsConsulted": job.sources_consulted,
            }),
        )?;
        transaction.commit()?;
        Ok(())
    }

    pub fn fail_job(&self, job: &mut QueryJobV1, reason: &str) -> Result<()> {
        job.status = JobStatus::Failed;
        job.current_stage = JobStage::Failed;
        job.warnings.push(reason.to_owned());
        let stage = job.current_stage.clone();
        self.save_job_with_event(
            job,
            stage,
            "Job failed",
            json!({"reason": reason}),
            Some(("job.failed".to_owned(), json!({"reason": reason}))),
        )
    }

    fn save_job_with_event(
        &self,
        job: &mut QueryJobV1,
        stage: JobStage,
        message: &str,
        metadata: Value,
        audit: Option<(String, Value)>,
    ) -> Result<()> {
        job.updated_at = Utc::now();
        let mut connection = self.connection()?;
        let transaction = connection.transaction()?;
        update_job_tx(&transaction, job)?;
        insert_event_tx(&transaction, &job.id, stage, message, metadata)?;
        if let Some((action, details)) = audit {
            insert_audit_tx(&transaction, Some(&job.id), &action, "list-core", details)?;
        }
        transaction.commit()?;
        Ok(())
    }
}

fn open_connection(path: &Path) -> Result<Connection> {
    let connection = Connection::open(path)?;
    connection.busy_timeout(std::time::Duration::from_secs(5))?;
    connection.execute_batch("PRAGMA foreign_keys = ON;")?;
    Ok(connection)
}

fn deserialize_rows<T>(
    rows: rusqlite::MappedRows<'_, impl FnMut(&rusqlite::Row<'_>) -> rusqlite::Result<String>>,
) -> Result<Vec<T>>
where
    T: serde::de::DeserializeOwned,
{
    rows.map(|row| {
        let payload = row?;
        serde_json::from_str(&payload).map_err(|error| anyhow!(error))
    })
    .collect()
}

fn update_job_tx(transaction: &rusqlite::Transaction<'_>, job: &QueryJobV1) -> Result<()> {
    transaction.execute(
        "UPDATE jobs SET payload=?,status=?,stage=?,updated_at=? WHERE id=?",
        params![
            serde_json::to_string(job)?,
            serde_json::to_value(&job.status)?
                .as_str()
                .unwrap_or("failed"),
            serde_json::to_value(&job.current_stage)?
                .as_str()
                .unwrap_or("failed"),
            job.updated_at.to_rfc3339(),
            job.id,
        ],
    )?;
    Ok(())
}

fn insert_event_tx(
    transaction: &rusqlite::Transaction<'_>,
    job_id: &str,
    stage: JobStage,
    message: &str,
    metadata: Value,
) -> Result<()> {
    let sequence: u64 = transaction.query_row(
        "SELECT COALESCE(MAX(sequence), 0) + 1 FROM job_events WHERE job_id=?",
        [job_id],
        |row| row.get(0),
    )?;
    let event = JobEventV1 {
        schema_version: JOB_EVENT_SCHEMA_V1.to_owned(),
        id: format!("event-{}", Uuid::new_v4()),
        job_id: job_id.to_owned(),
        sequence,
        stage: serde_json::to_value(stage)?
            .as_str()
            .unwrap_or("unknown")
            .to_owned(),
        message: message.to_owned(),
        created_at: Utc::now(),
        metadata,
    };
    transaction.execute(
        "INSERT INTO job_events(id,job_id,sequence,payload,created_at) VALUES(?,?,?,?,?)",
        params![
            event.id,
            job_id,
            sequence,
            serde_json::to_string(&event)?,
            event.created_at.to_rfc3339()
        ],
    )?;
    Ok(())
}

fn insert_audit_tx(
    transaction: &rusqlite::Transaction<'_>,
    job_id: Option<&str>,
    action: &str,
    actor: &str,
    details: Value,
) -> Result<()> {
    transaction.execute(
        "INSERT INTO audit_events(id,job_id,action,actor,details,created_at) VALUES(?,?,?,?,?,?)",
        params![
            format!("audit-{}", Uuid::new_v4()),
            job_id,
            action,
            actor,
            serde_json::to_string(&details)?,
            Utc::now().to_rfc3339(),
        ],
    )?;
    Ok(())
}
