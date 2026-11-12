use axum::{
    body::{Body, to_bytes},
    http::{Request, StatusCode},
};
use list_contracts::{JobStatus, QueryJobV1};
use list_core::{AppState, CoreConfig};
use rusqlite::Connection;
use serde_json::{Value, json};
use std::{fs, time::Duration};
use tempfile::TempDir;
use tower::ServiceExt;

fn setup() -> (TempDir, CoreConfig) {
    let directory = TempDir::new().unwrap();
    let indexed_file = directory.path().join("README.md");
    fs::write(
        &indexed_file,
        "# Kist Loop\n\nCaptain-style orchestration runtime with verified research loops.",
    )
    .unwrap();
    let catalog = directory.path().join("catalog.sqlite");
    let connection = Connection::open(&catalog).unwrap();
    connection
        .execute_batch(
            "CREATE TABLE entries(
                id INTEGER PRIMARY KEY,
                file_path TEXT NOT NULL,
                summary TEXT NOT NULL,
                why TEXT,
                tags TEXT,
                saved_at TEXT NOT NULL
             );",
        )
        .unwrap();
    connection
        .execute(
            "INSERT INTO entries VALUES(1,?1,?2,?3,?4,?5)",
            rusqlite::params![
                indexed_file.display().to_string(),
                "Captain-style orchestration runtime with verified research loops.",
                "project:kist-loop",
                "kist,runtime,evidence",
                "2026-08-11T12:00:00Z"
            ],
        )
        .unwrap();
    drop(connection);
    let config = CoreConfig {
        database_path: directory.path().join("core.sqlite"),
        legacy_catalog_path: Some(catalog),
        project_roots: Vec::new(),
        perslis_registry_path: None,
        bridge_shared_secret: None,
        bind: "127.0.0.1:0".to_owned(),
        worker_poll_interval: Duration::from_secs(1),
        preview_helper_path: std::path::PathBuf::from(env!("CARGO_BIN_EXE_list-core")),
    };
    (directory, config)
}

async fn response_json(response: axum::response::Response) -> Value {
    let bytes = to_bytes(response.into_body(), 1024 * 1024).await.unwrap();
    serde_json::from_slice(&bytes).unwrap()
}

#[tokio::test]
async fn direct_search_returns_read_only_evidence_without_creating_a_job() {
    let (_directory, config) = setup();
    let before = fs::read(config.legacy_catalog_path.as_ref().unwrap()).unwrap();
    let state = AppState::new(&config).unwrap();
    let response = state
        .router()
        .oneshot(
            Request::get("/v1/search?query=kist-loop&limit=20")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::OK);
    let result = response_json(response).await;
    assert_eq!(result["schemaVersion"], "list.search-response.v1");
    assert_eq!(result["sourceRecordsModified"], 0);
    assert!(
        result["evidence"][0]["originalLocation"]
            .as_str()
            .unwrap()
            .ends_with("README.md")
    );
    assert_eq!(result["evidence"][0]["writeOccurred"], false);
    assert_eq!(result["evidence"][0]["readOnlyStatus"], "verified");

    let jobs = state
        .router()
        .oneshot(Request::get("/v1/jobs").body(Body::empty()).unwrap())
        .await
        .unwrap();
    assert!(response_json(jobs).await.as_array().unwrap().is_empty());
    let after = fs::read(config.legacy_catalog_path.as_ref().unwrap()).unwrap();
    assert_eq!(before, after, "direct search must not modify source bytes");
}

