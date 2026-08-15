use anyhow::{Context, Result, anyhow};
use chrono::{DateTime, Utc};
use hmac::{Hmac, Mac};
use list_contracts::{
    BRIDGE_EVIDENCE_SUBMISSION_SCHEMA_V1, BRIDGE_HEARTBEAT_SCHEMA_V1, BridgeEvidenceSubmissionV1,
    BridgeHeartbeatV1, BridgeSystemState, BridgeSystemV1, EvidenceSourceKind, EvidenceV1,
    READONLY_RECEIPT_SCHEMA_V1, ReadOnlyReceiptV1, ReadOnlyStatus,
};
use serde::Deserialize;
use serde_json::json;
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeMap,
    fs::{self, File},
    io::Read,
    path::{Path, PathBuf},
    time::Duration,
};
use uuid::Uuid;

type HmacSha256 = Hmac<Sha256>;

#[derive(Deserialize)]
struct Registry {
    #[serde(default)]
    systems: BTreeMap<String, serde_json::Value>,
}

struct BridgeConfig {
    core_url: String,
    bridge_id: String,
    organization_id: String,
    secret: String,
    registry_path: PathBuf,
}

struct ArtifactArgs {
    system_id: String,
    path: PathBuf,
    title: Option<String>,
    summary: Option<String>,
    application_id: Option<String>,
}

#[tokio::main]
async fn main() -> Result<()> {
    let config = BridgeConfig::from_env()?;
    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(15))
        .build()?;
    let arguments = std::env::args().skip(1).collect::<Vec<_>>();
    if arguments.first().map(String::as_str) == Some("ingest-isolated-artifact") {
        return ingest_isolated_artifact(&client, &config, parse_artifact_args(&arguments[1..])?)
            .await;
    }
    let once = arguments.iter().any(|argument| argument == "--once");
    heartbeat_loop(&client, &config, once).await
}

impl BridgeConfig {
    fn from_env() -> Result<Self> {
        let core_url =
            std::env::var("LIST_CORE_URL").unwrap_or_else(|_| "http://127.0.0.1:47321".to_owned());
        let bridge_id =
            std::env::var("LIST_BRIDGE_ID").unwrap_or_else(|_| "bridge-perslis-local".to_owned());
        let organization_id =
            std::env::var("LIST_ORGANIZATION_ID").unwrap_or_else(|_| "org-local".to_owned());
        let secret = load_secret()?;
        let registry_path = std::env::var_os("LIST_PERSLIS_REGISTRY")
            .map(PathBuf::from)
            .unwrap_or_else(|| default_home().join(".perslis/legacy-registry.json"));
        Ok(Self {
            core_url,
            bridge_id,
            organization_id,
            secret,
            registry_path,
        })
    }
}

async fn heartbeat_loop(client: &reqwest::Client, config: &BridgeConfig, once: bool) -> Result<()> {
    loop {
        let systems_observed = read_system_count(&config.registry_path)?;
        let mut heartbeat = BridgeHeartbeatV1 {
            schema_version: BRIDGE_HEARTBEAT_SCHEMA_V1.to_owned(),
            bridge_id: config.bridge_id.clone(),
            organization_id: config.organization_id.clone(),
            version: env!("CARGO_PKG_VERSION").to_owned(),
            sent_at: Utc::now(),
            nonce: Uuid::new_v4().to_string(),
            systems_observed,
            signature: String::new(),
        };
        heartbeat.signature = sign(&config.secret, &heartbeat.signing_payload());
        let response = client
            .post(format!("{}/v1/bridge/heartbeat", config.core_url))
            .json(&heartbeat)
            .send()
            .await
            .context("send authenticated bridge heartbeat")?;
        if !response.status().is_success() {
            return Err(response_error("LIST Core rejected bridge heartbeat", response).await);
        }
        if once {
            println!("{}", response.text().await?);
            return Ok(());
        }
        tokio::time::sleep(Duration::from_secs(30)).await;
    }
}

