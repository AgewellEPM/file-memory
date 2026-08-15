mod api;
mod bridge_auth;
mod database;
mod day;
mod perslis_registry;
mod worker;

use anyhow::{Context, Result};
use axum::Router;
use chrono::{DateTime, Utc};
use database::Database;
use serde::Serialize;
use std::{path::PathBuf, sync::Arc, time::Duration};
use tokio::sync::Notify;

pub use worker::SearchSource;

pub fn preview_file_helper(location: &str) -> list_contracts::FilePreviewResponseV1 {
    worker::preview_helper(location)
}

#[derive(Clone, Debug)]
pub struct CoreConfig {
    pub database_path: PathBuf,
    pub legacy_catalog_path: Option<PathBuf>,
    pub project_roots: Vec<PathBuf>,
    pub perslis_registry_path: Option<PathBuf>,
    pub bridge_shared_secret: Option<String>,
    pub bind: String,
    pub worker_poll_interval: Duration,
    pub preview_helper_path: PathBuf,
}

impl CoreConfig {
    pub fn from_env() -> Result<Self> {
        let data_dir = std::env::var_os("LIST_CORE_DATA_DIR")
            .map(PathBuf::from)
            .unwrap_or_else(default_data_dir);
        let database_path = std::env::var_os("LIST_CORE_DATABASE")
            .map(PathBuf::from)
            .unwrap_or_else(|| data_dir.join("core.sqlite"));
        let legacy_catalog_path = std::env::var_os("LIST_LEGACY_CATALOG")
            .map(PathBuf::from)
            .or_else(|| Some(default_legacy_catalog()));
        let project_roots = std::env::var_os("LIST_PROJECT_ROOTS")
            .map(|raw| std::env::split_paths(&raw).collect())
            .unwrap_or_else(default_project_roots);
        let perslis_registry_path = std::env::var_os("LIST_PERSLIS_REGISTRY")
            .map(PathBuf::from)
            .or_else(|| Some(default_perslis_registry()));
        let bridge_shared_secret = load_bridge_secret();
        let bind = std::env::var("LIST_CORE_BIND").unwrap_or_else(|_| "127.0.0.1:47321".to_owned());
        let preview_helper_path = std::env::var_os("LIST_PREVIEW_HELPER")
            .map(PathBuf::from)
            .unwrap_or(std::env::current_exe()?);
        Ok(Self {
            database_path,
            legacy_catalog_path,
            project_roots,
            perslis_registry_path,
            bridge_shared_secret,
            bind,
            worker_poll_interval: Duration::from_millis(350),
            preview_helper_path,
        })
    }
}

fn default_data_dir() -> PathBuf {
    std::env::var_os("HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("."))
        .join(".list")
}

fn default_legacy_catalog() -> PathBuf {
    std::env::var_os("FILE_MEMORY_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            std::env::var_os("HOME")
                .map(PathBuf::from)
                .unwrap_or_else(|| PathBuf::from("."))
                .join(".file_memory")
        })
        .join("catalog.sqlite")
}

