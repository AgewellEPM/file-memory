//! Local catalog state for the store app.
//!
//! Lives inside the app's sandbox container. Absolute folder paths stay in
//! this database and are never part of any request; only relative paths and
//! metadata are projected into a Perslis question.

use crate::catalog::{Scan, kind_from_label, kind_label};
use chrono::{DateTime, Utc};
use list_contracts::{
    PERSLIS_AI_MAX_CATALOG_FOLDERS, PERSLIS_AI_MAX_CATALOG_ITEMS, PerslisAiCatalogItemV1,
    PerslisAiCatalogKind, PerslisAiCatalogV1, PerslisAiFolderV1,
};
use rusqlite::types::Value;
use rusqlite::{Connection, OptionalExtension, params};
use serde::Serialize;
use std::path::Path;

const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS folders (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    path TEXT NOT NULL,
    item_count INTEGER NOT NULL,
    total_seen INTEGER NOT NULL,
    truncated INTEGER NOT NULL,
    scanned_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS items (
    folder TEXT NOT NULL REFERENCES folders(id) ON DELETE CASCADE,
    path TEXT NOT NULL,
    kind TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    modified_at TEXT NOT NULL,
    PRIMARY KEY (folder, path)
);
CREATE INDEX IF NOT EXISTS items_modified ON items(modified_at DESC);
";

/// Columns added after the first release; applied idempotently on open.
const MIGRATIONS: &[(&str, &str, &str)] = &[
    ("folders", "bookmark", "ALTER TABLE folders ADD COLUMN bookmark BLOB"),
];

pub const SETTING_INSTALLATION_ID: &str = "installation_id";
pub const SETTING_ENDPOINT: &str = "endpoint_base_url";

pub struct Store {
    pub(crate) conn: Connection,
}

#[derive(Clone, Debug, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct FolderRecord {
    pub id: String,
    pub name: String,
    /// Absolute path on this Mac. Displayed locally, never sent anywhere.
    pub path: String,
    pub item_count: u64,
    pub total_seen: u64,
    pub truncated: bool,
    pub scanned_at: DateTime<Utc>,
    /// True when a security-scoped bookmark keeps access across launches.
    pub has_bookmark: bool,
}

#[derive(Clone, Debug, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct ItemRecord {
    pub folder: String,
    pub path: String,
    pub kind: PerslisAiCatalogKind,
    pub size_bytes: u64,
    pub modified_at: DateTime<Utc>,
}

fn parse_instant(raw: &str) -> DateTime<Utc> {
    DateTime::parse_from_rfc3339(raw)
        .map(|instant| instant.with_timezone(&Utc))
        .unwrap_or(DateTime::<Utc>::UNIX_EPOCH)
}

impl Store {
    pub fn open(path: &Path) -> rusqlite::Result<Self> {
        let conn = Connection::open(path)?;
        Self::prepare(conn)
    }

    #[cfg(test)]
    pub fn open_in_memory() -> rusqlite::Result<Self> {
        Self::prepare(Connection::open_in_memory()?)
    }

    fn prepare(conn: Connection) -> rusqlite::Result<Self> {
        conn.execute_batch("PRAGMA foreign_keys = ON; PRAGMA journal_mode = WAL;")?;
        conn.execute_batch(SCHEMA)?;
        conn.execute_batch(crate::journal::SCHEMA)?;
        for (table, column, statement) in MIGRATIONS {
            let present: bool = conn
                .prepare(&format!("PRAGMA table_info({table})"))?
                .query_map([], |row| row.get::<_, String>(1))?
                .filter_map(Result::ok)
                .any(|name| name == *column);
            if !present {
                conn.execute_batch(statement)?;
            }
        }
        Ok(Self { conn })
    }

    pub fn setting(&self, key: &str) -> rusqlite::Result<Option<String>> {
        self.conn
            .query_row("SELECT value FROM settings WHERE key = ?1", params![key], |row| row.get(0))
            .optional()
    }