async fn ingest_isolated_artifact(
    client: &reqwest::Client,
    config: &BridgeConfig,
    args: ArtifactArgs,
) -> Result<()> {
    let path = args
        .path
        .canonicalize()
        .with_context(|| format!("resolve isolated artifact {}", args.path.display()))?;
    let metadata = fs::metadata(&path)
        .with_context(|| format!("inspect isolated artifact {}", path.display()))?;
    if !metadata.is_file() {
        return Err(anyhow!("isolated artifact must be a regular file"));
    }
    let system = get_system(client, config, &args.system_id).await?;
    if system.organization_id != config.organization_id {
        return Err(anyhow!("system belongs to a different organization"));
    }
    if !matches!(
        system.state,
        BridgeSystemState::Authorized
            | BridgeSystemState::ReadOnlyVerified
            | BridgeSystemState::AvailableForExtraction
    ) {
        return Err(anyhow!(
            "system must be explicitly authorized before isolated evidence ingestion; current state is {:?}",
            system.state
        ));
    }

    let before = hash_file(&path)?;
    let observed_at = metadata
        .modified()
        .map(DateTime::<Utc>::from)
        .unwrap_or_else(|_| Utc::now());
    let after = hash_file(&path)?;
    if before != after {
        return Err(anyhow!(
            "isolated artifact changed while being observed; ingestion denied"
        ));
    }

    let mut current = system;
    if current.state == BridgeSystemState::Authorized {
        current = submit_isolated_receipt(client, config, &current, &before).await?;
    }
    if current.state == BridgeSystemState::ReadOnlyVerified {
        current = enable_extraction(client, config, &current.id).await?;
    }
    if current.state != BridgeSystemState::AvailableForExtraction
        || current.read_only_status != ReadOnlyStatus::IsolatedCopy
    {
        return Err(anyhow!(
            "system is not available for isolated-copy extraction"
        ));
    }

    let source_kind = source_kind_for(&path);
    let title = args.title.unwrap_or_else(|| {
        path.file_name()
            .and_then(|name| name.to_str())
            .unwrap_or("Legacy evidence")
            .to_owned()
    });
    let summary = args.summary.unwrap_or_else(|| {
        format!(
            "Isolated {} artifact captured from {} without modifying its source.",
            source_kind_label(&source_kind),
            current.display_name
        )
    });
    let application_id = args.application_id.or_else(|| {
        current
            .applications
            .first()
            .map(|value| slug(value.as_str()))
    });
    let content_id = before.get(..16).unwrap_or(&before);
    let evidence = EvidenceV1 {
        schema_version: list_contracts::EVIDENCE_SCHEMA_V1.to_owned(),
        id: format!("bridge-evidence-{}-{content_id}", slug(&current.machine_id)),
        organization_id: current.organization_id.clone(),
        network_id: Some(current.network_id.clone()),
        machine_id: current.machine_id.clone(),
        environment_id: Some("perslis-isolated-lab".to_owned()),
        application_id,
        source_system: current.id.clone(),
        source_kind,
        original_location: Some(path.display().to_string()),
        observed_at,
        captured_at: Utc::now(),
        content_hash: Some(before.clone()),
        extraction_method: "perslis-isolated-artifact-v1".to_owned(),
        permissions_used: vec!["isolated-copy-read".to_owned()],
        read_only_status: ReadOnlyStatus::IsolatedCopy,
        write_occurred: false,
        confidence: 1.0,
        title: Some(title),
        summary: Some(summary),
        project_ids: vec!["perslis-legacy-lab".to_owned()],
        person_ids: Vec::new(),
        topic_ids: vec!["legacy".to_owned(), "isolated-copy".to_owned()],
        metadata: json!({
            "byteCount": metadata.len(),
            "sourceStateBefore": format!("sha256:{before}"),
            "sourceStateAfter": format!("sha256:{after}"),
            "sourceStateChanged": false,
            "bridgeWriteGate": true,
            "denyUnknownOperations": true,
            "artifactBytesTransferred": false,
        }),
    };
    evidence.validate()?;
    let mut submission = BridgeEvidenceSubmissionV1 {
        schema_version: BRIDGE_EVIDENCE_SUBMISSION_SCHEMA_V1.to_owned(),
        bridge_id: config.bridge_id.clone(),
        system_id: current.id.clone(),
        issued_at: Utc::now(),
        nonce: Uuid::new_v4().to_string(),
        evidence,
        signature: String::new(),
    };
    let digest = hex::encode(Sha256::digest(
        submission.canonical_evidence_json().as_bytes(),
    ));
    submission.signature = sign(
        &config.secret,
        &submission.signing_payload_with_digest(&digest),
    );
    let response = client
        .post(format!("{}/v1/bridge/evidence", config.core_url))
        .json(&submission)
        .send()
        .await
        .context("submit authenticated isolated evidence")?;
    if !response.status().is_success() {
        return Err(response_error("LIST Core rejected bridge evidence", response).await);
    }
    println!("{}", response.text().await?);
    Ok(())
}