fn default_perslis_registry() -> PathBuf {
    std::env::var_os("HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("."))
        .join(".perslis/legacy-registry.json")
}

fn load_bridge_secret() -> Option<String> {
    std::env::var_os("LIST_BRIDGE_SECRET_FILE")
        .and_then(|path| std::fs::read_to_string(path).ok())
        .or_else(|| std::env::var("LIST_BRIDGE_SHARED_SECRET").ok())
        .map(|value| value.trim().to_owned())
        .filter(|value| value.len() >= 32)
}

fn default_project_roots() -> Vec<PathBuf> {
    // The permission-bearing collector records observed project paths in the
    // catalog. A background service walks only roots explicitly supplied by a
    // deployment after permission via LIST_PROJECT_ROOTS.
    Vec::new()
}

#[derive(Clone)]
pub struct AppState {
    database: Database,
    source: SearchSource,
    perslis_registry_path: Option<PathBuf>,
    bridge_auth: bridge_auth::BridgeAuthenticator,
    wake_worker: Arc<Notify>,
    pub(crate) preview_helper_path: PathBuf,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Health {
    pub service: &'static str,
    pub version: &'static str,
    pub status: &'static str,
    pub contract_versions: [&'static str; 12],
    pub legacy_catalog: SourceHealth,
    pub project_roots: Vec<String>,
    pub bridge: BridgeHealth,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SourceHealth {
    pub configured: bool,
    pub available: bool,
    pub mode: &'static str,
    pub path: Option<String>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct BridgeHealth {
    pub configured: bool,
    pub status: &'static str,
    pub bridge_id: Option<String>,
    pub last_heartbeat_at: Option<String>,
    pub systems_observed: u64,
    pub authenticated: bool,
}

impl AppState {
    pub fn new(config: &CoreConfig) -> Result<Self> {
        let database = Database::open(&config.database_path).with_context(|| {
            format!("open LIST core database {}", config.database_path.display())
        })?;
        if let Some(path) = config.perslis_registry_path.as_deref() {
            match perslis_registry::load(path) {
                Ok(systems) => {
                    for system in systems {
                        database.import_system(&system, "perslis-registry")?;
                    }
                }
                Err(error) => eprintln!("LIST Core could not import Perslis registry: {error:#}"),
            }
        }
        Ok(Self {
            database,
            source: SearchSource::new(
                config.legacy_catalog_path.clone(),
                config.project_roots.clone(),
            ),
            perslis_registry_path: config.perslis_registry_path.clone(),
            bridge_auth: bridge_auth::BridgeAuthenticator::new(config.bridge_shared_secret.clone()),
            wake_worker: Arc::new(Notify::new()),
            preview_helper_path: config.preview_helper_path.clone(),
        })
    }

    pub fn router(&self) -> Router {
        api::router(self.clone())
    }

    pub async fn process_one(&self) -> Result<bool> {
        worker::process_one(self).await
    }

    pub fn spawn_worker(&self, poll_interval: Duration) {
        worker::spawn(self.clone(), poll_interval);
    }

    pub fn health(&self) -> Health {
        let path = self.source.catalog_path();
        let bridge_status = self.database.latest_bridge_status().ok().flatten();
        let bridge_fresh = bridge_status.as_ref().is_some_and(|status| {
            DateTime::parse_from_rfc3339(&status.last_heartbeat_at)
                .map(|value| Utc::now() - value.with_timezone(&Utc) < chrono::Duration::seconds(90))
                .unwrap_or(false)
        });
        Health {
            service: "list-core",
            version: env!("CARGO_PKG_VERSION"),
            status: "ok",
            contract_versions: [
                list_contracts::EVENT_SCHEMA_V1,
                list_contracts::EVIDENCE_SCHEMA_V1,
                list_contracts::CLAIM_SCHEMA_V1,
                list_contracts::JOB_SCHEMA_V1,
                list_contracts::BRIDGE_SYSTEM_SCHEMA_V1,
                list_contracts::BRIDGE_HEARTBEAT_SCHEMA_V1,
                list_contracts::READONLY_RECEIPT_SCHEMA_V1,
                list_contracts::BRIDGE_EVIDENCE_SUBMISSION_SCHEMA_V1,
                list_contracts::SEARCH_RESPONSE_SCHEMA_V1,
                list_contracts::FILE_PREVIEW_SCHEMA_V1,
                list_contracts::DAY_INDEX_SCHEMA_V1,
                list_contracts::DAY_SUMMARY_SCHEMA_V1,
            ],
            legacy_catalog: SourceHealth {
                configured: path.is_some(),
                available: path.is_some_and(|candidate| candidate.is_file()),
                mode: "read-only",
                path: path.map(|candidate| candidate.display().to_string()),
            },
            project_roots: self
                .source
                .project_roots()
                .iter()
                .filter(|root| root.is_dir())
                .map(|root| root.display().to_string())
                .collect(),
            bridge: BridgeHealth {
                configured: self.bridge_auth.configured(),
                status: if bridge_fresh { "connected" } else { "offline" },
                bridge_id: bridge_status
                    .as_ref()
                    .map(|status| status.bridge_id.clone()),
                last_heartbeat_at: bridge_status
                    .as_ref()
                    .map(|status| status.last_heartbeat_at.clone()),
                systems_observed: bridge_status
                    .as_ref()
                    .map(|status| status.systems_observed)
                    .unwrap_or(0),
                authenticated: bridge_status
                    .as_ref()
                    .is_some_and(|status| status.authenticated),
            },
        }
    }

    pub(crate) fn registered_perslis_systems(&self) -> Result<Vec<list_contracts::BridgeSystemV1>> {
        let Some(path) = self.perslis_registry_path.as_deref() else {
            return Ok(Vec::new());
        };
        perslis_registry::load(path)
    }

    pub(crate) fn bridge_auth(&self) -> &bridge_auth::BridgeAuthenticator {
        &self.bridge_auth
    }
}

pub async fn serve(config: CoreConfig) -> Result<()> {
    serve_until(config, shutdown_signal()).await
}

pub async fn serve_until<F>(config: CoreConfig, shutdown: F) -> Result<()>
where
    F: std::future::Future<Output = ()> + Send + 'static,
{
    let state = AppState::new(&config)?;
    state.spawn_worker(config.worker_poll_interval);
    let listener = tokio::net::TcpListener::bind(&config.bind)
        .await
        .with_context(|| format!("bind LIST core on {}", config.bind))?;
    axum::serve(listener, state.router())
        .with_graceful_shutdown(shutdown)
        .await
        .context("serve LIST core")
}

async fn shutdown_signal() {
    let _ = tokio::signal::ctrl_c().await;
}
