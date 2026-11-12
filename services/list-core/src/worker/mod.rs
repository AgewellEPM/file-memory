mod projects;
mod search;

pub use search::SearchSource;

use crate::AppState;
use anyhow::Result;
use chrono::{DateTime, NaiveDateTime, TimeZone, Utc};
use list_contracts::{
    CLAIM_SCHEMA_V1, ClaimType, ClaimV1, EVIDENCE_SCHEMA_V1, EvidenceV1, FILE_PREVIEW_SCHEMA_V1,
    FilePreviewRequestV1, FilePreviewResponseV1, FilePreviewStatus, JobStage, JobStatus,
    QueryJobV1, ReadOnlyStatus, SEARCH_RESPONSE_SCHEMA_V1, SearchRequestV1, SearchResponseV1,
};
use projects::{previewable_text_file, term_matches};
use search::{GroundedHit, search_terms, search_with_partial_results};
use serde_json::{Value, json};
use std::{cmp::Reverse, collections::HashSet, path::Path, process::Stdio, time::Duration};
use tokio::io::AsyncReadExt;
use uuid::Uuid;

fn merge_metadata(base: Value, additional: Value) -> Value {
    let mut base = base.as_object().cloned().unwrap_or_default();
    if let Some(additional) = additional.as_object() {
        base.extend(additional.clone());
    }
    Value::Object(base)
}

pub(crate) fn spawn(state: AppState, poll_interval: Duration) {
    tokio::spawn(async move {
        loop {
            match process_one(&state).await {
                Ok(true) => continue,
                Ok(false) => {
                    tokio::select! {
                        _ = state.wake_worker.notified() => {},
                        _ = tokio::time::sleep(poll_interval) => {},
                    }
                }
                Err(error) => {
                    eprintln!("list-core worker error: {error:#}");
                    tokio::time::sleep(poll_interval).await;
                }
            }
        }
    });
}

pub(crate) async fn process_one(state: &AppState) -> Result<bool> {
    let Some(mut job) = state.database.claim_next_job()? else {
        return Ok(false);
    };
    if let Err(error) = process_claimed(state, &mut job).await {
        state.database.fail_job(&mut job, &format!("{error:#}"))?;
    }
    Ok(true)
}

async fn process_claimed(state: &AppState, job: &mut QueryJobV1) -> Result<()> {
    // v1 exposes observe mode only. The contract validator checks its flags;
    // this explicit gate prevents a caller from smuggling Operate into a job.
    if job.permission_policy.mode != list_contracts::PermissionMode::Observe {
        anyhow::bail!("list-core v1 only permits observe jobs");
    }
    job.permission_policy.validate()?;

    state.database.save_stage(
        job,
        JobStage::ReadingSystems,
        "Reading approved LIST catalog in query-only mode",
    )?;
    let search = search_read_only(
        state,
        SearchRequestV1 {
            query: job.question.clone(),
            organization_id: job.organization_id.clone(),
            system_ids: job.system_ids.clone(),
            limit: 80,
        },
    )
    .await?;
    if !still_running(state, &job.id)? {
        return Ok(());
    }
    state.database.save_stage(
        job,
        JobStage::ExtractingRecords,
        "Normalizing matching records into evidence",
    )?;

    let mut warnings = search.warnings;
    let records_examined = search.records_examined;
    let mut evidence = Vec::with_capacity(search.evidence.len());
    for mut item in search.evidence {
        let search_evidence_id = item.id.clone();
        item.id = format!("evidence-{}", Uuid::new_v4());
        item.metadata = merge_metadata(
            item.metadata,
            json!({
                "searchEvidenceId": search_evidence_id,
                "reusedForJob": job.id,
            }),
        );
        item.validate()?;
        evidence.push(item);
    }
    let explicitly_selected = !job.system_ids.is_empty();
    if explicitly_selected
        && !job.system_ids.is_empty()
        && !evidence
            .iter()
            .any(|item| job.system_ids.contains(&item.source_system))
    {
        warnings.push(
            "The selected legacy systems have no authenticated extracted evidence yet.".to_owned(),
        );
    }
    evidence.sort_by_key(|item| Reverse(job.system_ids.contains(&item.source_system)));

    if !still_running(state, &job.id)? {
        return Ok(());
    }
    state.database.save_stage(
        job,
        JobStage::VerifyingResults,
        "Verifying provenance and zero-write receipt",
    )?;
    for item in &evidence {
        item.validate()?;
    }
    state.database.save_stage(
        job,
        JobStage::BuildingAnalysis,
        "Building an evidence-backed answer",
    )?;

    let answer = build_answer(
        &job.question,
        &job.system_ids,
        &evidence,
        records_examined,
        &warnings,
    );
    let claims = build_claims(job, &evidence, records_examined)?;
    state
        .database
        .complete_job(job, &evidence, &claims, answer, records_examined, warnings)?;
    Ok(())
}