async fn submit_isolated_receipt(
    client: &reqwest::Client,
    config: &BridgeConfig,
    system: &BridgeSystemV1,
    hash: &str,
) -> Result<BridgeSystemV1> {
    let state = format!("sha256:{hash}");
    let mut receipt = ReadOnlyReceiptV1 {
        schema_version: READONLY_RECEIPT_SCHEMA_V1.to_owned(),
        system_id: system.id.clone(),
        bridge_id: config.bridge_id.clone(),
        issued_at: Utc::now(),
        nonce: Uuid::new_v4().to_string(),
        source_state_before: state.clone(),
        source_state_after: state,
        bridge_write_gate: true,
        deny_unknown_operations: true,
        credential_mode: "isolated-copy".to_owned(),
        signature: String::new(),
    };
    receipt.signature = sign(&config.secret, &receipt.signing_payload());
    let response = client
        .post(format!("{}/v1/bridge/read-only-receipts", config.core_url))
        .json(&receipt)
        .send()
        .await
        .context("submit isolated-copy receipt")?;
    parse_success("LIST Core rejected isolated-copy receipt", response).await
}

async fn enable_extraction(
    client: &reqwest::Client,
    config: &BridgeConfig,
    system_id: &str,
) -> Result<BridgeSystemV1> {
    let response = client
        .post(format!(
            "{}/v1/systems/{system_id}/enable-extraction",
            config.core_url
        ))
        .json(&json!({}))
        .send()
        .await
        .context("enable extraction after read-only verification")?;
    parse_success("LIST Core rejected extraction enablement", response).await
}

async fn get_system(
    client: &reqwest::Client,
    config: &BridgeConfig,
    system_id: &str,
) -> Result<BridgeSystemV1> {
    let response = client
        .get(format!("{}/v1/systems/{system_id}", config.core_url))
        .send()
        .await
        .context("load authorized system")?;
    parse_success("LIST Core could not load the system", response).await
}

async fn parse_success<T: serde::de::DeserializeOwned>(
    message: &str,
    response: reqwest::Response,
) -> Result<T> {
    if !response.status().is_success() {
        return Err(response_error(message, response).await);
    }
    response.json().await.context("decode LIST Core response")
}

async fn response_error(message: &str, response: reqwest::Response) -> anyhow::Error {
    anyhow!(
        "{message}: {} {}",
        response.status(),
        response.text().await.unwrap_or_default()
    )
}

fn parse_artifact_args(arguments: &[String]) -> Result<ArtifactArgs> {
    let mut system_id = None;
    let mut path = None;
    let mut title = None;
    let mut summary = None;
    let mut application_id = None;
    let mut index = 0;
    while index < arguments.len() {
        let flag = arguments[index].as_str();
        let value = arguments
            .get(index + 1)
            .ok_or_else(|| anyhow!("{flag} requires a value"))?
            .clone();
        match flag {
            "--system-id" => system_id = Some(value),
            "--path" => path = Some(PathBuf::from(value)),
            "--title" => title = Some(value),
            "--summary" => summary = Some(value),
            "--application-id" => application_id = Some(value),
            other => return Err(anyhow!("unknown ingest option: {other}")),
        }
        index += 2;
    }
    Ok(ArtifactArgs {
        system_id: system_id.context("--system-id is required")?,
        path: path.context("--path is required")?,
        title,
        summary,
        application_id,
    })
}

