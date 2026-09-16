//! Versioned runtime types for LIST's public service contracts.
//!
//! Wire types use camelCase because they are shared with Tauri, browser, and
//! bridge clients. Domain validation is deliberately stricter than Serde:
//! deserializing a payload is not permission to execute it.

use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::BTreeMap;
use thiserror::Error;

pub const EVENT_SCHEMA_V1: &str = "list.event.v1";
pub const EVIDENCE_SCHEMA_V1: &str = "list.evidence.v1";
pub const CLAIM_SCHEMA_V1: &str = "list.claim.v1";
pub const BRIDGE_SYSTEM_SCHEMA_V1: &str = "list.bridge-system.v1";
pub const BRIDGE_HEARTBEAT_SCHEMA_V1: &str = "list.bridge-heartbeat.v1";
pub const READONLY_RECEIPT_SCHEMA_V1: &str = "list.readonly-receipt.v1";
pub const BRIDGE_EVIDENCE_SUBMISSION_SCHEMA_V1: &str = "list.bridge-evidence-submission.v1";
pub const JOB_SCHEMA_V1: &str = "list.job.v1";
pub const JOB_EVENT_SCHEMA_V1: &str = "list.job-event.v1";
pub const SEARCH_RESPONSE_SCHEMA_V1: &str = "list.search-response.v1";
pub const FILE_PREVIEW_SCHEMA_V1: &str = "list.file-preview.v1";
pub const DAY_INDEX_SCHEMA_V1: &str = "list.day-index.v1";
pub const DAY_SUMMARY_SCHEMA_V1: &str = "list.day-summary.v1";

#[derive(Debug, Error, PartialEq, Eq)]
pub enum ContractError {
    #[error("unsupported schema version: {0}")]
    UnsupportedSchema(String),
    #[error("read-only verified evidence cannot report a write")]
    ReadOnlyWriteConflict,
    #[error("observe mode must deny unknown operations and require a read-only receipt")]
    UnsafeObservePolicy,
    #[error("required text field is empty: {0}")]
    EmptyField(&'static str),
    #[error("unsafe bridge system state: {0}")]
    UnsafeBridgeState(String),
    #[error("confidence must be between 0 and 1")]
    InvalidConfidence,
    #[error("search limit must be between 1 and 200")]
    InvalidSearchLimit,
    #[error("read-only search cannot report source writes")]
    SearchReportedWrite,
    #[error("file preview cannot report source writes")]
    PreviewReportedWrite,
    #[error("file preview exceeds its declared character bound")]
    InvalidPreviewLength,
    #[error("day evidence cannot report source writes")]
    DayReportedWrite,
    #[error("day metric relationship is invalid: {0}")]
    InvalidDayMetric(&'static str),
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "kebab-case")]
pub enum ReadOnlyStatus {
    Verified,
    IsolatedCopy,
    Unverified,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "kebab-case")]
pub enum PermissionMode {
    Observe,
    IsolatedLab,
    Operate,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "kebab-case")]
pub enum BridgeSystemState {
    Discovered,
    Identified,
    AwaitingAuthorization,
    Authorized,
    ReadOnlyVerified,
    AvailableForExtraction,
    Mapping,
    Isolated,
    Offline,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "kebab-case")]
