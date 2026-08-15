use axum::{
    body::{Body, to_bytes},
    http::{Request, StatusCode},
};
use chrono::Utc;
use hmac::{Hmac, Mac};
use list_contracts::{
    BRIDGE_EVIDENCE_SUBMISSION_SCHEMA_V1, BridgeEvidenceSubmissionV1, EVIDENCE_SCHEMA_V1,
    EvidenceSourceKind, EvidenceV1, ReadOnlyStatus,
};
use list_core::{AppState, CoreConfig};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::time::Duration;
use tempfile::TempDir;
use tower::ServiceExt;

const BRIDGE_SECRET: &str = "0123456789abcdef0123456789abcdef";

fn setup() -> (TempDir, AppState) {
    let directory = TempDir::new().unwrap();
    let config = CoreConfig {
        database_path: directory.path().join("core.sqlite"),
        legacy_catalog_path: None,
        project_roots: Vec::new(),
        perslis_registry_path: None,
        bridge_shared_secret: Some(BRIDGE_SECRET.to_owned()),
        bind: "127.0.0.1:0".to_owned(),
        worker_poll_interval: Duration::from_secs(1),
        preview_helper_path: std::path::PathBuf::from(env!("CARGO_BIN_EXE_list-core")),
    };
    let state = AppState::new(&config).unwrap();
    (directory, state)
}

fn sign(payload: &str) -> String {
    let mut mac = Hmac::<Sha256>::new_from_slice(BRIDGE_SECRET.as_bytes()).unwrap();
    mac.update(payload.as_bytes());
    hex::encode(mac.finalize().into_bytes())
}

async fn send(state: &AppState, method: &str, path: &str, body: Value) -> (StatusCode, Value) {
    let request = Request::builder()
        .method(method)
        .uri(path)
        .header("content-type", "application/json")
        .body(Body::from(body.to_string()))
        .unwrap();
    let response = state.router().oneshot(request).await.unwrap();
    let status = response.status();
    let bytes = to_bytes(response.into_body(), 1024 * 1024).await.unwrap();
    let value = serde_json::from_slice(&bytes).unwrap();
    (status, value)
}

