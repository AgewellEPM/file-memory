//! Sandboxed Mac App Store build of LIST.
//!
//! What this binary deliberately does NOT contain: the `list-core` daemon,
//! the activity collector, VM/QMP/VNC control, desktop observation, shell
//! execution, or a self-updater. Those live in the full LIST Desktop, which
//! ships as a notarized download from perslis.com. This app catalogs folders
//! the user picks, answers questions through the Perslis-hosted AI lane, and
//! points at LIST Desktop for everything else.

mod bookmarks;
mod catalog;
mod perslis;
mod secrets;
mod store;

use chrono::{DateTime, Utc};
use list_contracts::{
    PERSLIS_AI_ASK_REQUEST_SCHEMA_V1, PERSLIS_AI_MAX_QUESTION_CHARACTERS,
    PERSLIS_AI_SESSION_REQUEST_SCHEMA_V1, PERSLIS_AI_STORE_CLIENT_APP, PerslisAiAskRequestV1,
    PerslisAiClientPlatform, PerslisAiClientV1, PerslisAiDataPolicyV1, PerslisAiErrorCode,
    PerslisAiLimitsV1, PerslisAiReferenceV1, PerslisAiSessionRequestV1, PerslisAiSessionV1,
    PerslisAiTurnV1, PerslisAiUsageV1,
};
use perslis::{PerslisClient, PerslisError};
use secrets::{KEY_ACCESS_CODE, KEY_SESSION, SecretStore};
use serde::Serialize;
use std::path::PathBuf;
use std::sync::Mutex;
use store::{FolderRecord, ItemRecord, SETTING_ENDPOINT, Store};
use tauri::{AppHandle, Manager, State};
use tauri_plugin_dialog::DialogExt;
use tauri_plugin_opener::OpenerExt;

/// Where the full LIST Desktop lives. The store app only ever opens this
/// exact page; it never downloads or executes anything itself.
pub const DESKTOP_AGENT_URL: &str = "https://perslis.com/list/desktop";
/// LIST Desktop's local service, probed read-only to show whether it is
/// installed. Loopback client connections are permitted inside the sandbox.
const DESKTOP_AGENT_HEALTH_URL: &str = "http://127.0.0.1:47321/v1/health";

/// Pre-Keychain builds kept these in the catalog database; they are moved to
/// the secret store once on startup and never written there again.
const LEGACY_SETTING_ACCESS_CODE: &str = "access_code";
const LEGACY_SETTING_SESSION: &str = "session_json";

pub struct AppState {
    store: Mutex<Store>,
    perslis: Mutex<PerslisClient>,
    secrets: Box<dyn SecretStore>,
    data_dir: PathBuf,
}

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct CommandError {
    pub code: String,
    pub message: String,
    pub retryable: bool,
}

impl CommandError {
    fn new(code: &str, message: impl Into<String>) -> Self {
        Self {
            code: code.to_owned(),
            message: message.into(),
            retryable: false,
        }
    }
}

impl From<PerslisError> for CommandError {
    fn from(error: PerslisError) -> Self {
        Self {
            code: error.code().to_owned(),
            message: error.to_string(),
            retryable: error.retryable(),
        }
    }
}

impl From<rusqlite::Error> for CommandError {
    fn from(error: rusqlite::Error) -> Self {
        Self::new("storage", format!("local catalog error: {error}"))
    }
}

impl<T> From<std::sync::PoisonError<T>> for CommandError {
    fn from(_: std::sync::PoisonError<T>) -> Self {
        Self::new("storage", "local catalog lock was poisoned; restart LIST")
    }
}