pub(crate) async fn search_read_only(
    state: &AppState,
    request: SearchRequestV1,
) -> Result<SearchResponseV1> {
    request.validate()?;
    let result = search_with_partial_results(&state.source, &request.query).await;
    let bridge_candidates = state.database.list_bridge_evidence(&request.system_ids)?;
    let machine_id = local_machine_id();
    let mut warnings = result.warnings;
    let records_examined = result.records_examined + bridge_candidates.len() as u64;
    let mut evidence = Vec::new();
    for hit in result.hits {
        let observed_at = parse_observed_at(&hit.saved_at).unwrap_or_else(|| {
            warnings.push(format!(
                "Could not parse source timestamp for {}",
                hit.file_path
            ));
            Utc::now()
        });
        let title = Path::new(&hit.file_path)
            .file_name()
            .and_then(|name| name.to_str())
            .unwrap_or(&hit.file_path)
            .to_owned();
        let item = EvidenceV1 {
            schema_version: EVIDENCE_SCHEMA_V1.to_owned(),
            id: format!("search-evidence-{}", Uuid::new_v4()),
            organization_id: request.organization_id.clone(),
            network_id: None,
            machine_id: machine_id.clone(),
            environment_id: Some("local-desktop".to_owned()),
            application_id: Some("list".to_owned()),
            source_system: hit.source_system.clone(),
            source_kind: hit.source_kind.clone(),
            original_location: Some(hit.file_path.clone()),
            observed_at,
            captured_at: Utc::now(),
            content_hash: None,
            extraction_method: hit.extraction_method.clone(),
            permissions_used: hit.permissions_used.clone(),
            read_only_status: ReadOnlyStatus::Verified,
            write_occurred: false,
            confidence: 1.0,
            title: Some(title),
            summary: Some(hit.summary.clone()),
            project_ids: project_ids_for(&hit),
            person_ids: Vec::new(),
            topic_ids: tags_for(hit.tags.as_deref()),
            metadata: merge_metadata(
                hit.metadata,
                json!({
                    "why": hit.why,
                    "relevanceScore": hit.score,
                    "sourceSavedAt": hit.saved_at,
                }),
            ),
        };
        item.validate()?;
        evidence.push(item);
    }

    let terms = search_terms(&request.query);
    let explicitly_selected = !request.system_ids.is_empty();
    for mut item in bridge_candidates.into_iter().filter(|item| {
        request.query.trim().is_empty()
            || explicitly_selected
            || bridge_evidence_matches(item, &terms)
    }) {
        let bridge_evidence_id = item.id.clone();
        item.metadata = merge_metadata(
            item.metadata,
            json!({"bridgeEvidenceId": bridge_evidence_id, "authenticatedBridgeEvidence": true}),
        );
        item.validate()?;
        evidence.push(item);
    }
    evidence.sort_by_key(|item| Reverse(request.system_ids.contains(&item.source_system)));
    evidence.truncate(request.limit);
    let response = SearchResponseV1 {
        schema_version: SEARCH_RESPONSE_SCHEMA_V1.to_owned(),
        query: request.query,
        evidence,
        records_examined,
        warnings,
        source_records_modified: 0,
        searched_at: Utc::now(),
    };
    response.validate()?;
    Ok(response)
}

pub(crate) async fn preview_read_only(
    state: &AppState,
    request: FilePreviewRequestV1,
) -> Result<FilePreviewResponseV1> {
    request.validate()?;
    if !Path::new(&request.location).is_absolute() {
        anyhow::bail!("LIST previews only absolute indexed locations");
    }
    let source = state.source.clone();
    let location = request.location.clone();
    let indexed = tokio::task::spawn_blocking(move || source.location_is_indexed(&location))
        .await
        .unwrap_or(false);
    if !indexed {
        anyhow::bail!("location is not present in the authorized LIST index");
    }

    let mut child = tokio::process::Command::new(&state.preview_helper_path)
        .arg("--preview-helper")
        .arg(&request.location)
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .kill_on_drop(true)
        .spawn()?;
    let stdout = child.stdout.take();
    let output = tokio::time::timeout(Duration::from_secs(2), async move {
        let mut buffer = Vec::new();
        if let Some(mut stdout) = stdout {
            stdout.read_to_end(&mut buffer).await?;
        }
        let status = child.wait().await?;
        anyhow::Ok((status, buffer))
    })
    .await;

    let mut response = match output {
        Ok(Ok((status, buffer))) if status.success() => {
            serde_json::from_slice::<FilePreviewResponseV1>(&buffer)?
        }
        Ok(Ok((_status, _))) => unavailable_preview(
            request.location,
            FilePreviewStatus::Unavailable,
            "The indexed location is unavailable or cannot be previewed.",
        ),
        Ok(Err(error)) => unavailable_preview(
            request.location,
            FilePreviewStatus::Unavailable,
            &format!("Preview helper failed: {error}"),
        ),
        Err(_) => unavailable_preview(
            request.location,
            FilePreviewStatus::TimedOut,
            "The indexed location did not respond within 2 seconds.",
        ),
    };
    response.loaded_at = Utc::now();
    response.validate()?;
    Ok(response)
}