pub enum BridgeCapability {
    Observe,
    Extract,
    Operate,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct BridgeSystemV1 {
    pub schema_version: String,
    pub id: String,
    pub organization_id: String,
    pub network_id: String,
    pub machine_id: String,
    pub display_name: String,
    pub operating_system: Option<String>,
    #[serde(default)]
    pub applications: Vec<String>,
    pub state: BridgeSystemState,
    pub read_only_status: ReadOnlyStatus,
    #[serde(default)]
    pub capabilities: Vec<BridgeCapability>,
    pub last_observed_at: DateTime<Utc>,
    #[serde(default)]
    pub blockers: Vec<String>,
    #[serde(default)]
    pub contract_versions: Vec<String>,
    pub bridge_id: Option<String>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct BridgeHeartbeatV1 {
    pub schema_version: String,
    pub bridge_id: String,
    pub organization_id: String,
    pub version: String,
    pub sent_at: DateTime<Utc>,
    pub nonce: String,
    pub systems_observed: u64,
    pub signature: String,
}

impl BridgeHeartbeatV1 {
    pub fn signing_payload(&self) -> String {
        format!(
            "{}\n{}\n{}\n{}\n{}\n{}\n{}",
            self.schema_version,
            self.bridge_id,
            self.organization_id,
            self.version,
            self.sent_at.to_rfc3339(),
            self.nonce,
            self.systems_observed
        )
    }

    pub fn validate(&self) -> Result<(), ContractError> {
        require_schema(&self.schema_version, BRIDGE_HEARTBEAT_SCHEMA_V1)?;
        require_text(&self.bridge_id, "bridgeId")?;
        require_text(&self.organization_id, "organizationId")?;
        require_text(&self.version, "version")?;
        require_text(&self.nonce, "nonce")?;
        require_text(&self.signature, "signature")?;
        Ok(())
    }
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ReadOnlyReceiptV1 {
    pub schema_version: String,
    pub system_id: String,
    pub bridge_id: String,
    pub issued_at: DateTime<Utc>,
    pub nonce: String,
    pub source_state_before: String,
    pub source_state_after: String,
    pub bridge_write_gate: bool,
    pub deny_unknown_operations: bool,
    pub credential_mode: String,
    pub signature: String,
}

impl ReadOnlyReceiptV1 {
    pub fn signing_payload(&self) -> String {
        format!(
            "{}\n{}\n{}\n{}\n{}\n{}\n{}\n{}\n{}\n{}",
            self.schema_version,
            self.system_id,
            self.bridge_id,
            self.issued_at.to_rfc3339(),
            self.nonce,
            self.source_state_before,
            self.source_state_after,
            self.bridge_write_gate,
            self.deny_unknown_operations,
            self.credential_mode
        )
    }

    pub fn validate(&self) -> Result<(), ContractError> {
        require_schema(&self.schema_version, READONLY_RECEIPT_SCHEMA_V1)?;
        require_text(&self.system_id, "systemId")?;
        require_text(&self.bridge_id, "bridgeId")?;
        require_text(&self.nonce, "nonce")?;
        require_text(&self.source_state_before, "sourceStateBefore")?;
        require_text(&self.source_state_after, "sourceStateAfter")?;
        require_text(&self.credential_mode, "credentialMode")?;
        require_text(&self.signature, "signature")?;
        if !self.bridge_write_gate || !self.deny_unknown_operations {
            return Err(ContractError::UnsafeBridgeState(
                "receipt must assert write gate and deny unknown operations".to_owned(),
            ));
        }
        Ok(())
    }
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct BridgeEvidenceSubmissionV1 {
    pub schema_version: String,
    pub bridge_id: String,
    pub system_id: String,
    pub issued_at: DateTime<Utc>,
    pub nonce: String,
    pub evidence: EvidenceV1,
    pub signature: String,
}

impl BridgeEvidenceSubmissionV1 {
    pub fn canonical_evidence_json(&self) -> String {
        serde_json::to_string(&self.evidence)
            .expect("serializing a validated evidence contract cannot fail")
    }

    pub fn signing_payload_with_digest(&self, evidence_sha256: &str) -> String {
        format!(
            "{}\n{}\n{}\n{}\n{}\n{}",
            self.schema_version,
            self.bridge_id,
            self.system_id,
            self.issued_at.to_rfc3339(),
            self.nonce,
            evidence_sha256
        )
    }

    pub fn validate(&self) -> Result<(), ContractError> {
        require_schema(&self.schema_version, BRIDGE_EVIDENCE_SUBMISSION_SCHEMA_V1)?;
        require_text(&self.bridge_id, "bridgeId")?;
        require_text(&self.system_id, "systemId")?;
        require_text(&self.nonce, "nonce")?;
        require_text(&self.signature, "signature")?;
        self.evidence.validate()?;
        if self.evidence.write_occurred
            || self.evidence.content_hash.as_deref().is_none_or(|hash| {
                hash.len() != 64
                    || !hash.bytes().all(|byte| byte.is_ascii_hexdigit())
                    || hash.bytes().any(|byte| byte.is_ascii_uppercase())
            })
            || self.evidence.read_only_status == ReadOnlyStatus::Unverified
        {
            return Err(ContractError::UnsafeBridgeState(
                "bridge evidence must be content-hashed, unchanged, and read-only verified or isolated"
                    .to_owned(),
            ));
        }
        Ok(())
    }
}

impl BridgeSystemV1 {
    pub fn validate(&self) -> Result<(), ContractError> {
        require_schema(&self.schema_version, BRIDGE_SYSTEM_SCHEMA_V1)?;
        require_text(&self.id, "id")?;
        require_text(&self.organization_id, "organizationId")?;
        require_text(&self.network_id, "networkId")?;
        require_text(&self.machine_id, "machineId")?;
        require_text(&self.display_name, "displayName")?;
        if self.capabilities.contains(&BridgeCapability::Operate) {
            return Err(ContractError::UnsafeBridgeState(
                "LIST Core v1 cannot register operate capability".to_owned(),
            ));
        }
        if matches!(
            self.state,
            BridgeSystemState::ReadOnlyVerified | BridgeSystemState::AvailableForExtraction
        ) && !matches!(
            self.read_only_status,
            ReadOnlyStatus::Verified | ReadOnlyStatus::IsolatedCopy
        ) {
            return Err(ContractError::UnsafeBridgeState(
                "verified lifecycle state requires verified read-only status or an isolated copy"
                    .to_owned(),
            ));
        }
        if self.state == BridgeSystemState::AvailableForExtraction
            && !self.capabilities.contains(&BridgeCapability::Extract)
        {
            return Err(ContractError::UnsafeBridgeState(
                "available-for-extraction requires extract capability".to_owned(),
            ));
        }
        Ok(())
    }
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct PermissionPolicy {
    pub mode: PermissionMode,
    pub deny_unknown_operations: bool,
    pub require_read_only_receipt: bool,
}

impl PermissionPolicy {
    pub fn observe() -> Self {
        Self {
            mode: PermissionMode::Observe,
            deny_unknown_operations: true,
            require_read_only_receipt: true,
        }
    }

    pub fn validate(&self) -> Result<(), ContractError> {
        if self.mode == PermissionMode::Observe
            && (!self.deny_unknown_operations || !self.require_read_only_receipt)
        {
            return Err(ContractError::UnsafeObservePolicy);
        }
        Ok(())
    }
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "kebab-case")]
pub enum EvidenceSourceKind {
    File,
    Record,
    Screen,
    Event,
    Conversation,
    Calculation,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct EvidenceV1 {
    pub schema_version: String,
    pub id: String,
    pub organization_id: String,
    pub network_id: Option<String>,
    pub machine_id: String,
    pub environment_id: Option<String>,
    pub application_id: Option<String>,
    pub source_system: String,
    pub source_kind: EvidenceSourceKind,
    pub original_location: Option<String>,
    pub observed_at: DateTime<Utc>,
    pub captured_at: DateTime<Utc>,
    pub content_hash: Option<String>,
    pub extraction_method: String,
    #[serde(default)]
    pub permissions_used: Vec<String>,
    pub read_only_status: ReadOnlyStatus,
    pub write_occurred: bool,
    pub confidence: f64,
    pub title: Option<String>,
    pub summary: Option<String>,
    #[serde(default)]
    pub project_ids: Vec<String>,
    #[serde(default)]
    pub person_ids: Vec<String>,
    #[serde(default)]
    pub topic_ids: Vec<String>,
    #[serde(default)]
    pub metadata: Value,
}

impl EvidenceV1 {
    pub fn validate(&self) -> Result<(), ContractError> {
        require_schema(&self.schema_version, EVIDENCE_SCHEMA_V1)?;
        require_text(&self.id, "id")?;
        require_text(&self.organization_id, "organizationId")?;
        require_text(&self.machine_id, "machineId")?;
        require_text(&self.source_system, "sourceSystem")?;
        require_text(&self.extraction_method, "extractionMethod")?;
        if self.read_only_status == ReadOnlyStatus::Verified && self.write_occurred {
            return Err(ContractError::ReadOnlyWriteConflict);
        }
        if !(0.0..=1.0).contains(&self.confidence) {
            return Err(ContractError::InvalidConfidence);
        }
        Ok(())
    }
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SearchRequestV1 {
    #[serde(default)]
    pub query: String,
    #[serde(default = "default_organization")]
    pub organization_id: String,
    #[serde(default)]
    pub system_ids: Vec<String>,
    #[serde(default = "default_search_limit")]
    pub limit: usize,
}

impl SearchRequestV1 {
    pub fn validate(&self) -> Result<(), ContractError> {
        require_text(&self.organization_id, "organizationId")?;
        if !(1..=200).contains(&self.limit) {
            return Err(ContractError::InvalidSearchLimit);
        }
        Ok(())
    }
}

fn default_search_limit() -> usize {
    80
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SearchResponseV1 {
    pub schema_version: String,
    pub query: String,
    pub evidence: Vec<EvidenceV1>,
    pub records_examined: u64,
    #[serde(default)]
    pub warnings: Vec<String>,
    pub source_records_modified: u64,
    pub searched_at: DateTime<Utc>,
}

impl SearchResponseV1 {
    pub fn validate(&self) -> Result<(), ContractError> {
        require_schema(&self.schema_version, SEARCH_RESPONSE_SCHEMA_V1)?;
        if self.source_records_modified != 0 || self.evidence.iter().any(|item| item.write_occurred)
        {
            return Err(ContractError::SearchReportedWrite);
        }
        for item in &self.evidence {
            item.validate()?;
        }
        Ok(())
    }
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct FilePreviewRequestV1 {
    pub location: String,
}

impl FilePreviewRequestV1 {
    pub fn validate(&self) -> Result<(), ContractError> {
        require_text(&self.location, "location")
    }
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "kebab-case")]
pub enum FilePreviewStatus {
    Available,
    Unsupported,
    Unavailable,
    TimedOut,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct FilePreviewResponseV1 {
    pub schema_version: String,
    pub location: String,
    pub status: FilePreviewStatus,
    pub excerpt: Option<String>,
    pub truncated: bool,
    pub max_excerpt_characters: usize,
    pub permission_used: String,
    #[serde(default)]
    pub warnings: Vec<String>,
    pub source_records_modified: u64,
    pub loaded_at: DateTime<Utc>,
}

impl FilePreviewResponseV1 {
    pub fn validate(&self) -> Result<(), ContractError> {
        require_schema(&self.schema_version, FILE_PREVIEW_SCHEMA_V1)?;
        require_text(&self.location, "location")?;
        require_text(&self.permission_used, "permissionUsed")?;
        if self.source_records_modified != 0 {
            return Err(ContractError::PreviewReportedWrite);
        }
        if self
            .excerpt
            .as_ref()
            .is_some_and(|excerpt| excerpt.chars().count() > self.max_excerpt_characters)
        {
            return Err(ContractError::InvalidPreviewLength);
        }
        Ok(())
    }
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DayIndexItemV1 {
    pub date: String,
    pub item_count: u64,
    pub event_count: u64,
    pub first_observed_at: Option<String>,
    pub last_observed_at: Option<String>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DayIndexV1 {
    pub schema_version: String,
    pub days: Vec<DayIndexItemV1>,
    pub source_records_modified: u64,
    pub generated_at: DateTime<Utc>,
}

impl DayIndexV1 {
    pub fn validate(&self) -> Result<(), ContractError> {
        require_schema(&self.schema_version, DAY_INDEX_SCHEMA_V1)?;
        if self.source_records_modified != 0 {
            return Err(ContractError::DayReportedWrite);
        }
        for day in &self.days {
            require_text(&day.date, "date")?;
        }
        Ok(())
    }
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DayRankedMetricV1 {
    pub name: String,
    pub seconds: u64,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DayEntryV1 {
    pub id: String,
    pub location: String,
    pub title: String,
    pub summary: String,
    pub why: Option<String>,
    #[serde(default)]
    pub tags: Vec<String>,
    pub project: Option<String>,
    pub saved_at: String,
    pub thumbnail_location: Option<String>,
    pub source_kind: String,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DayTimelineEventV1 {
    pub id: String,
    pub event_type: String,
    pub occurred_at: String,
    pub label: String,
    pub detail: String,
    pub app: Option<String>,
    pub location: Option<String>,
    pub project: Option<String>,
    #[serde(default)]
    pub machine_id: Option<String>,
    #[serde(default)]
    pub machine_name: Option<String>,
    #[serde(default)]
    pub platform: Option<String>,
    pub inferred: bool,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DayMachineSummaryV1 {
    pub machine_id: String,
    pub machine_name: String,
    pub platform: String,
    pub events_examined: u64,
    pub observed_seconds: u64,
    pub engaged_seconds: u64,
    pub focused_seconds: u64,
    pub runtime_seconds: u64,
    pub session_seconds: u64,
    pub unknown_seconds: u64,
    pub coverage_percent: f64,
    pub tracking_since: Option<String>,
    pub last_observed_at: Option<String>,
    pub collector_status: String,
    pub collector_message: String,
    #[serde(default)]
    pub apps: Vec<DayRankedMetricV1>,
    #[serde(default)]
    pub projects: Vec<DayRankedMetricV1>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DayEvidenceReceiptV1 {
    pub mode: String,
    pub events_examined: u64,
    pub observed_seconds: u64,
    pub engaged_seconds: u64,
    pub focused_seconds: u64,
    pub runtime_seconds: u64,
    pub session_seconds: u64,
    pub unknown_seconds: u64,
    pub coverage_percent: f64,
    pub tracking_since: Option<String>,
    pub last_observed_at: Option<String>,
    pub collector_status: String,
    pub collector_message: String,
    #[serde(default)]
    pub permissions: BTreeMap<String, bool>,
    #[serde(default)]
    pub missing_permissions: Vec<String>,
    #[serde(default)]
    pub watch_roots: BTreeMap<String, String>,
    #[serde(default)]
    pub unavailable_roots: Vec<String>,
    pub source_records_modified: u64,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DaySummaryV1 {
    pub schema_version: String,
    pub date: String,
    pub generated_at: DateTime<Utc>,
    pub narrative: String,
    pub items_captured: u64,
    pub screenshots: u64,
    pub conversations: u64,
    pub notes: u64,
    pub projects_observed: u64,
    #[serde(default)]
    pub top_topics: Vec<String>,
    #[serde(default)]
    pub apps: Vec<DayRankedMetricV1>,
    #[serde(default)]
    pub projects: Vec<DayRankedMetricV1>,
    #[serde(default)]
    pub entries: Vec<DayEntryV1>,
    #[serde(default)]
    pub activity_timeline: Vec<DayTimelineEventV1>,
    #[serde(default)]
    pub machines: Vec<DayMachineSummaryV1>,
    pub receipt: DayEvidenceReceiptV1,
}

impl DaySummaryV1 {
    pub fn validate(&self) -> Result<(), ContractError> {
        require_schema(&self.schema_version, DAY_SUMMARY_SCHEMA_V1)?;
        require_text(&self.date, "date")?;
        require_text(&self.narrative, "narrative")?;
        require_text(&self.receipt.mode, "receipt.mode")?;
        require_text(&self.receipt.collector_status, "receipt.collectorStatus")?;
        require_text(&self.receipt.collector_message, "receipt.collectorMessage")?;
        if self.receipt.source_records_modified != 0 {
            return Err(ContractError::DayReportedWrite);
        }
        if self.receipt.engaged_seconds > self.receipt.observed_seconds {
            return Err(ContractError::InvalidDayMetric("engaged exceeds observed"));
        }
        if self.receipt.observed_seconds > self.receipt.session_seconds {
            return Err(ContractError::InvalidDayMetric("observed exceeds session"));
        }
        if !(0.0..=100.0).contains(&self.receipt.coverage_percent) {
            return Err(ContractError::InvalidDayMetric("coverage outside 0..100"));
        }
        for machine in &self.machines {
            require_text(&machine.machine_id, "machines.machineId")?;
            require_text(&machine.machine_name, "machines.machineName")?;
            require_text(&machine.platform, "machines.platform")?;
            if machine.engaged_seconds > machine.observed_seconds {
                return Err(ContractError::InvalidDayMetric(
                    "machine engaged exceeds observed",
                ));
            }
            if machine.observed_seconds > machine.session_seconds {
                return Err(ContractError::InvalidDayMetric(
                    "machine observed exceeds session",
                ));
            }
            if !(0.0..=100.0).contains(&machine.coverage_percent) {
                return Err(ContractError::InvalidDayMetric(
                    "machine coverage outside 0..100",
                ));
            }
        }
        Ok(())
    }
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "kebab-case")]
pub enum ClaimType {
    Direct,
    Calculated,
    Inferred,
    Unknown,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ClaimV1 {
    pub schema_version: String,
    pub id: String,
    pub job_id: String,
    pub statement: String,
    pub claim_type: ClaimType,
    #[serde(default)]
    pub evidence_ids: Vec<String>,
    pub confidence: f64,
    pub calculation: Option<String>,
    #[serde(default)]
    pub limitations: Vec<String>,
    pub created_at: DateTime<Utc>,
}

impl ClaimV1 {
    pub fn validate(&self) -> Result<(), ContractError> {
        require_schema(&self.schema_version, CLAIM_SCHEMA_V1)?;
        require_text(&self.id, "id")?;
        require_text(&self.job_id, "jobId")?;
        require_text(&self.statement, "statement")?;
        if !(0.0..=1.0).contains(&self.confidence) {
            return Err(ContractError::InvalidConfidence);
        }
        if self.claim_type == ClaimType::Calculated
            && self
                .calculation
                .as_deref()
                .is_none_or(|value| value.trim().is_empty())
        {
            return Err(ContractError::EmptyField("calculation"));
        }
        Ok(())
    }
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "kebab-case")]
pub enum JobStatus {
    Queued,
    Running,
    Paused,
    Cancelled,
    Complete,
    CompleteWithWarnings,
    Failed,
}

impl JobStatus {
    pub fn is_terminal(&self) -> bool {
        matches!(
            self,
            Self::Cancelled | Self::Complete | Self::CompleteWithWarnings | Self::Failed
        )
    }
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "kebab-case")]
pub enum JobStage {
    Queued,
    DiscoveringSources,
    ReadingSystems,
    ExtractingRecords,
    VerifyingResults,
    BuildingAnalysis,
    Complete,
    Paused,
    Cancelled,
    Failed,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct TimeRange {
    pub from: Option<DateTime<Utc>>,
    pub to: Option<DateTime<Utc>>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct QueryJobV1 {
    pub schema_version: String,
    pub id: String,
    pub organization_id: String,
    pub question: String,
    pub status: JobStatus,
    pub current_stage: JobStage,
    pub time_range: Option<TimeRange>,
    #[serde(default)]
    pub project_ids: Vec<String>,
    #[serde(default)]
    pub person_ids: Vec<String>,
    #[serde(default)]
    pub system_ids: Vec<String>,
    pub permission_policy: PermissionPolicy,
    pub created_at: DateTime<Utc>,
    pub updated_at: DateTime<Utc>,
    pub sources_consulted: u64,
    pub records_examined: u64,
    #[serde(default)]
    pub warnings: Vec<String>,
    pub answer: Option<String>,
    #[serde(default)]
    pub evidence_ids: Vec<String>,
}

impl QueryJobV1 {
    pub fn validate(&self) -> Result<(), ContractError> {
        require_schema(&self.schema_version, JOB_SCHEMA_V1)?;
        require_text(&self.id, "id")?;
        require_text(&self.organization_id, "organizationId")?;
        require_text(&self.question, "question")?;
        self.permission_policy.validate()
    }
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct JobEventV1 {
    pub schema_version: String,
    pub id: String,
    pub job_id: String,
    pub sequence: u64,
    pub stage: String,
    pub message: String,
    pub created_at: DateTime<Utc>,
    #[serde(default)]
    pub metadata: Value,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct CreateJobRequest {
    pub question: String,
    #[serde(default = "default_organization")]
    pub organization_id: String,
    pub time_range: Option<TimeRange>,
    #[serde(default)]
    pub project_ids: Vec<String>,
    #[serde(default)]
    pub person_ids: Vec<String>,
    #[serde(default)]
    pub system_ids: Vec<String>,
    #[serde(default = "PermissionPolicy::observe")]
    pub permission_policy: PermissionPolicy,
}

impl CreateJobRequest {
    pub fn validate(&self) -> Result<(), ContractError> {
        require_text(&self.question, "question")?;
        require_text(&self.organization_id, "organizationId")?;
        self.permission_policy.validate()
    }
}

fn default_organization() -> String {
    "org-local".to_owned()
}

fn require_schema(actual: &str, expected: &str) -> Result<(), ContractError> {
    if actual != expected {
        return Err(ContractError::UnsupportedSchema(actual.to_owned()));
    }
    Ok(())
}

fn require_text(value: &str, field: &'static str) -> Result<(), ContractError> {
    if value.trim().is_empty() {
        return Err(ContractError::EmptyField(field));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fixtures_match_runtime_contracts() {
        let evidence: EvidenceV1 =
            serde_json::from_str(include_str!("../../../contracts/fixtures/evidence.v1.json"))
                .expect("evidence fixture must deserialize");
        evidence.validate().expect("evidence fixture must validate");

        let job: QueryJobV1 =
            serde_json::from_str(include_str!("../../../contracts/fixtures/job.v1.json"))
                .expect("job fixture must deserialize");
        job.validate().expect("job fixture must validate");

        let bridge: BridgeSystemV1 = serde_json::from_str(include_str!(
            "../../../contracts/fixtures/bridge-system.v1.json"
        ))
        .expect("bridge fixture must deserialize");
        bridge.validate().expect("bridge fixture must validate");

        let claim: ClaimV1 =
            serde_json::from_str(include_str!("../../../contracts/fixtures/claim.v1.json"))
                .expect("claim fixture must deserialize");
        claim.validate().expect("claim fixture must validate");

        let bridge_evidence: BridgeEvidenceSubmissionV1 = serde_json::from_str(include_str!(
            "../../../contracts/fixtures/bridge-evidence-submission.v1.json"
        ))
        .expect("bridge evidence fixture must deserialize");
        bridge_evidence
            .validate()
            .expect("bridge evidence fixture must validate");

        let search: SearchResponseV1 = serde_json::from_str(include_str!(
            "../../../contracts/fixtures/search-response.v1.json"
        ))
        .expect("search response fixture must deserialize");
        search
            .validate()
            .expect("search response fixture must validate");
        let preview: FilePreviewResponseV1 = serde_json::from_str(include_str!(
            "../../../contracts/fixtures/file-preview.v1.json"
        ))
        .expect("file preview fixture must deserialize");
        preview
            .validate()
            .expect("file preview fixture must validate");
        let day_index: DayIndexV1 = serde_json::from_str(include_str!(
            "../../../contracts/fixtures/day-index.v1.json"
        ))
        .expect("day index fixture must deserialize");
        day_index
            .validate()
            .expect("day index fixture must validate");
        let day_summary: DaySummaryV1 = serde_json::from_str(include_str!(
            "../../../contracts/fixtures/day-summary.v1.json"
        ))
        .expect("day summary fixture must deserialize");
        day_summary
            .validate()
            .expect("day summary fixture must validate");
    }

    #[test]
    fn verified_read_only_evidence_cannot_report_a_write() {
        let mut evidence: EvidenceV1 =
            serde_json::from_str(include_str!("../../../contracts/fixtures/evidence.v1.json"))
                .unwrap();
        evidence.write_occurred = true;
        assert_eq!(
            evidence.validate(),
            Err(ContractError::ReadOnlyWriteConflict)
        );
    }

    #[test]
    fn observe_policy_fails_closed() {
        let policy = PermissionPolicy {
            mode: PermissionMode::Observe,
            deny_unknown_operations: false,
            require_read_only_receipt: true,
        };
        assert_eq!(policy.validate(), Err(ContractError::UnsafeObservePolicy));
    }

    #[test]
    fn bridge_cannot_claim_extraction_before_verification() {
        let mut bridge: BridgeSystemV1 = serde_json::from_str(include_str!(
            "../../../contracts/fixtures/bridge-system.v1.json"
        ))
        .unwrap();
        bridge.read_only_status = ReadOnlyStatus::Unverified;
        assert!(matches!(
            bridge.validate(),
            Err(ContractError::UnsafeBridgeState(_))
        ));
    }

    #[test]
    fn calculated_claim_requires_a_calculation() {
        let mut claim: ClaimV1 =
            serde_json::from_str(include_str!("../../../contracts/fixtures/claim.v1.json"))
                .unwrap();
        claim.calculation = None;
        assert_eq!(
            claim.validate(),
            Err(ContractError::EmptyField("calculation"))
        );
    }
}