fn secret_error(message: String) -> CommandError {
    CommandError::new("secrets", message)
}

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct LibraryView {
    pub folders: Vec<FolderRecord>,
    pub item_total: u64,
    pub data_dir: String,
}

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ItemPage {
    pub items: Vec<ItemRecord>,
    pub total: u64,
    pub limit: usize,
    pub offset: usize,
}

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SessionStatus {
    pub connected: bool,
    pub has_access_code: bool,
    pub endpoint: String,
    pub installation_id: String,
    pub model: Option<String>,
    pub expires_at: Option<DateTime<Utc>>,
    pub limits: Option<PerslisAiLimitsV1>,
    pub data_policy: Option<PerslisAiDataPolicyV1>,
}

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct AskResult {
    pub answer: String,
    pub model: String,
    pub references: Vec<PerslisAiReferenceV1>,
    pub usage: PerslisAiUsageV1,
    pub warnings: Vec<String>,
}

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DesktopAgentStatus {
    pub reachable: bool,
    pub detail: String,
    pub download_url: String,
}

fn stored_session(secrets: &dyn SecretStore) -> Result<Option<PerslisAiSessionV1>, CommandError> {
    let Some(raw) = secrets.get(KEY_SESSION).map_err(secret_error)? else {
        return Ok(None);
    };
    match serde_json::from_str::<PerslisAiSessionV1>(&raw) {
        Ok(session) if session.validate().is_ok() => Ok(Some(session)),
        _ => {
            secrets.delete(KEY_SESSION).map_err(secret_error)?;
            Ok(None)
        }
    }
}

fn session_status(
    store: &Store,
    secrets: &dyn SecretStore,
    endpoint: &str,
) -> Result<SessionStatus, CommandError> {
    let session = stored_session(secrets)?.filter(|session| session.is_live_at(Utc::now()));
    Ok(SessionStatus {
        connected: session.is_some(),
        has_access_code: secrets.get(KEY_ACCESS_CODE).map_err(secret_error)?.is_some(),
        endpoint: endpoint.to_owned(),
        installation_id: store.installation_id()?,
        model: session.as_ref().map(|session| session.model.clone()),
        expires_at: session.as_ref().map(|session| session.expires_at),
        limits: session.as_ref().map(|session| session.limits),
        data_policy: session.as_ref().map(|session| session.data_policy.clone()),
    })
}

fn platform() -> PerslisAiClientPlatform {
    if cfg!(target_os = "macos") {
        PerslisAiClientPlatform::Macos
    } else if cfg!(target_os = "windows") {
        PerslisAiClientPlatform::Windows
    } else {
        PerslisAiClientPlatform::Linux
    }
}

fn session_request(installation_id: String, access_code: String) -> PerslisAiSessionRequestV1 {
    PerslisAiSessionRequestV1 {
        schema_version: PERSLIS_AI_SESSION_REQUEST_SCHEMA_V1.to_owned(),
        installation_id,
        access_code,
        client: PerslisAiClientV1 {
            app: PERSLIS_AI_STORE_CLIENT_APP.to_owned(),
            version: env!("CARGO_PKG_VERSION").to_owned(),
            platform: platform(),
        },
    }
}

/// Open (or renew) a session with the stored access code and persist it.
async fn renew_session(state: &AppState) -> Result<PerslisAiSessionV1, CommandError> {
    let (client, request) = {
        let store = state.store.lock()?;
        let access_code = state
            .secrets
            .get(KEY_ACCESS_CODE)
            .map_err(secret_error)?
            .ok_or_else(|| CommandError::new("access-code-required", "Enter your Perslis access code in Settings first."))?;
        let request = session_request(store.installation_id()?, access_code);
        (state.perslis.lock()?.clone(), request)
    };
    let session = client.open_session(&request).await?;
    let encoded = serde_json::to_string(&session).map_err(|error| CommandError::new("storage", error.to_string()))?;
    state.secrets.set(KEY_SESSION, &encoded).map_err(secret_error)?;
    Ok(session)
}

#[tauri::command]
fn library(state: State<'_, AppState>) -> Result<LibraryView, CommandError> {
    let store = state.store.lock()?;
    Ok(LibraryView {
        folders: store.folders()?,
        item_total: store.item_count(None, None)?,
        data_dir: state.data_dir.display().to_string(),
    })
}