    pub fn set_setting(&self, key: &str, value: Option<&str>) -> rusqlite::Result<()> {
        match value {
            Some(value) => {
                self.conn.execute(
                    "INSERT INTO settings(key, value) VALUES (?1, ?2)
                     ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    params![key, value],
                )?;
            }
            None => {
                self.conn
                    .execute("DELETE FROM settings WHERE key = ?1", params![key])?;
            }
        }
        Ok(())
    }

    /// Stable per-installation identifier, created on first use.
    pub fn installation_id(&self) -> rusqlite::Result<String> {
        if let Some(existing) = self.setting(SETTING_INSTALLATION_ID)? {
            return Ok(existing);
        }
        let fresh = uuid::Uuid::new_v4().to_string();
        self.set_setting(SETTING_INSTALLATION_ID, Some(&fresh))?;
        Ok(fresh)
    }

    pub fn folders(&self) -> rusqlite::Result<Vec<FolderRecord>> {
        let mut statement = self.conn.prepare(
            "SELECT id, name, path, item_count, total_seen, truncated, scanned_at,
                    bookmark IS NOT NULL
             FROM folders ORDER BY name COLLATE NOCASE, id",
        )?;
        let rows = statement.query_map([], |row| {
            Ok(FolderRecord {
                id: row.get(0)?,
                name: row.get(1)?,
                path: row.get(2)?,
                item_count: row.get::<_, i64>(3)? as u64,
                total_seen: row.get::<_, i64>(4)? as u64,
                truncated: row.get::<_, i64>(5)? != 0,
                scanned_at: parse_instant(&row.get::<_, String>(6)?),
                has_bookmark: row.get::<_, i64>(7)? != 0,
            })
        })?;
        rows.collect()
    }

    /// The security-scoped bookmark stored for a folder, if any.
    pub fn folder_bookmark(&self, id: &str) -> rusqlite::Result<Option<Vec<u8>>> {
        self.conn
            .query_row(
                "SELECT bookmark FROM folders WHERE id = ?1",
                params![id],
                |row| row.get::<_, Option<Vec<u8>>>(0),
            )
            .optional()
            .map(Option::flatten)
    }

    pub fn folder(&self, id: &str) -> rusqlite::Result<Option<FolderRecord>> {
        Ok(self.folders()?.into_iter().find(|folder| folder.id == id))
    }

    /// Replace a folder's catalog with a fresh scan inside one transaction.
    /// A `None` bookmark keeps whatever bookmark the folder already has.
    pub fn replace_folder_scan(
        &mut self,
        id: &str,
        name: &str,
        path: &str,
        scan: &Scan,
        bookmark: Option<&[u8]>,
    ) -> rusqlite::Result<FolderRecord> {
        let scanned_at = Utc::now();
        let tx = self.conn.transaction()?;
        tx.execute(
            "INSERT INTO folders(id, name, path, item_count, total_seen, truncated, scanned_at, bookmark)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8)
             ON CONFLICT(id) DO UPDATE SET name = excluded.name, path = excluded.path,
                 item_count = excluded.item_count, total_seen = excluded.total_seen,
                 truncated = excluded.truncated, scanned_at = excluded.scanned_at,
                 bookmark = COALESCE(excluded.bookmark, folders.bookmark)",
            params![
                id,
                name,
                path,
                scan.items.len() as i64,
                scan.total_seen as i64,
                scan.truncated as i64,
                scanned_at.to_rfc3339(),
                bookmark,
            ],
        )?;
        let has_bookmark: bool = tx.query_row(
            "SELECT bookmark IS NOT NULL FROM folders WHERE id = ?1",
            params![id],
            |row| row.get::<_, i64>(0).map(|flag| flag != 0),
        )?;
        crate::journal::record_scan(&tx, id, name, scan, scanned_at)?;
        tx.execute("DELETE FROM items WHERE folder = ?1", params![id])?;
        {
            let mut insert = tx.prepare(
                "INSERT INTO items(folder, path, kind, size_bytes, modified_at)
                 VALUES (?1, ?2, ?3, ?4, ?5)",
            )?;
            for item in &scan.items {
                insert.execute(params![
                    id,
                    item.relative_path,
                    kind_label(item.kind),
                    item.size_bytes as i64,
                    item.modified_at.to_rfc3339(),
                ])?;
            }
        }
        tx.commit()?;
        Ok(FolderRecord {
            id: id.to_owned(),
            name: name.to_owned(),
            path: path.to_owned(),
            item_count: scan.items.len() as u64,
            total_seen: scan.total_seen,
            truncated: scan.truncated,
            scanned_at,
            has_bookmark,
        })
    }

