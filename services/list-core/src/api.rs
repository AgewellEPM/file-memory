use crate::AppState;
use axum::{
    Json, Router,
    extract::{Path, Query, State},
    http::StatusCode,
    response::{IntoResponse, Response},
    routing::{get, post},
};
use chrono::{NaiveDate, Utc};
use list_contracts::{
    BRIDGE_SYSTEM_SCHEMA_V1, BridgeCapability, BridgeEvidenceSubmissionV1, BridgeHeartbeatV1,
    BridgeSystemState, BridgeSystemV1, CreateJobRequest, FilePreviewRequestV1,
    FilePreviewResponseV1, QueryJobV1, ReadOnlyReceiptV1, ReadOnlyStatus, SearchRequestV1,
    SearchResponseV1,
};
use serde::Deserialize;
use serde_json::{Value, json};
use tower_http::cors::{Any, CorsLayer};
use uuid::Uuid;

pub(crate) fn router(state: AppState) -> Router {
    Router::new()
        .route("/v1/health", get(health))
        .route("/v1/version", get(version))
        .route("/v1/search", get(search))
        .route("/v1/days", get(list_days))
        .route("/v1/days/{date}", get(get_day))
        .route("/v1/files/preview", post(preview_file))
        .route("/v1/jobs", get(list_jobs).post(create_job))
        .route("/v1/jobs/{id}", get(get_job))
        .route("/v1/jobs/{id}/pause", post(pause_job))
        .route("/v1/jobs/{id}/resume", post(resume_job))
        .route("/v1/jobs/{id}/cancel", post(cancel_job))
        .route("/v1/jobs/{id}/events", get(list_events))
        .route("/v1/jobs/{id}/evidence", get(list_evidence))
        .route("/v1/jobs/{id}/claims", get(list_claims))
        .route("/v1/evidence/{id}", get(get_evidence))
        .route("/v1/audit", get(list_audit))
        .route("/v1/systems", get(list_systems))
        .route("/v1/systems/discover", post(discover_system))
        .route("/v1/systems/{id}", get(get_system))
        .route("/v1/systems/{id}/identify", post(identify_system))
        .route(
            "/v1/systems/{id}/request-authorization",
            post(request_system_authorization),
        )
        .route("/v1/systems/{id}/authorize", post(authorize_system))
        .route(
            "/v1/systems/{id}/enable-extraction",
            post(enable_system_extraction),
        )
        .route("/v1/systems/{id}/offline", post(mark_system_offline))
        .route("/v1/bridge/heartbeat", post(bridge_heartbeat))
        .route(
            "/v1/bridge/read-only-receipts",
            post(bridge_readonly_receipt),
        )
        .route("/v1/bridge/evidence", post(bridge_evidence))
        .layer(
            CorsLayer::new()
                .allow_origin(Any)
                .allow_headers(Any)
                .allow_methods(Any),
        )
        .with_state(state)
}

async fn health(State(state): State<AppState>) -> Json<crate::Health> {
    Json(state.health())
}