fn load_secret() -> Result<String> {
    let value = if let Some(path) = std::env::var_os("LIST_BRIDGE_SECRET_FILE") {
        fs::read_to_string(&path)
            .with_context(|| format!("read bridge secret file {}", PathBuf::from(path).display()))?
    } else {
        std::env::var("LIST_BRIDGE_SHARED_SECRET")
            .context("LIST_BRIDGE_SECRET_FILE or LIST_BRIDGE_SHARED_SECRET is required")?
    };
    let secret = value.trim().to_owned();
    if secret.len() < 32 {
        return Err(anyhow!("bridge secret must contain at least 32 characters"));
    }
    Ok(secret)
}

fn read_system_count(path: &PathBuf) -> Result<u64> {
    if !path.is_file() {
        return Ok(0);
    }
    let registry: Registry = serde_json::from_slice(
        &fs::read(path).with_context(|| format!("read {}", path.display()))?,
    )?;
    Ok(registry.systems.len() as u64)
}

fn hash_file(path: &Path) -> Result<String> {
    let mut file = File::open(path).with_context(|| format!("read {}", path.display()))?;
    let mut hasher = Sha256::new();
    let mut buffer = [0_u8; 64 * 1024];
    loop {
        let read = file.read(&mut buffer)?;
        if read == 0 {
            break;
        }
        hasher.update(&buffer[..read]);
    }
    Ok(hex::encode(hasher.finalize()))
}

fn source_kind_for(path: &Path) -> EvidenceSourceKind {
    match path
        .extension()
        .and_then(|extension| extension.to_str())
        .map(str::to_lowercase)
        .as_deref()
    {
        Some("png" | "jpg" | "jpeg" | "gif" | "webp" | "bmp") => EvidenceSourceKind::Screen,
        Some("csv" | "json" | "jsonl" | "xml") => EvidenceSourceKind::Record,
        _ => EvidenceSourceKind::File,
    }
}

fn source_kind_label(kind: &EvidenceSourceKind) -> &'static str {
    match kind {
        EvidenceSourceKind::Screen => "screen",
        EvidenceSourceKind::Record => "record",
        EvidenceSourceKind::File => "file",
        EvidenceSourceKind::Event => "event",
        EvidenceSourceKind::Conversation => "conversation",
        EvidenceSourceKind::Calculation => "calculation",
    }
}

fn slug(value: &str) -> String {
    value
        .chars()
        .map(|character| {
            if character.is_ascii_alphanumeric() {
                character.to_ascii_lowercase()
            } else {
                '-'
            }
        })
        .collect::<String>()
        .split('-')
        .filter(|part| !part.is_empty())
        .collect::<Vec<_>>()
        .join("-")
}

fn default_home() -> PathBuf {
    std::env::var_os("HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("."))
}

fn sign(secret: &str, payload: &str) -> String {
    let mut mac =
        HmacSha256::new_from_slice(secret.as_bytes()).expect("HMAC accepts arbitrary key sizes");
    mac.update(payload.as_bytes());
    hex::encode(mac.finalize().into_bytes())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn artifact_arguments_fail_closed() {
        assert!(parse_artifact_args(&[]).is_err());
        assert!(parse_artifact_args(&["--system-id".to_owned(), "system-1".to_owned()]).is_err());
    }

    #[test]
    fn source_kinds_are_deterministic() {
        assert!(matches!(
            source_kind_for(Path::new("proof.PNG")),
            EvidenceSourceKind::Screen
        ));
        assert!(matches!(
            source_kind_for(Path::new("inventory.csv")),
            EvidenceSourceKind::Record
        ));
    }
}