fn unavailable_preview(
    location: String,
    status: FilePreviewStatus,
    warning: &str,
) -> FilePreviewResponseV1 {
    FilePreviewResponseV1 {
        schema_version: FILE_PREVIEW_SCHEMA_V1.to_owned(),
        location,
        status,
        excerpt: None,
        truncated: false,
        max_excerpt_characters: 6_500,
        permission_used: "indexed-file-read".to_owned(),
        warnings: vec![warning.to_owned()],
        source_records_modified: 0,
        loaded_at: Utc::now(),
    }
}

pub fn preview_helper(location: &str) -> FilePreviewResponseV1 {
    let path = Path::new(location);
    if !previewable_text_file(path) {
        return unavailable_preview(
            location.to_owned(),
            FilePreviewStatus::Unsupported,
            "This file type or size is not supported for text preview.",
        );
    }
    match std::fs::read_to_string(path) {
        Ok(text) => {
            let total_characters = text.chars().count();
            FilePreviewResponseV1 {
                schema_version: FILE_PREVIEW_SCHEMA_V1.to_owned(),
                location: location.to_owned(),
                status: FilePreviewStatus::Available,
                excerpt: Some(text.chars().take(6_500).collect()),
                truncated: total_characters > 6_500,
                max_excerpt_characters: 6_500,
                permission_used: "indexed-file-read".to_owned(),
                warnings: Vec::new(),
                source_records_modified: 0,
                loaded_at: Utc::now(),
            }
        }
        Err(_) => unavailable_preview(
            location.to_owned(),
            FilePreviewStatus::Unavailable,
            "The indexed text file could not be read.",
        ),
    }
}

fn bridge_evidence_matches(item: &EvidenceV1, terms: &[String]) -> bool {
    if terms.is_empty() {
        return false;
    }
    let searchable = format!(
        "{} {} {} {} {}",
        item.title.as_deref().unwrap_or_default(),
        item.summary.as_deref().unwrap_or_default(),
        item.source_system,
        item.application_id.as_deref().unwrap_or_default(),
        item.topic_ids.join(" ")
    )
    .to_lowercase();
    terms.iter().any(|term| term_matches(&searchable, term) > 0)
}

fn still_running(state: &AppState, id: &str) -> Result<bool> {
    Ok(state
        .database
        .get_job(id)?
        .is_some_and(|current| current.status == JobStatus::Running))
}

fn build_answer(
    question: &str,
    selected_system_ids: &[String],
    evidence: &[EvidenceV1],
    examined: u64,
    warnings: &[String],
) -> String {
    let mut answer = format!(
        "## Evidence-backed result\n\n**Question:** {question}\n\nExamined {examined} authorized records and project directories in read-only mode and found {} grounded matches.\n",
        evidence.len()
    );
    if evidence.is_empty() {
        answer.push_str("\nNo matching evidence was found in the indexed catalog or authorized project roots. No unapproved filesystem scan was performed.\n");
    } else {
        let source_count = evidence
            .iter()
            .map(|item| item.source_system.as_str())
            .collect::<HashSet<_>>()
            .len();
        let selected_count = evidence
            .iter()
            .filter(|item| selected_system_ids.contains(&item.source_system))
            .count();
        answer.push_str(&format!(
            "\n### Source coverage\n\n- Distinct source systems: **{source_count}**\n- Evidence from explicitly selected systems: **{selected_count}**\n"
        ));
        if selected_count > 0 && source_count > 1 {
            answer.push_str(
                "- LIST can place the selected legacy evidence beside modern files and activity in one result. This establishes a queryable relationship, not a causal business relationship between the sources.\n",
            );
        }
        answer.push_str("\n### Strongest matches\n");
        for item in evidence.iter().take(12) {
            let location = item
                .original_location
                .as_deref()
                .unwrap_or("unknown location");
            let summary = item.summary.as_deref().unwrap_or("No summary available");
            answer.push_str(&format!(
                "\n- **{}** — {}  \n  `{}`\n",
                item.title.as_deref().unwrap_or("Untitled"),
                summary,
                location
            ));
        }
    }
    let verified = evidence
        .iter()
        .filter(|item| item.read_only_status == ReadOnlyStatus::Verified)
        .count();
    let isolated = evidence
        .iter()
        .filter(|item| item.read_only_status == ReadOnlyStatus::IsolatedCopy)
        .count();
    answer.push_str(&format!(
        "\n### Verification receipt\n\n- Read-only verified evidence: **{verified}**\n- Isolated-copy evidence: **{isolated}**\n- Source records modified: **0**\n"
    ));
    if !warnings.is_empty() {
        answer.push_str(&format!("- Warnings: **{}**\n", warnings.len()));
    }
    answer
}