async fn version() -> Json<Value> {
    Json(json!({
        "service": "list-core",
        "version": env!("CARGO_PKG_VERSION"),
        "apiVersion": "v1"
    }))
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct SearchQuery {
    #[serde(default, alias = "q")]
    query: String,
    organization_id: Option<String>,
    system_ids: Option<String>,
    limit: Option<usize>,
}

async fn search(
    State(state): State<AppState>,
    Query(query): Query<SearchQuery>,
) -> Result<Json<SearchResponseV1>, ApiError> {
    let request = SearchRequestV1 {
        query: query.query,
        organization_id: query
            .organization_id
            .unwrap_or_else(|| "org-local".to_owned()),
        system_ids: query
            .system_ids
            .as_deref()
            .unwrap_or_default()
            .split(',')
            .map(str::trim)
            .filter(|value| !value.is_empty())
            .map(ToOwned::to_owned)
            .collect(),
        limit: query.limit.unwrap_or(80),
    };
    Ok(Json(
        crate::worker::search_read_only(&state, request).await?,
    ))
}

async fn preview_file(
    State(state): State<AppState>,
    Json(request): Json<FilePreviewRequestV1>,
) -> Result<Json<FilePreviewResponseV1>, ApiError> {
    Ok(Json(
        crate::worker::preview_read_only(&state, request).await?,
    ))
}

#[derive(Deserialize)]
struct DayListQuery {
    limit: Option<usize>,
}

async fn list_days(
    State(state): State<AppState>,
    Query(query): Query<DayListQuery>,
) -> Result<Json<list_contracts::DayIndexV1>, ApiError> {
    Ok(Json(
        crate::day::index(&state, query.limit.unwrap_or(90)).await?,
    ))
}

async fn get_day(
    State(state): State<AppState>,
    Path(date): Path<String>,
) -> Result<Json<list_contracts::DaySummaryV1>, ApiError> {
    let date = NaiveDate::parse_from_str(&date, "%Y-%m-%d")
        .map_err(|_| anyhow::anyhow!("day must use YYYY-MM-DD"))?;
    Ok(Json(crate::day::summary(&state, date).await?))
}

async fn create_job(
    State(state): State<AppState>,
    Json(request): Json<CreateJobRequest>,
) -> Result<(StatusCode, Json<QueryJobV1>), ApiError> {
    let job = state.database.create_job(request)?;
    state.wake_worker.notify_one();
    Ok((StatusCode::ACCEPTED, Json(job)))
}

#[derive(Deserialize)]
struct ListQuery {
    limit: Option<usize>,
}

async fn list_jobs(
    State(state): State<AppState>,
    Query(query): Query<ListQuery>,
) -> Result<Json<Vec<QueryJobV1>>, ApiError> {
    Ok(Json(state.database.list_jobs(query.limit.unwrap_or(50))?))
}

async fn get_job(
    State(state): State<AppState>,
    Path(id): Path<String>,
) -> Result<Json<QueryJobV1>, ApiError> {
    state
        .database
        .get_job(&id)?
        .map(Json)
        .ok_or(ApiError::NotFound)
}

async fn pause_job(
    State(state): State<AppState>,
    Path(id): Path<String>,
) -> Result<Json<QueryJobV1>, ApiError> {
    Ok(Json(state.database.transition_control(&id, "pause")?))
}

async fn resume_job(
    State(state): State<AppState>,
    Path(id): Path<String>,
) -> Result<Json<QueryJobV1>, ApiError> {
    let job = state.database.transition_control(&id, "resume")?;
    state.wake_worker.notify_one();
    Ok(Json(job))
}

async fn cancel_job(
    State(state): State<AppState>,
    Path(id): Path<String>,
) -> Result<Json<QueryJobV1>, ApiError> {
    Ok(Json(state.database.transition_control(&id, "cancel")?))
}

async fn list_events(
    State(state): State<AppState>,
    Path(id): Path<String>,
) -> Result<Json<Value>, ApiError> {
    ensure_job(&state, &id)?;
    Ok(Json(serde_json::to_value(
        state.database.list_events(&id)?,
    )?))
}

async fn list_evidence(
    State(state): State<AppState>,
    Path(id): Path<String>,
) -> Result<Json<Value>, ApiError> {
    ensure_job(&state, &id)?;
    Ok(Json(serde_json::to_value(
        state.database.list_evidence(&id)?,
    )?))
}

async fn list_claims(
    State(state): State<AppState>,
    Path(id): Path<String>,
) -> Result<Json<Value>, ApiError> {
    ensure_job(&state, &id)?;
    Ok(Json(serde_json::to_value(
        state.database.list_claims(&id)?,
    )?))
}

async fn get_evidence(
    State(state): State<AppState>,
    Path(id): Path<String>,
) -> Result<Json<Value>, ApiError> {
    let evidence = state
        .database
        .get_evidence(&id)?
        .ok_or(ApiError::NotFound)?;
    Ok(Json(serde_json::to_value(evidence)?))
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct AuditQuery {
    job_id: Option<String>,
    limit: Option<usize>,
}

async fn list_audit(
    State(state): State<AppState>,
    Query(query): Query<AuditQuery>,
) -> Result<Json<Value>, ApiError> {
    Ok(Json(serde_json::to_value(state.database.list_audit(
        query.job_id.as_deref(),
        query.limit.unwrap_or(100),
    )?)?))
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct DiscoverSystemRequest {
    display_name: String,
    network_id: Option<String>,
    machine_id: Option<String>,
    operating_system: Option<String>,
    #[serde(default)]
    applications: Vec<String>,
    bridge_id: Option<String>,
}

async fn list_systems(
    State(state): State<AppState>,
) -> Result<Json<Vec<BridgeSystemV1>>, ApiError> {
    let health = state.health();
    let source = health.legacy_catalog;
    let mut capabilities = vec![BridgeCapability::Observe];
    if source.available {
        capabilities.push(BridgeCapability::Extract);
    }
    let mut systems = vec![BridgeSystemV1 {
        schema_version: BRIDGE_SYSTEM_SCHEMA_V1.to_owned(),
        id: "system-local-list-catalog".to_owned(),
        organization_id: "org-local".to_owned(),
        network_id: "network-local".to_owned(),
        machine_id: "machine-local".to_owned(),
        display_name: "Local LIST memory".to_owned(),
        operating_system: Some(std::env::consts::OS.to_owned()),
        applications: vec!["LIST activity catalog".to_owned()],
        state: if source.available {
            BridgeSystemState::AvailableForExtraction
        } else {
            BridgeSystemState::Offline
        },
        read_only_status: ReadOnlyStatus::Verified,
        capabilities,
        last_observed_at: Utc::now(),
        blockers: if source.available {
            Vec::new()
        } else {
            vec!["catalog-offline".to_owned()]
        },
        contract_versions: vec![BRIDGE_SYSTEM_SCHEMA_V1.to_owned()],
        bridge_id: None,
    }];
    let stored_ids = state
        .database
        .list_systems()?
        .into_iter()
        .map(|system| {
            let id = system.id.clone();
            systems.push(system);
            id
        })
        .collect::<std::collections::HashSet<_>>();
    systems.extend(
        state
            .registered_perslis_systems()?
            .into_iter()
            .filter(|system| !stored_ids.contains(&system.id)),
    );
    Ok(Json(systems))
}

async fn get_system(
    State(state): State<AppState>,
    Path(id): Path<String>,
) -> Result<Json<BridgeSystemV1>, ApiError> {
    state
        .database
        .get_system(&id)?
        .map(Json)
        .ok_or(ApiError::NotFound)
}

async fn discover_system(
    State(state): State<AppState>,
    Json(request): Json<DiscoverSystemRequest>,
) -> Result<(StatusCode, Json<BridgeSystemV1>), ApiError> {
    if request.display_name.trim().is_empty() {
        return Err(anyhow::anyhow!("displayName is required").into());
    }
    let id = format!("system-{}", Uuid::new_v4());
    let system = BridgeSystemV1 {
        schema_version: BRIDGE_SYSTEM_SCHEMA_V1.to_owned(),
        id,
        organization_id: "org-local".to_owned(),
        network_id: request
            .network_id
            .filter(|value| !value.trim().is_empty())
            .unwrap_or_else(|| "network-unassigned".to_owned()),
        machine_id: request
            .machine_id
            .filter(|value| !value.trim().is_empty())
            .unwrap_or_else(|| format!("machine-{}", Uuid::new_v4())),
        display_name: request.display_name.trim().to_owned(),
        operating_system: request.operating_system,
        applications: request.applications,
        state: BridgeSystemState::Discovered,
        read_only_status: ReadOnlyStatus::Unverified,
        capabilities: Vec::new(),
        last_observed_at: Utc::now(),
        blockers: vec!["identification-required".to_owned()],
        contract_versions: vec![BRIDGE_SYSTEM_SCHEMA_V1.to_owned()],
        bridge_id: request.bridge_id,
    };
    let system = state.database.create_system(&system)?;
    Ok((StatusCode::CREATED, Json(system)))
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct IdentifySystemRequest {
    operating_system: String,
    #[serde(default)]
    applications: Vec<String>,
}

async fn identify_system(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Json(request): Json<IdentifySystemRequest>,
) -> Result<Json<BridgeSystemV1>, ApiError> {
    let mut system = stored_system(&state, &id)?;
    require_system_state(&system, &[BridgeSystemState::Discovered])?;
    if request.operating_system.trim().is_empty() {
        return Err(anyhow::anyhow!("operatingSystem is required").into());
    }
    system.operating_system = Some(request.operating_system.trim().to_owned());
    system.applications = request.applications;
    system.state = BridgeSystemState::Identified;
    system.blockers = vec!["authorization-required".to_owned()];
    system.last_observed_at = Utc::now();
    Ok(Json(state.database.save_system_transition(
        &system,
        "system.identified",
        "perslis-bridge",
        json!({"applications": system.applications}),
    )?))
}

async fn request_system_authorization(
    State(state): State<AppState>,
    Path(id): Path<String>,
) -> Result<Json<BridgeSystemV1>, ApiError> {
    let mut system = stored_system(&state, &id)?;
    require_system_state(&system, &[BridgeSystemState::Identified])?;
    system.state = BridgeSystemState::AwaitingAuthorization;
    system.blockers = vec!["user-authorization-required".to_owned()];
    system.last_observed_at = Utc::now();
    Ok(Json(state.database.save_system_transition(
        &system,
        "system.authorization-requested",
        "perslis-bridge",
        json!({"mode": "observe"}),
    )?))
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct AuthorizeSystemRequest {
    observe_only: bool,
    credential_reference: Option<String>,
}

async fn authorize_system(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Json(request): Json<AuthorizeSystemRequest>,
) -> Result<Json<BridgeSystemV1>, ApiError> {
    let mut system = stored_system(&state, &id)?;
    require_system_state(&system, &[BridgeSystemState::AwaitingAuthorization])?;
    if !request.observe_only {
        return Err(anyhow::anyhow!("LIST Core v1 authorization must be observeOnly").into());
    }
    system.state = BridgeSystemState::Authorized;
    system.capabilities = vec![BridgeCapability::Observe];
    system.blockers = vec!["read-only-verification-required".to_owned()];
    system.last_observed_at = Utc::now();
    Ok(Json(state.database.save_system_transition(
        &system,
        "system.authorized",
        "local-user",
        json!({
            "mode": "observe",
            "credentialReferencePresent": request.credential_reference.is_some(),
            "rawCredentialStored": false,
        }),
    )?))
}

async fn bridge_heartbeat(
    State(state): State<AppState>,
    Json(heartbeat): Json<BridgeHeartbeatV1>,
) -> Result<Json<Value>, ApiError> {
    state.bridge_auth().verify_heartbeat(&heartbeat)?;
    state.database.append_audit(
        None,
        "bridge.heartbeat",
        &heartbeat.bridge_id,
        json!({
            "organizationId": heartbeat.organization_id,
            "version": heartbeat.version,
            "systemsObserved": heartbeat.systems_observed,
            "sentAt": heartbeat.sent_at,
            "authenticated": true,
        }),
    )?;
    Ok(Json(json!({
        "accepted": true,
        "bridgeId": heartbeat.bridge_id,
        "serverTime": Utc::now(),
        "authentication": "hmac-sha256"
    })))
}

async fn bridge_readonly_receipt(
    State(state): State<AppState>,
    Json(receipt): Json<ReadOnlyReceiptV1>,
) -> Result<Json<BridgeSystemV1>, ApiError> {
    state.bridge_auth().verify_readonly_receipt(&receipt)?;
    let mut system = stored_system(&state, &receipt.system_id)?;
    require_system_state(&system, &[BridgeSystemState::Authorized])?;
    let states_match = receipt.source_state_before == receipt.source_state_after;
    let isolated_copy = receipt.credential_mode == "isolated-copy";
    if !states_match || (receipt.credential_mode != "read-only" && !isolated_copy) {
        return Err(anyhow::anyhow!(
            "signed read-only receipt did not prove unchanged source state"
        )
        .into());
    }
    system.state = BridgeSystemState::ReadOnlyVerified;
    system.read_only_status = if isolated_copy {
        ReadOnlyStatus::IsolatedCopy
    } else {
        ReadOnlyStatus::Verified
    };
    system.bridge_id = Some(receipt.bridge_id.clone());
    system.blockers.clear();
    system.last_observed_at = Utc::now();
    Ok(Json(state.database.save_system_transition(
        &system,
        "system.readonly-verified",
        &receipt.bridge_id,
        json!({
            "sourceStateBefore": receipt.source_state_before,
            "sourceStateAfter": receipt.source_state_after,
            "sourceStateChanged": false,
            "bridgeWriteGate": true,
            "denyUnknownOperations": true,
            "credentialMode": receipt.credential_mode,
            "authenticated": true,
            "authentication": "hmac-sha256",
            "receiptIssuedAt": receipt.issued_at,
        }),
    )?))
}

async fn bridge_evidence(
    State(state): State<AppState>,
    Json(submission): Json<BridgeEvidenceSubmissionV1>,
) -> Result<(StatusCode, Json<Value>), ApiError> {
    state
        .bridge_auth()
        .verify_evidence_submission(&submission)?;
    let system = stored_system(&state, &submission.system_id)?;
    require_system_state(&system, &[BridgeSystemState::AvailableForExtraction])?;
    if system.bridge_id.as_deref() != Some(submission.bridge_id.as_str()) {
        return Err(anyhow::anyhow!("evidence bridge does not own the authorized system").into());
    }
    if submission.evidence.source_system != submission.system_id
        || submission.evidence.organization_id != system.organization_id
        || submission.evidence.machine_id != system.machine_id
        || submission.evidence.network_id.as_deref() != Some(system.network_id.as_str())
        || submission.evidence.read_only_status != system.read_only_status
    {
        return Err(
            anyhow::anyhow!("evidence provenance does not match the authorized system").into(),
        );
    }
    let inserted = state.database.ingest_bridge_evidence(&submission)?;
    Ok((
        if inserted {
            StatusCode::CREATED
        } else {
            StatusCode::OK
        },
        Json(json!({
            "accepted": true,
            "duplicate": !inserted,
            "evidenceId": submission.evidence.id,
            "systemId": submission.system_id,
            "sourceRecordsModified": 0,
            "authentication": "hmac-sha256"
        })),
    ))
}

async fn enable_system_extraction(
    State(state): State<AppState>,
    Path(id): Path<String>,
) -> Result<Json<BridgeSystemV1>, ApiError> {
    let mut system = stored_system(&state, &id)?;
    require_system_state(&system, &[BridgeSystemState::ReadOnlyVerified])?;
    system.state = BridgeSystemState::AvailableForExtraction;
    if !system.capabilities.contains(&BridgeCapability::Extract) {
        system.capabilities.push(BridgeCapability::Extract);
    }
    system.last_observed_at = Utc::now();
    Ok(Json(state.database.save_system_transition(
        &system,
        "system.extraction-enabled",
        "perslis-bridge",
        json!({"mode": "read-only"}),
    )?))
}

async fn mark_system_offline(
    State(state): State<AppState>,
    Path(id): Path<String>,
) -> Result<Json<BridgeSystemV1>, ApiError> {
    let mut system = stored_system(&state, &id)?;
    system.state = BridgeSystemState::Offline;
    system.blockers = vec!["bridge-offline".to_owned()];
    system.last_observed_at = Utc::now();
    Ok(Json(state.database.save_system_transition(
        &system,
        "system.offline",
        "perslis-bridge",
        json!({}),
    )?))
}

fn stored_system(state: &AppState, id: &str) -> Result<BridgeSystemV1, ApiError> {
    if let Some(system) = state.database.get_system(id)? {
        return Ok(system);
    }
    if let Some(system) = state
        .registered_perslis_systems()?
        .into_iter()
        .find(|system| system.id == id)
    {
        return Ok(state.database.import_system(&system, "perslis-registry")?);
    }
    Err(ApiError::NotFound)
}

fn require_system_state(
    system: &BridgeSystemV1,
    allowed: &[BridgeSystemState],
) -> Result<(), ApiError> {
    if allowed.contains(&system.state) {
        Ok(())
    } else {
        Err(anyhow::anyhow!("invalid system transition from {:?}", system.state).into())
    }
}

fn ensure_job(state: &AppState, id: &str) -> Result<(), ApiError> {
    if state.database.get_job(id)?.is_none() {
        Err(ApiError::NotFound)
    } else {
        Ok(())
    }
}

enum ApiError {
    NotFound,
    Internal(anyhow::Error),
}

impl<E> From<E> for ApiError
where
    E: Into<anyhow::Error>,
{
    fn from(error: E) -> Self {
        Self::Internal(error.into())
    }
}

impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        match self {
            Self::NotFound => {
                (StatusCode::NOT_FOUND, Json(json!({"error": "not found"}))).into_response()
            }
            Self::Internal(error) => {
                eprintln!("list-core API error: {error:#}");
                (
                    StatusCode::BAD_REQUEST,
                    Json(json!({"error": error.to_string()})),
                )
                    .into_response()
            }
        }
    }
}