#[tauri::command]
fn items(
    state: State<'_, AppState>,
    folder: Option<String>,
    query: Option<String>,
    limit: Option<usize>,
    offset: Option<usize>,
) -> Result<ItemPage, CommandError> {
    let limit = limit.unwrap_or(200).clamp(1, 1000);
    let offset = offset.unwrap_or(0);
    let store = state.store.lock()?;
    Ok(ItemPage {
        items: store.items(folder.as_deref(), query.as_deref(), limit, offset)?,
        total: store.item_count(folder.as_deref(), query.as_deref())?,
        limit,
        offset,
    })
}

fn folder_name(path: &std::path::Path) -> String {
    path.file_name()
        .map(|name| name.to_string_lossy().into_owned())
        .filter(|name| !name.is_empty())
        .unwrap_or_else(|| path.display().to_string())
}

fn scan_error(error: std::io::Error) -> CommandError {
    match error.kind() {
        std::io::ErrorKind::PermissionDenied => CommandError::new(
            "folder-access-expired",
            "macOS no longer grants LIST access to this folder. Add it again to rescan.",
        ),
        std::io::ErrorKind::NotFound => {
            CommandError::new("folder-missing", "This folder no longer exists.")
        }
        _ => CommandError::new("scan-failed", format!("could not read the folder: {error}")),
    }
}

/// Scan a folder on a blocking thread. When a bookmark is given, the scoped
/// access it grants is opened and closed on that same thread; a stale
/// bookmark is re-minted and returned so the caller can store it.
async fn scan_with_bookmark(
    path: PathBuf,
    bookmark: Option<Vec<u8>>,
) -> Result<(catalog::Scan, Option<Vec<u8>>), CommandError> {
    tauri::async_runtime::spawn_blocking(move || {
        let access = bookmark.as_deref().and_then(|bytes| match bookmarks::resolve(bytes) {
            Ok(access) => Some(access),
            Err(error) => {
                eprintln!("LIST: bookmark did not resolve, falling back to the stored path: {error}");
                None
            }
        });
        let scan_path = access.as_ref().map(|access| access.path.clone()).unwrap_or(path);
        let scan = catalog::scan_folder(&scan_path).map_err(scan_error)?;
        let refreshed = match access.as_ref() {
            Some(access) if access.stale => bookmarks::create(&scan_path).ok(),
            _ => None,
        };
        drop(access);
        Ok((scan, refreshed))
    })
    .await
    .map_err(|error| CommandError::new("scan-failed", error.to_string()))?
}