#[tokio::test]
async fn external_system_must_complete_the_read_only_lifecycle() {
    let (_directory, state) = setup();

    let (status, discovered) = send(
        &state,
        "POST",
        "/v1/systems/discover",
        json!({
            "displayName": "KistMart POS98",
            "networkId": "warehouse",
            "machineId": "pos-01",
            "operatingSystem": "Windows 98",
            "applications": ["KistMart POS98"],
            "bridgeId": "bridge-warehouse-01"
        }),
    )
    .await;
    assert_eq!(status, StatusCode::CREATED);
    assert_eq!(discovered["state"], "discovered");
    assert_eq!(discovered["readOnlyStatus"], "unverified");
    let id = discovered["id"].as_str().unwrap();

    let (status, _) = send(
        &state,
        "POST",
        &format!("/v1/systems/{id}/enable-extraction"),
        json!({}),
    )
    .await;
    assert_eq!(status, StatusCode::BAD_REQUEST);

    let (status, identified) = send(
        &state,
        "POST",
        &format!("/v1/systems/{id}/identify"),
        json!({
            "operatingSystem": "Windows 98",
            "applications": ["KistMart POS98"]
        }),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(identified["state"], "identified");

    let (status, awaiting) = send(
        &state,
        "POST",
        &format!("/v1/systems/{id}/request-authorization"),
        json!({}),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(awaiting["state"], "awaiting-authorization");

    let (status, _) = send(
        &state,
        "POST",
        &format!("/v1/systems/{id}/authorize"),
        json!({"observeOnly": false}),
    )
    .await;
    assert_eq!(status, StatusCode::BAD_REQUEST);

    let (status, authorized) = send(
        &state,
        "POST",
        &format!("/v1/systems/{id}/authorize"),
        json!({
            "observeOnly": true,
            "credentialReference": "keychain://warehouse/pos-01"
        }),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(authorized["state"], "authorized");
    assert_eq!(authorized["capabilities"], json!(["observe"]));

    let issued_at = Utc::now();
    let nonce = "receipt-0123456789abcdef";
    let receipt_payload = format!(
        "list.readonly-receipt.v1\n{id}\nbridge-warehouse-01\n{}\n{}\nsha256:unchanged\nsha256:unchanged\ntrue\ntrue\nread-only",
        issued_at.to_rfc3339(),
        nonce
    );
    let (status, verified) = send(
        &state,
        "POST",
        "/v1/bridge/read-only-receipts",
        json!({
            "schemaVersion": "list.readonly-receipt.v1",
            "systemId": id,
            "bridgeId": "bridge-warehouse-01",
            "issuedAt": issued_at,
            "nonce": nonce,
            "sourceStateBefore": "sha256:unchanged",
            "sourceStateAfter": "sha256:unchanged",
            "bridgeWriteGate": true,
            "denyUnknownOperations": true,
            "credentialMode": "read-only",
            "signature": sign(&receipt_payload)
        }),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(verified["state"], "read-only-verified");
    assert_eq!(verified["readOnlyStatus"], "verified");

    let (status, extractable) = send(
        &state,
        "POST",
        &format!("/v1/systems/{id}/enable-extraction"),
        json!({}),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(extractable["state"], "available-for-extraction");
    assert_eq!(extractable["capabilities"], json!(["observe", "extract"]));

    let (_, audit) = send(&state, "GET", "/v1/audit?limit=100", json!({})).await;
    let actions = audit
        .as_array()
        .unwrap()
        .iter()
        .filter_map(|entry| entry["action"].as_str())
        .collect::<Vec<_>>();
    assert!(actions.contains(&"system.discovered"));
    assert!(actions.contains(&"system.readonly-verified"));
    assert!(actions.contains(&"system.extraction-enabled"));
}

#[tokio::test]
async fn authenticated_bridge_heartbeat_rejects_tampering_and_replay() {
    let (_directory, state) = setup();
    let sent_at = Utc::now();
    let nonce = "nonce-0123456789abcdef";
    let payload = format!(
        "list.bridge-heartbeat.v1\nbridge-test\norg-local\n0.1.0\n{}\n{}\n2",
        sent_at.to_rfc3339(),
        nonce
    );
    let heartbeat = json!({
        "schemaVersion": "list.bridge-heartbeat.v1",
        "bridgeId": "bridge-test",
        "organizationId": "org-local",
        "version": "0.1.0",
        "sentAt": sent_at,
        "nonce": nonce,
        "systemsObserved": 2,
        "signature": sign(&payload)
    });
    let (status, accepted) = send(&state, "POST", "/v1/bridge/heartbeat", heartbeat.clone()).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(accepted["accepted"], true);

    let (status, _) = send(&state, "POST", "/v1/bridge/heartbeat", heartbeat).await;
    assert_eq!(status, StatusCode::BAD_REQUEST, "nonce replay must fail");

    let mut tampered = json!({
        "schemaVersion": "list.bridge-heartbeat.v1",
        "bridgeId": "bridge-test",
        "organizationId": "org-local",
        "version": "0.1.0",
        "sentAt": Utc::now(),
        "nonce": "nonce-fedcba9876543210",
        "systemsObserved": 999,
        "signature": sign(&payload)
    });
    tampered["signature"] = json!(sign(&payload));
    let (status, _) = send(&state, "POST", "/v1/bridge/heartbeat", tampered).await;
    assert_eq!(status, StatusCode::BAD_REQUEST, "tampering must fail");
}

#[tokio::test]
async fn isolated_bridge_evidence_requires_lifecycle_and_feeds_an_analyst_job() {
    let (_directory, state) = setup();
    let (status, discovered) = send(
        &state,
        "POST",
        "/v1/systems/discover",
        json!({
            "displayName": "KistMart POS98 isolated lab",
            "networkId": "network-perslis-test",
            "machineId": "win98-test",
            "operatingSystem": "Windows 98",
            "applications": ["KistMart POS98"],
            "bridgeId": "bridge-perslis-test"
        }),
    )
    .await;
    assert_eq!(status, StatusCode::CREATED);
    let system_id = discovered["id"].as_str().unwrap().to_owned();

    send(
        &state,
        "POST",
        &format!("/v1/systems/{system_id}/identify"),
        json!({
            "operatingSystem": "Windows 98",
            "applications": ["KistMart POS98"]
        }),
    )
    .await;

    let evidence = EvidenceV1 {
        schema_version: EVIDENCE_SCHEMA_V1.to_owned(),
        id: "bridge-evidence-kistmart-test".to_owned(),
        organization_id: "org-local".to_owned(),
        network_id: Some("network-perslis-test".to_owned()),
        machine_id: "win98-test".to_owned(),
        environment_id: Some("perslis-isolated-lab".to_owned()),
        application_id: Some("kistmart-pos98".to_owned()),
        source_system: system_id.clone(),
        source_kind: EvidenceSourceKind::Screen,
        original_location: Some("perslis://test/kistmart-export.png".to_owned()),
        observed_at: Utc::now(),
        captured_at: Utc::now(),
        content_hash: Some("a".repeat(64)),
        extraction_method: "perslis-isolated-artifact-v1".to_owned(),
        permissions_used: vec!["isolated-copy-read".to_owned()],
        read_only_status: ReadOnlyStatus::IsolatedCopy,
        write_occurred: false,
        confidence: 1.0,
        title: Some("KistMart inventory export proof".to_owned()),
        summary: Some("Windows 98 inventory export exists in the isolated lab.".to_owned()),
        project_ids: vec!["kistmart-pos98".to_owned()],
        person_ids: Vec::new(),
        topic_ids: vec!["inventory".to_owned(), "legacy".to_owned()],
        metadata: json!({"sourceStateChanged": false}),
    };

    let make_submission = |nonce: &str| {
        let mut submission = BridgeEvidenceSubmissionV1 {
            schema_version: BRIDGE_EVIDENCE_SUBMISSION_SCHEMA_V1.to_owned(),
            bridge_id: "bridge-perslis-test".to_owned(),
            system_id: system_id.clone(),
            issued_at: Utc::now(),
            nonce: nonce.to_owned(),
            evidence: evidence.clone(),
            signature: String::new(),
        };
        let digest = hex::encode(Sha256::digest(
            submission.canonical_evidence_json().as_bytes(),
        ));
        submission.signature = sign(&submission.signing_payload_with_digest(&digest));
        serde_json::to_value(submission).unwrap()
    };

    let (status, _) = send(
        &state,
        "POST",
        "/v1/bridge/evidence",
        make_submission("evidence-before-auth-0001"),
    )
    .await;
    assert_eq!(status, StatusCode::BAD_REQUEST);

    send(
        &state,
        "POST",
        &format!("/v1/systems/{system_id}/request-authorization"),
        json!({}),
    )
    .await;
    send(
        &state,
        "POST",
        &format!("/v1/systems/{system_id}/authorize"),
        json!({"observeOnly": true, "credentialReference": null}),
    )
    .await;

    let issued_at = Utc::now();
    let nonce = "isolated-receipt-00000001";
    let receipt_payload = format!(
        "list.readonly-receipt.v1\n{system_id}\nbridge-perslis-test\n{}\n{}\nsha256:unchanged\nsha256:unchanged\ntrue\ntrue\nisolated-copy",
        issued_at.to_rfc3339(),
        nonce
    );
    let (status, verified) = send(
        &state,
        "POST",
        "/v1/bridge/read-only-receipts",
        json!({
            "schemaVersion": "list.readonly-receipt.v1",
            "systemId": system_id,
            "bridgeId": "bridge-perslis-test",
            "issuedAt": issued_at,
            "nonce": nonce,
            "sourceStateBefore": "sha256:unchanged",
            "sourceStateAfter": "sha256:unchanged",
            "bridgeWriteGate": true,
            "denyUnknownOperations": true,
            "credentialMode": "isolated-copy",
            "signature": sign(&receipt_payload)
        }),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(verified["readOnlyStatus"], "isolated-copy");
    send(
        &state,
        "POST",
        &format!("/v1/systems/{system_id}/enable-extraction"),
        json!({}),
    )
    .await;

    let (status, accepted) = send(
        &state,
        "POST",
        "/v1/bridge/evidence",
        make_submission("evidence-after-auth-0001"),
    )
    .await;
    assert_eq!(status, StatusCode::CREATED);
    assert_eq!(accepted["sourceRecordsModified"], 0);

    let (status, duplicate) = send(
        &state,
        "POST",
        "/v1/bridge/evidence",
        make_submission("evidence-after-auth-0002"),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(duplicate["duplicate"], true);

    let (status, job) = send(
        &state,
        "POST",
        "/v1/jobs",
        json!({
            "question": "What does the KistMart Windows 98 inventory evidence show?",
            "systemIds": [system_id]
        }),
    )
    .await;
    assert_eq!(status, StatusCode::ACCEPTED);
    assert!(state.process_one().await.unwrap());
    let job_id = job["id"].as_str().unwrap();
    let (_, completed) = send(&state, "GET", &format!("/v1/jobs/{job_id}"), json!({})).await;
    assert_eq!(completed["status"], "complete-with-warnings");
    assert!(
        completed["warnings"]
            .as_array()
            .is_some_and(|items| !items.is_empty())
    );
    assert_eq!(completed["sourcesConsulted"], 1);
    assert!(
        completed["answer"]
            .as_str()
            .unwrap()
            .contains("Isolated-copy evidence: **1**")
    );
    let (_, job_evidence) = send(
        &state,
        "GET",
        &format!("/v1/jobs/{job_id}/evidence"),
        json!({}),
    )
    .await;
    assert_eq!(
        job_evidence[0]["sourceSystem"],
        json!(system_id),
        "explicitly selected systems must lead the evidence view"
    );
    assert_eq!(job_evidence[0]["readOnlyStatus"], "isolated-copy");
    assert_eq!(job_evidence[0]["contentHash"], "a".repeat(64));
    let (_, claims) = send(
        &state,
        "GET",
        &format!("/v1/jobs/{job_id}/claims"),
        json!({}),
    )
    .await;
    assert!(claims.as_array().unwrap().iter().any(|claim| {
        claim["statement"]
            .as_str()
            .is_some_and(|statement| statement.contains("KistMart inventory export proof"))
    }));
}