    pub fn remove_folder(&self, id: &str) -> rusqlite::Result<bool> {
        self.conn
            .execute("DELETE FROM items WHERE folder = ?1", params![id])?;
        let removed = self
            .conn
            .execute("DELETE FROM folders WHERE id = ?1", params![id])?;
        Ok(removed > 0)
    }

    fn item_filter(folder: Option<&str>, query: Option<&str>) -> (String, Vec<Value>) {
        let mut clauses = Vec::new();
        let mut arguments: Vec<Value> = Vec::new();
        if let Some(folder) = folder {
            clauses.push(format!("folder = ?{}", arguments.len() + 1));
            arguments.push(Value::Text(folder.to_owned()));
        }
        if let Some(query) = query.map(str::trim).filter(|query| !query.is_empty()) {
            clauses.push(format!("path LIKE ?{} ESCAPE '\\'", arguments.len() + 1));
            let escaped = query
                .replace('\\', "\\\\")
                .replace('%', "\\%")
                .replace('_', "\\_");
            arguments.push(Value::Text(format!("%{escaped}%")));
        }
        let where_clause = if clauses.is_empty() {
            String::new()
        } else {
            format!(" WHERE {}", clauses.join(" AND "))
        };
        (where_clause, arguments)
    }

    pub fn item_count(&self, folder: Option<&str>, query: Option<&str>) -> rusqlite::Result<u64> {
        let (where_clause, arguments) = Self::item_filter(folder, query);
        let sql = format!("SELECT COUNT(*) FROM items{where_clause}");
        let count: i64 = self.conn.query_row(
            &sql,
            rusqlite::params_from_iter(arguments.iter()),
            |row| row.get(0),
        )?;
        Ok(count as u64)
    }

    pub fn items(
        &self,
        folder: Option<&str>,
        query: Option<&str>,
        limit: usize,
        offset: usize,
    ) -> rusqlite::Result<Vec<ItemRecord>> {
        let (where_clause, mut arguments) = Self::item_filter(folder, query);
        let sql = format!(
            "SELECT folder, path, kind, size_bytes, modified_at FROM items{where_clause}
             ORDER BY modified_at DESC, path LIMIT ?{} OFFSET ?{}",
            arguments.len() + 1,
            arguments.len() + 2
        );
        arguments.push(Value::Integer(limit.min(1000) as i64));
        arguments.push(Value::Integer(offset as i64));
        let mut statement = self.conn.prepare(&sql)?;
        let rows = statement.query_map(rusqlite::params_from_iter(arguments.iter()), |row| {
            Ok(ItemRecord {
                folder: row.get(0)?,
                path: row.get(1)?,
                kind: kind_from_label(&row.get::<_, String>(2)?),
                size_bytes: row.get::<_, i64>(3)? as u64,
                modified_at: parse_instant(&row.get::<_, String>(4)?),
            })
        })?;
        rows.collect()
    }