#[tokio::test]
async fn selected_indexed_text_file_has_a_bounded_zero_write_preview() {
    let (directory, config) = setup();
    let indexed_file = directory.path().join("README.md");
    let before = fs::read(&indexed_file).unwrap();
    let state = AppState::new(&config).unwrap();

    let response = state
        .router()
        .oneshot(
            Request::post("/v1/files/preview")
                .header("content-type", "application/json")
                .body(Body::from(
                    json!({"location": indexed_file.display().to_string()}).to_string(),
                ))
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::OK);
    let preview = response_json(response).await;
    assert_eq!(preview["schemaVersion"], "list.file-preview.v1");
    assert_eq!(preview["status"], "available");
    assert_eq!(preview["sourceRecordsModified"], 0);
    assert_eq!(preview["permissionUsed"], "indexed-file-read");
    assert!(preview["excerpt"].as_str().unwrap().contains("Kist Loop"));
    assert_eq!(before, fs::read(&indexed_file).unwrap());

    let unindexed = state
        .router()
        .oneshot(
            Request::post("/v1/files/preview")
                .header("content-type", "application/json")
                .body(Body::from(
                    json!({"location": directory.path().join("secret.txt")}).to_string(),
                ))
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(unindexed.status(), StatusCode::BAD_REQUEST);
}

#[tokio::test]
async fn day_index_and_summary_preserve_source_bytes_and_report_zero_writes() {
    let (_directory, config) = setup();
    let catalog = config.legacy_catalog_path.as_ref().unwrap();
    let connection = Connection::open(catalog).unwrap();
    connection.execute_batch(
        "CREATE TABLE activity_events(\
            id INTEGER PRIMARY KEY,event_type TEXT,source TEXT,instance_id TEXT,occurred_at TEXT,\
            monotonic_seconds REAL,app TEXT,window_title TEXT,doc_path TEXT,project_path TEXT,\
            volume_path TEXT,idle_seconds REAL,inferred INTEGER DEFAULT 0,payload TEXT);\
         CREATE TABLE activity_heartbeats(source TEXT PRIMARY KEY,observed_at TEXT,status TEXT,permissions TEXT,details TEXT);",
    ).unwrap();
    for seconds in [0, 5, 10] {
        connection.execute(
            "INSERT INTO activity_events(event_type,source,instance_id,occurred_at,monotonic_seconds,app,idle_seconds,payload) VALUES('snapshot','list-native','n',?1,?2,'Terminal',0,'{}')",
            rusqlite::params![format!("2026-08-11T12:00:{seconds:02}"), seconds as f64],
        ).unwrap();
    }
    connection.execute(
        "INSERT INTO activity_heartbeats VALUES('list-native','2026-08-11T12:00:10','stopped','{}','{}')",
        [],
    ).unwrap();
    drop(connection);
    let before = fs::read(catalog).unwrap();
    let state = AppState::new(&config).unwrap();

    let index = state
        .clone()
        .router()
        .oneshot(
            Request::get("/v1/days?limit=30")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(index.status(), StatusCode::OK);
    let index = response_json(index).await;
    assert_eq!(index["schemaVersion"], "list.day-index.v1");
    assert_eq!(index["sourceRecordsModified"], 0);

    let summary = state
        .router()
        .oneshot(
            Request::get("/v1/days/2026-08-11")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(summary.status(), StatusCode::OK);
    let summary = response_json(summary).await;
    assert_eq!(summary["schemaVersion"], "list.day-summary.v1");
    assert_eq!(summary["receipt"]["sourceRecordsModified"], 0);
    assert_eq!(summary["receipt"]["observedSeconds"], 10);
    assert_eq!(summary["receipt"]["engagedSeconds"], 10);
    assert_eq!(
        before,
        fs::read(catalog).unwrap(),
        "day reads must not modify source bytes"
    );
}

#[tokio::test]
async fn durable_job_returns_grounded_evidence_without_mutating_source() {
    let (_directory, config) = setup();
    let before = fs::read(config.legacy_catalog_path.as_ref().unwrap()).unwrap();
    let state = AppState::new(&config).unwrap();

    let create = state
        .router()
        .oneshot(
            Request::post("/v1/jobs")
                .header("content-type", "application/json")
                .body(Body::from(
                    json!({"question": "Tell me about kist-loop"}).to_string(),
                ))
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(create.status(), StatusCode::ACCEPTED);
    let created: QueryJobV1 = serde_json::from_value(response_json(create).await).unwrap();

    assert!(state.process_one().await.unwrap());

    let completed_response = state
        .router()
        .oneshot(
            Request::get(format!("/v1/jobs/{}", created.id))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    let completed: QueryJobV1 =
        serde_json::from_value(response_json(completed_response).await).unwrap();
    assert_eq!(completed.status, JobStatus::Complete);
    assert_eq!(completed.records_examined, 1);
    assert_eq!(completed.evidence_ids.len(), 1);
    assert!(
        completed
            .answer
            .unwrap()
            .contains("Source records modified: **0**")
    );

    let evidence_response = state
        .router()
        .oneshot(
            Request::get(format!("/v1/jobs/{}/evidence", created.id))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    let evidence = response_json(evidence_response).await;
    assert!(
        evidence[0]["originalLocation"]
            .as_str()
            .unwrap()
            .ends_with("README.md")
    );
    assert_eq!(evidence[0]["writeOccurred"], false);
    assert_eq!(evidence[0]["readOnlyStatus"], "verified");

    let claims_response = state
        .router()
        .oneshot(
            Request::get(format!("/v1/jobs/{}/claims", created.id))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    let claims = response_json(claims_response).await;
    assert_eq!(claims.as_array().unwrap().len(), 2);
    assert_eq!(claims[0]["claimType"], "calculated");
    assert_eq!(claims[1]["claimType"], "direct");
    assert_eq!(claims[1]["evidenceIds"][0], evidence[0]["id"]);

    let evidence_by_id_response = state
        .router()
        .oneshot(
            Request::get(format!(
                "/v1/evidence/{}",
                evidence[0]["id"].as_str().unwrap()
            ))
            .body(Body::empty())
            .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(evidence_by_id_response.status(), StatusCode::OK);

    let audit_response = state
        .router()
        .oneshot(
            Request::get(format!("/v1/audit?jobId={}", created.id))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    let audit = response_json(audit_response).await;
    assert!(audit.as_array().unwrap().iter().any(|record| {
        record["action"] == "readonly.receipt" && record["details"]["sourceRecordsModified"] == 0
    }));

    let after = fs::read(config.legacy_catalog_path.as_ref().unwrap()).unwrap();
    assert_eq!(before, after, "source catalog bytes must not change");

    // A fresh process state sees the same completed job: the UI is not the queue.
    let restarted = AppState::new(&config).unwrap();
    let jobs_response = restarted
        .router()
        .oneshot(Request::get("/v1/jobs").body(Body::empty()).unwrap())
        .await
        .unwrap();
    let jobs = response_json(jobs_response).await;
    assert_eq!(jobs[0]["status"], "complete");
}

#[tokio::test]
async fn operate_mode_is_rejected_before_it_enters_the_queue() {
    let (_directory, config) = setup();
    let state = AppState::new(&config).unwrap();
    let response = state
        .router()
        .oneshot(
            Request::post("/v1/jobs")
                .header("content-type", "application/json")
                .body(Body::from(
                    json!({
                        "question": "change inventory",
                        "permissionPolicy": {
                            "mode": "operate",
                            "denyUnknownOperations": true,
                            "requireReadOnlyReceipt": true
                        }
                    })
                    .to_string(),
                ))
                .unwrap(),
        )
        .await
        .unwrap();
    // The wire contract reserves Operate for the future, but v1 rejects it at
    // ingress so it never enters the queue or reaches a source.
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    assert!(!state.process_one().await.unwrap());
    let jobs_response = state
        .router()
        .oneshot(Request::get("/v1/jobs").body(Body::empty()).unwrap())
        .await
        .unwrap();
    let jobs = response_json(jobs_response).await;
    assert_eq!(jobs.as_array().unwrap().len(), 0);
}

#[tokio::test]
async fn project_identifier_discovers_a_real_directory_and_primary_sources() {
    let (directory, mut config) = setup();
    let estate = directory.path().join("estate");
    let project = estate.join("kist-loops");
    fs::create_dir_all(&project).unwrap();
    fs::write(
        project.join("README.md"),
        "# Kist Loops\n\nKist Loops is the Captain-style orchestration runtime for durable research and verified execution.",
    )
    .unwrap();
    fs::write(
        project.join("Cargo.toml"),
        "[package]\nname = \"kist-loops\"\n",
    )
    .unwrap();
    config.project_roots = vec![estate];
    let state = AppState::new(&config).unwrap();

    let create = state
        .router()
        .oneshot(
            Request::post("/v1/jobs")
                .header("content-type", "application/json")
                .body(Body::from(
                    json!({"question": "Tell me about the kist-loop project and show its files"})
                        .to_string(),
                ))
                .unwrap(),
        )
        .await
        .unwrap();
    let created: QueryJobV1 = serde_json::from_value(response_json(create).await).unwrap();
    assert!(state.process_one().await.unwrap());

    let evidence_response = state
        .router()
        .oneshot(
            Request::get(format!("/v1/jobs/{}/evidence", created.id))
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    let evidence = response_json(evidence_response).await;
    assert_eq!(
        evidence[0]["originalLocation"],
        project.canonicalize().unwrap().display().to_string()
    );
    assert_eq!(evidence[0]["sourceSystem"], "local-project-estate");
    assert_eq!(evidence[0]["metadata"]["isDirectory"], true);
    let canonical_readme = project.canonicalize().unwrap().join("README.md");
    assert!(
        evidence
            .as_array()
            .unwrap()
            .iter()
            .any(|item| { item["originalLocation"] == canonical_readme.display().to_string() })
    );
}