fn build_claims(job: &QueryJobV1, evidence: &[EvidenceV1], examined: u64) -> Result<Vec<ClaimV1>> {
    let created_at = Utc::now();
    let mut claims = Vec::new();
    if evidence.is_empty() {
        claims.push(ClaimV1 {
            schema_version: CLAIM_SCHEMA_V1.to_owned(),
            id: format!("claim-{}", Uuid::new_v4()),
            job_id: job.id.clone(),
            statement: format!(
                "No grounded match was found in {examined} examined records from the authorized source scope."
            ),
            claim_type: ClaimType::Unknown,
            evidence_ids: Vec::new(),
            confidence: 1.0,
            calculation: None,
            limitations: vec![
                "This does not prove the information does not exist outside authorized sources."
                    .to_owned(),
            ],
            created_at,
        });
    } else {
        let source_count = evidence
            .iter()
            .map(|item| item.source_system.as_str())
            .collect::<HashSet<_>>()
            .len();
        let selected_count = evidence
            .iter()
            .filter(|item| job.system_ids.contains(&item.source_system))
            .count();
        claims.push(ClaimV1 {
            schema_version: CLAIM_SCHEMA_V1.to_owned(),
            id: format!("claim-{}", Uuid::new_v4()),
            job_id: job.id.clone(),
            statement: format!(
                "LIST found {} grounded matches from {source_count} distinct source systems in {examined} examined records, including {selected_count} items from explicitly selected systems.",
                evidence.len()
            ),
            claim_type: ClaimType::Calculated,
            evidence_ids: evidence.iter().map(|item| item.id.clone()).collect(),
            confidence: 1.0,
            calculation: Some(format!(
                "count(matching evidence) = {}; count(distinct sourceSystem) = {source_count}; count(selected-system evidence) = {selected_count}; examined records = {examined}",
                evidence.len()
            )),
            limitations: vec![
                "Only authorized sources were examined.".to_owned(),
                "Co-occurrence in one answer does not establish causation between source systems."
                    .to_owned(),
            ],
            created_at,
        });
        claims.extend(evidence.iter().take(12).map(|item| {
            let title = item.title.as_deref().unwrap_or("Untitled evidence");
            let summary = item.summary.as_deref().unwrap_or("No source summary");
            let location = item
                .original_location
                .as_deref()
                .unwrap_or("an unlocated source");
            ClaimV1 {
                schema_version: CLAIM_SCHEMA_V1.to_owned(),
                id: format!("claim-{}", Uuid::new_v4()),
                job_id: job.id.clone(),
                statement: format!("{title}: {summary} Source: {location}"),
                claim_type: ClaimType::Direct,
                evidence_ids: vec![item.id.clone()],
                confidence: item.confidence,
                calculation: None,
                limitations: Vec::new(),
                created_at,
            }
        }));
    }
    for claim in &claims {
        claim.validate()?;
    }
    Ok(claims)
}

fn parse_observed_at(value: &str) -> Option<DateTime<Utc>> {
    DateTime::parse_from_rfc3339(value)
        .map(|parsed| parsed.with_timezone(&Utc))
        .ok()
        .or_else(|| {
            [
                "%Y-%m-%d %H:%M:%S%.f",
                "%Y-%m-%dT%H:%M:%S%.f",
                "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%dT%H:%M:%S",
            ]
            .iter()
            .find_map(|format| NaiveDateTime::parse_from_str(value, format).ok())
            .map(|parsed| Utc.from_utc_datetime(&parsed))
        })
}

fn tags_for(tags: Option<&str>) -> Vec<String> {
    tags.unwrap_or_default()
        .split(',')
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .map(str::to_owned)
        .collect()
}

fn project_ids_for(hit: &GroundedHit) -> Vec<String> {
    hit.why
        .as_deref()
        .and_then(|why| why.strip_prefix("project:"))
        .map(|project| vec![project.trim().to_owned()])
        .unwrap_or_default()
}

fn local_machine_id() -> String {
    std::env::var("HOSTNAME").unwrap_or_else(|_| "local-machine".to_owned())
}