    /// The bounded projection that travels with a question: every folder by
    /// name, the most recently modified items up to the contract ceiling, and
    /// an honest total so the model knows what it cannot see.
    pub fn catalog_projection(&self) -> rusqlite::Result<PerslisAiCatalogV1> {
        let all_folders = self.folders()?;
        // Every folder counts toward the honest total, even the ones past the
        // contract's folder ceiling that cannot be listed.
        let total_items: u64 = all_folders.iter().map(|folder| folder.total_seen).sum();
        let folders_hidden = all_folders.len() > PERSLIS_AI_MAX_CATALOG_FOLDERS;
        let folders: Vec<PerslisAiFolderV1> = all_folders
            .into_iter()
            .take(PERSLIS_AI_MAX_CATALOG_FOLDERS)
            .map(|folder| PerslisAiFolderV1 {
                id: folder.id,
                name: folder.name,
                item_count: folder.item_count,
            })
            .collect();
        let items: Vec<PerslisAiCatalogItemV1> = self
            .items(None, None, PERSLIS_AI_MAX_CATALOG_ITEMS, 0)?
            .into_iter()
            .filter(|item| folders.iter().any(|folder| folder.id == item.folder))
            .map(|item| PerslisAiCatalogItemV1 {
                folder: item.folder,
                path: item.path,
                kind: item.kind,
                size_bytes: item.size_bytes,
                modified_at: item.modified_at,
            })
            .collect();
        let truncated = folders_hidden || total_items > items.len() as u64;
        Ok(PerslisAiCatalogV1 {
            folders,
            items,
            total_items,
            truncated,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::catalog::ScannedItem;

    fn scan(paths: &[&str]) -> Scan {
        Scan {
            items: paths
                .iter()
                .enumerate()
                .map(|(index, path)| ScannedItem {
                    relative_path: (*path).to_owned(),
                    kind: crate::catalog::kind_for_name(path),
                    size_bytes: index as u64 * 10,
                    modified_at: DateTime::<Utc>::UNIX_EPOCH
                        + chrono::Duration::seconds(index as i64),
                })
                .collect(),
            total_seen: paths.len() as u64,
            truncated: false,
            skipped_unreadable: 0,
        }
    }

    #[test]
    fn installation_id_is_created_once() {
        let store = Store::open_in_memory().unwrap();
        let first = store.installation_id().unwrap();
        assert_eq!(store.installation_id().unwrap(), first);
        assert_eq!(first.len(), 36);
    }

    #[test]
    fn folder_scan_replaces_items_atomically_and_projects_relative_paths_only() {
        let mut store = Store::open_in_memory().unwrap();
        store
            .replace_folder_scan("f-1", "Documents", "/private/tmp/docs", &scan(&["a.pdf", "b/c.md"]), None)
            .unwrap();
        store
            .replace_folder_scan("f-1", "Documents", "/private/tmp/docs", &scan(&["only.txt"]), None)
            .unwrap();
        let items = store.items(Some("f-1"), None, 50, 0).unwrap();
        assert_eq!(items.len(), 1);
        assert_eq!(items[0].path, "only.txt");
        let projection = store.catalog_projection().unwrap();
        projection.validate().expect("projection validates against the contract");
        let encoded = serde_json::to_string(&projection).unwrap();
        assert!(
            !encoded.contains("/private/tmp/docs"),
            "absolute folder paths must never enter the projection"
        );
        assert_eq!(projection.total_items, 1);
        assert!(!projection.truncated);
    }

    #[test]
    fn projection_reports_truncation_when_more_files_exist_than_it_carries() {
        let mut store = Store::open_in_memory().unwrap();
        let mut big = scan(&[]);
        big.items = (0..(PERSLIS_AI_MAX_CATALOG_ITEMS + 5))
            .map(|index| ScannedItem {
                relative_path: format!("file-{index}.txt"),
                kind: PerslisAiCatalogKind::Document,
                size_bytes: 1,
                modified_at: DateTime::<Utc>::UNIX_EPOCH,
            })
            .collect();
        big.total_seen = big.items.len() as u64;
        store
            .replace_folder_scan("f-big", "Big", "/private/tmp/big", &big, None)
            .unwrap();
        let projection = store.catalog_projection().unwrap();
        assert_eq!(projection.items.len(), PERSLIS_AI_MAX_CATALOG_ITEMS);
        assert!(projection.truncated);
        assert_eq!(projection.total_items, (PERSLIS_AI_MAX_CATALOG_ITEMS + 5) as u64);
        projection.validate().expect("truncated projection validates");
    }

    #[test]
    fn projection_admits_truncation_when_folders_exceed_the_contract_ceiling() {
        let mut store = Store::open_in_memory().unwrap();
        for index in 0..(PERSLIS_AI_MAX_CATALOG_FOLDERS + 1) {
            store
                .replace_folder_scan(
                    &format!("f-{index:03}"),
                    &format!("Folder {index:03}"),
                    &format!("/private/tmp/folder-{index}"),
                    &scan(&["one.txt"]),
                    None,
                )
                .unwrap();
        }
        let projection = store.catalog_projection().unwrap();
        assert_eq!(projection.folders.len(), PERSLIS_AI_MAX_CATALOG_FOLDERS);
        assert_eq!(projection.total_items, (PERSLIS_AI_MAX_CATALOG_FOLDERS + 1) as u64);
        assert!(projection.truncated, "a hidden folder must be reported as truncation");
        projection.validate().expect("projection validates");
    }

    #[test]
    fn item_search_escapes_like_wildcards() {
        let mut store = Store::open_in_memory().unwrap();
        store
            .replace_folder_scan("f-1", "Docs", "/private/tmp/docs", &scan(&["100%.txt", "plain.txt"]), None)
            .unwrap();
        assert_eq!(store.item_count(Some("f-1"), Some("100%")).unwrap(), 1);
        assert_eq!(store.item_count(Some("f-1"), Some("%")).unwrap(), 1);
        assert_eq!(store.item_count(None, Some("txt")).unwrap(), 2);
        assert!(store.remove_folder("f-1").unwrap());
        assert_eq!(store.item_count(None, None).unwrap(), 0);
        assert!(!store.remove_folder("f-1").unwrap());
    }

    #[test]
    fn bookmark_is_kept_when_a_rescan_passes_none() {
        let mut store = Store::open_in_memory().unwrap();
        let first = store
            .replace_folder_scan("f-1", "Docs", "/private/tmp/docs", &scan(&["a.pdf"]), Some(b"bookmark-bytes"))
            .unwrap();
        assert!(first.has_bookmark);
        let rescanned = store
            .replace_folder_scan("f-1", "Docs", "/private/tmp/docs", &scan(&["a.pdf", "b.pdf"]), None)
            .unwrap();
        assert!(rescanned.has_bookmark, "a rescan without a new bookmark keeps the old one");
        assert_eq!(store.folder_bookmark("f-1").unwrap().as_deref(), Some(&b"bookmark-bytes"[..]));
        let refreshed = store
            .replace_folder_scan("f-1", "Docs", "/private/tmp/docs", &scan(&["a.pdf"]), Some(b"fresh"))
            .unwrap();
        assert!(refreshed.has_bookmark);
        assert_eq!(store.folder_bookmark("f-1").unwrap().as_deref(), Some(&b"fresh"[..]));
        assert_eq!(store.folder_bookmark("missing").unwrap(), None);
        assert!(!store.folders().unwrap().is_empty());
    }

    #[test]
    fn settings_round_trip_and_delete() {
        let store = Store::open_in_memory().unwrap();
        store.set_setting(SETTING_ENDPOINT, Some("http://127.0.0.1:8799")).unwrap();
        assert_eq!(store.setting(SETTING_ENDPOINT).unwrap().as_deref(), Some("http://127.0.0.1:8799"));
        store.set_setting(SETTING_ENDPOINT, None).unwrap();
        assert_eq!(store.setting(SETTING_ENDPOINT).unwrap(), None);
    }
}