#[tauri::command]
async fn add_folder(
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<Option<FolderRecord>, CommandError> {
    let dialog = app.dialog().file().set_title("Choose a folder for LIST to catalog");
    let picked = tauri::async_runtime::spawn_blocking(move || dialog.blocking_pick_folder())
        .await
        .map_err(|error| CommandError::new("dialog", error.to_string()))?;
    let Some(picked) = picked else {
        return Ok(None);
    };
    let picked_path = picked
        .into_path()
        .map_err(|error| CommandError::new("dialog", error.to_string()))?;
    // Canonical form so an alias, symlink, or case variant of a folder that
    // is already in the library updates that entry instead of duplicating it.
    let path = picked_path.canonicalize().unwrap_or(picked_path);
    let bookmark_path = path.clone();
    // Mint the bookmark while the open-panel grant is fresh; failure only
    // means access lasts for this launch.
    let bookmark = tauri::async_runtime::spawn_blocking(move || bookmarks::create(&bookmark_path))
        .await
        .map_err(|error| CommandError::new("scan-failed", error.to_string()))?
        .map_err(|error| eprintln!("LIST: could not keep access to the folder across launches: {error}"))
        .ok();
    let (scan, _) = scan_with_bookmark(path.clone(), None).await?;
    let mut store = state.store.lock()?;
    let existing = store
        .folders()?
        .into_iter()
        .find(|folder| folder.path == path.display().to_string());
    let id = existing
        .map(|folder| folder.id)
        .unwrap_or_else(|| format!("f-{}", uuid::Uuid::new_v4()));
    let record = store.replace_folder_scan(
        &id,
        &folder_name(&path),
        &path.display().to_string(),
        &scan,
        bookmark.as_deref(),
    )?;
    Ok(Some(record))
}

#[tauri::command]
async fn rescan_folder(
    state: State<'_, AppState>,
    id: String,
) -> Result<FolderRecord, CommandError> {
    let (folder, bookmark) = {
        let store = state.store.lock()?;
        let folder = store
            .folder(&id)?
            .ok_or_else(|| CommandError::new("folder-missing", "This folder is not in your library."))?;
        (folder.clone(), store.folder_bookmark(&folder.id)?)
    };
    let (scan, refreshed) = scan_with_bookmark(PathBuf::from(&folder.path), bookmark).await?;
    let mut store = state.store.lock()?;
    Ok(store.replace_folder_scan(
        &folder.id,
        &folder.name,
        &folder.path,
        &scan,
        refreshed.as_deref(),
    )?)
}

#[tauri::command]
fn remove_folder(state: State<'_, AppState>, id: String) -> Result<bool, CommandError> {
    let store = state.store.lock()?;
    Ok(store.remove_folder(&id)?)
}

#[tauri::command]
fn perslis_status(state: State<'_, AppState>) -> Result<SessionStatus, CommandError> {
    let store = state.store.lock()?;
    let endpoint = state.perslis.lock()?.base_url().to_owned();
    session_status(&store, state.secrets.as_ref(), &endpoint)
}

#[tauri::command]
async fn connect(
    state: State<'_, AppState>,
    access_code: String,
) -> Result<SessionStatus, CommandError> {
    let access_code = access_code.trim().to_owned();
    if access_code.chars().count() < list_contracts::PERSLIS_AI_MIN_ACCESS_CODE_CHARACTERS {
        return Err(CommandError::new(
            "access-code-required",
            "That access code is too short.",
        ));
    }
    state.secrets.set(KEY_ACCESS_CODE, &access_code).map_err(secret_error)?;
    state.secrets.delete(KEY_SESSION).map_err(secret_error)?;
    if let Err(error) = renew_session(&state).await {
        if error.code == "access-code-required" || error.code == "unauthorized" {
            state.secrets.delete(KEY_ACCESS_CODE).map_err(secret_error)?;
        }
        return Err(error);
    }
    let store = state.store.lock()?;
    let endpoint = state.perslis.lock()?.base_url().to_owned();
    session_status(&store, state.secrets.as_ref(), &endpoint)
}

#[tauri::command]
fn disconnect(state: State<'_, AppState>) -> Result<SessionStatus, CommandError> {
    state.secrets.delete(KEY_ACCESS_CODE).map_err(secret_error)?;
    state.secrets.delete(KEY_SESSION).map_err(secret_error)?;
    let store = state.store.lock()?;
    let endpoint = state.perslis.lock()?.base_url().to_owned();
    session_status(&store, state.secrets.as_ref(), &endpoint)
}

/// Point the client at a loopback endpoint for local end-to-end runs. The
/// allow-list in `perslis::endpoint_is_allowed` rejects everything else.
#[tauri::command]
fn set_endpoint(state: State<'_, AppState>, base_url: String) -> Result<SessionStatus, CommandError> {
    let base_url = base_url.trim().trim_end_matches('/').to_owned();
    let client = PerslisClient::new(&base_url)?;
    let store = state.store.lock()?;
    store.set_setting(SETTING_ENDPOINT, Some(&base_url))?;
    state.secrets.delete(KEY_SESSION).map_err(secret_error)?;
    *state.perslis.lock()? = client;
    session_status(&store, state.secrets.as_ref(), &base_url)
}

#[tauri::command]
async fn ask(
    state: State<'_, AppState>,
    question: String,
    conversation: Vec<PerslisAiTurnV1>,
) -> Result<AskResult, CommandError> {
    let question = question.trim().to_owned();
    if question.is_empty() {
        return Err(CommandError::new("invalid-request", "Ask something first."));
    }
    if question.chars().count() > PERSLIS_AI_MAX_QUESTION_CHARACTERS {
        return Err(CommandError::new(
            "invalid-request",
            format!("Questions are limited to {PERSLIS_AI_MAX_QUESTION_CHARACTERS} characters."),
        ));
    }
    // Last 12 turns, each cut to the contract's turn length, so a long earlier
    // answer can never make the next question invalid.
    let trimmed_conversation = list_contracts::conversation_window(conversation);
    let (client, catalog) = {
        let store = state.store.lock()?;
        (state.perslis.lock()?.clone(), store.catalog_projection()?)
    };
    if catalog.folders.is_empty() {
        return Err(CommandError::new(
            "no-catalog",
            "Add a folder to your library before asking about it.",
        ));
    }
    let token = match stored_session(state.secrets.as_ref())?
        .filter(|session| session.is_live_at(Utc::now()))
    {
        Some(session) => session.token,
        None => renew_session(&state).await?.token,
    };
    let request = PerslisAiAskRequestV1 {
        schema_version: PERSLIS_AI_ASK_REQUEST_SCHEMA_V1.to_owned(),
        request_id: uuid::Uuid::new_v4().to_string(),
        question,
        catalog,
        conversation: trimmed_conversation,
    };
    let answer = match client.ask(&token, &request).await {
        Ok(answer) => answer,
        Err(PerslisError::Api(error)) if error.code == PerslisAiErrorCode::SessionExpired => {
            let renewed = renew_session(&state).await?;
            client.ask(&renewed.token, &request).await?
        }
        Err(error) => return Err(error.into()),
    };
    Ok(AskResult {
        answer: answer.answer,
        model: answer.model,
        references: answer.references,
        usage: answer.usage,
        warnings: answer.warnings,
    })
}

#[tauri::command]
async fn desktop_agent_status() -> Result<DesktopAgentStatus, CommandError> {
    let http = reqwest::Client::builder()
        .timeout(std::time::Duration::from_millis(1500))
        .build()
        .map_err(|error| CommandError::new("transport", error.to_string()))?;
    let reachable = match http.get(DESKTOP_AGENT_HEALTH_URL).send().await {
        Ok(response) => response.status().is_success(),
        Err(_) => false,
    };
    Ok(DesktopAgentStatus {
        reachable,
        detail: if reachable {
            "LIST Desktop is running on this Mac.".to_owned()
        } else {
            "LIST Desktop is not running here. It is a separate, free download.".to_owned()
        },
        download_url: DESKTOP_AGENT_URL.to_owned(),
    })
}

#[tauri::command]
fn open_desktop_agent_page(app: AppHandle) -> Result<(), CommandError> {
    app.opener()
        .open_url(DESKTOP_AGENT_URL, None::<&str>)
        .map_err(|error| CommandError::new("opener", error.to_string()))
}

/// Move secrets a pre-Keychain build left in the catalog database into the
/// secret store, then erase them there. Best effort and idempotent.
fn migrate_legacy_secrets(store: &Store, secrets: &dyn SecretStore) -> Result<(), Box<dyn std::error::Error>> {
    for (legacy, key) in [
        (LEGACY_SETTING_ACCESS_CODE, KEY_ACCESS_CODE),
        (LEGACY_SETTING_SESSION, KEY_SESSION),
    ] {
        if let Some(value) = store.setting(legacy)? {
            if secrets.get(key)?.is_none() {
                secrets.set(key, &value)?;
            }
            store.set_setting(legacy, None)?;
        }
    }
    Ok(())
}

fn build_state(
    data_dir: PathBuf,
    secrets: Box<dyn SecretStore>,
) -> Result<AppState, Box<dyn std::error::Error>> {
    std::fs::create_dir_all(&data_dir)?;
    let store = Store::open(&data_dir.join("list-store.sqlite"))?;
    migrate_legacy_secrets(&store, secrets.as_ref())?;
    let endpoint = store
        .setting(SETTING_ENDPOINT)?
        .filter(|endpoint| perslis::endpoint_is_allowed(endpoint))
        .unwrap_or_else(|| perslis::PRODUCTION_BASE_URL.to_owned());
    let client = PerslisClient::new(&endpoint)?;
    Ok(AppState {
        store: Mutex::new(store),
        perslis: Mutex::new(client),
        secrets,
        data_dir,
    })
}

fn platform_secret_store() -> Box<dyn SecretStore> {
    #[cfg(target_os = "macos")]
    {
        Box::new(secrets::KeychainStore::new(secrets::SERVICE))
    }
    #[cfg(not(target_os = "macos"))]
    {
        Box::new(secrets::MemoryStore::default())
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .setup(|app| {
            let data_dir = app.path().app_data_dir()?;
            let state = build_state(data_dir, platform_secret_store())?;
            app.manage(state);
            if let Some(window) = app.get_webview_window("main") {
                window.show()?;
                window.set_focus()?;
            }
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            library,
            items,
            add_folder,
            rescan_folder,
            remove_folder,
            perslis_status,
            connect,
            disconnect,
            set_endpoint,
            ask,
            desktop_agent_status,
            open_desktop_agent_page
        ])
        .run(tauri::generate_context!())
        .expect("error while running LIST");
}

#[cfg(test)]
mod tests {
    use super::*;
    use secrets::MemoryStore;

    fn scratch() -> PathBuf {
        std::env::temp_dir().join(format!("list-store-state-{}", uuid::Uuid::new_v4()))
    }

    #[test]
    fn state_defaults_to_the_production_endpoint_and_ignores_disallowed_overrides() {
        let dir = scratch();
        let state = build_state(dir.clone(), Box::new(MemoryStore::default())).expect("state");
        assert_eq!(state.perslis.lock().unwrap().base_url(), perslis::PRODUCTION_BASE_URL);
        state
            .store
            .lock()
            .unwrap()
            .set_setting(SETTING_ENDPOINT, Some("https://evil.example"))
            .unwrap();
        drop(state);
        let reopened = build_state(dir.clone(), Box::new(MemoryStore::default())).expect("state");
        assert_eq!(reopened.perslis.lock().unwrap().base_url(), perslis::PRODUCTION_BASE_URL);
        std::fs::remove_dir_all(dir).ok();
    }

    #[test]
    fn session_status_is_disconnected_without_a_stored_session() {
        let store = Store::open_in_memory().unwrap();
        let secrets = MemoryStore::default();
        let status = session_status(&store, &secrets, perslis::PRODUCTION_BASE_URL).unwrap();
        assert!(!status.connected);
        assert!(!status.has_access_code);
        assert_eq!(status.installation_id.len(), 36);
        assert_eq!(status.endpoint, "https://perslis.com");
    }

    #[test]
    fn legacy_database_secrets_move_to_the_secret_store_once() {
        let dir = scratch();
        std::fs::create_dir_all(&dir).unwrap();
        {
            let store = Store::open(&dir.join("list-store.sqlite")).unwrap();
            store.set_setting(LEGACY_SETTING_ACCESS_CODE, Some("beta-code-1234")).unwrap();
            store.set_setting(LEGACY_SETTING_SESSION, Some("{\"not\":\"a session\"}")).unwrap();
        }
        let state = build_state(dir.clone(), Box::new(MemoryStore::default())).expect("state");
        assert_eq!(state.secrets.get(KEY_ACCESS_CODE).unwrap().as_deref(), Some("beta-code-1234"));
        let store = state.store.lock().unwrap();
        assert_eq!(store.setting(LEGACY_SETTING_ACCESS_CODE).unwrap(), None, "plaintext code is erased from the database");
        assert_eq!(store.setting(LEGACY_SETTING_SESSION).unwrap(), None);
        // An invalid legacy session is dropped rather than trusted.
        assert!(stored_session(state.secrets.as_ref()).unwrap().is_none());
        drop(store);
        drop(state);
        std::fs::remove_dir_all(dir).ok();
    }

    #[test]
    fn session_request_identifies_the_store_client() {
        let request = session_request("6f1c2a4e-3b7d-4c8e-9a1f-2b3c4d5e6f70".into(), "beta-code-1234".into());
        request.validate().expect("request validates");
        assert_eq!(request.client.app, "list-store");
    }
}
