//! Local Days evidence. Scan time is observation time, never a claim that a
//! file was created then. Missing files are recorded only after complete scans.
use crate::{CommandError, catalog::Scan, store::Store};
use chrono::{DateTime, Local, NaiveDate, Utc};
use rusqlite::{Transaction, params};
use serde::Serialize;
use std::collections::BTreeMap;

pub const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS journal_events (
    id INTEGER PRIMARY KEY,
    day TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    folder TEXT NOT NULL REFERENCES folders(id) ON DELETE CASCADE,
    folder_name TEXT NOT NULL,
    path TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS journal_events_day ON journal_events(day, id DESC);
CREATE TABLE IF NOT EXISTS journal_notes (
    id TEXT PRIMARY KEY,
    day TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS journal_notes_day ON journal_notes(day, updated_at);
";

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct JournalEvent {
    pub id: i64,
    pub occurred_at: String,
    pub folder_name: String,
    pub path: String,
    pub action: String,
    pub detail: String,
}

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct JournalNote {
    pub id: String,
    pub day: String,
    pub title: String,
    pub body: String,
    pub updated_at: String,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct JournalDay {
    pub date: String,
    pub event_total: u64,
    pub recorded_items: u64,
    pub files_changed: u64,
    pub folders_scanned: u64,
    pub events: Vec<JournalEvent>,
    pub notes: Vec<JournalNote>,
    pub offset: usize,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DayIndex {
    pub date: String,
    pub count: u64,
}

pub fn validate_day(day: &str) -> Result<(), CommandError> {
    if day.len() != 10 || NaiveDate::parse_from_str(day, "%Y-%m-%d")
        .map(|d| d.to_string() != day).unwrap_or(true)
    {
        return Err(CommandError::new("invalid-date", "Choose a valid calendar date."));
    }
    Ok(())
}

pub fn record_scan(tx: &Transaction<'_>, folder: &str, name: &str, scan: &Scan,
                   now: DateTime<Utc>) -> rusqlite::Result<()> {
    let previous: BTreeMap<String, (i64, String)> = tx.prepare(
        "SELECT path, size_bytes, modified_at FROM items WHERE folder=?1"
    )?.query_map([folder], |r| Ok((r.get(0)?, (r.get(1)?, r.get(2)?))))?
        .collect::<rusqlite::Result<_>>()?;
    let day = now.with_timezone(&Local).date_naive().to_string();
    let instant = now.to_rfc3339();
    let mut insert = tx.prepare("INSERT INTO journal_events
        (day, occurred_at, folder, folder_name, path, action, detail)
        VALUES (?1,?2,?3,?4,?5,?6,?7)")?;
    let mut add = |path: &str, action: &str, detail: &str| -> rusqlite::Result<()> {
        insert.execute(params![day, instant, folder, name, path, action, detail])?;
        Ok(())
    };
    let first: bool = tx.query_row(
        "SELECT NOT EXISTS(SELECT 1 FROM journal_events WHERE folder=?1)",
        [folder], |r| r.get(0))?;
    for item in &scan.items {
        let stamp = item.modified_at.to_rfc3339();
        match previous.get(&item.relative_path) {
            None => add(&item.relative_path, if first { "cataloged" } else { "discovered" },
                        "File metadata recorded; contents were not read.")?,
            Some((size, modified)) if *size != item.size_bytes as i64 || *modified != stamp =>
                add(&item.relative_path, "changed", "Size or modification date changed since the previous scan.")?,
            _ => {}
        }
    }
    if !scan.truncated && scan.skipped_unreadable == 0 {
        let current: std::collections::BTreeSet<_> = scan.items.iter()
            .map(|i| i.relative_path.as_str()).collect();
        for path in previous.keys().filter(|p| !current.contains(p.as_str())) {
            add(path, "not-found", "Not found in this complete scan; LIST did not delete the file.")?;
        }
    }
    let detail = format!("{} files cataloged. {}{}", scan.items.len(),
        if scan.truncated { "Scan reached its size or depth limit. " } else { "" },
        if scan.skipped_unreadable > 0 { "Some locations were unreadable; missing files are not inferred." } else { "" });
    add("", "scanned", detail.trim())
}

impl Store {
    pub fn journal_days(&self, query: &str) -> rusqlite::Result<Vec<DayIndex>> {
        self.conn.prepare("SELECT day, COUNT(*) FROM (
            SELECT day FROM journal_events WHERE instr(lower(folder_name || ' ' || path || ' ' || detail), lower(?1))>0
            UNION ALL SELECT day FROM journal_notes WHERE instr(lower(title || ' ' || body), lower(?1))>0
        ) GROUP BY day ORDER BY day DESC")?
            .query_map([query.trim()], |r| Ok(DayIndex { date: r.get(0)?, count: r.get::<_, i64>(1)? as u64 }))?
            .collect()
    }

    pub fn journal_day(&self, day: &str, offset: usize) -> Result<JournalDay, CommandError> {
        validate_day(day)?;
        let (event_total, recorded_items, files_changed, folders_scanned) = self.conn.query_row(
            "SELECT COUNT(*), COALESCE(SUM(action IN ('cataloged','discovered')),0),
             COALESCE(SUM(action IN ('changed','not-found')),0), COUNT(DISTINCT folder)
             FROM journal_events WHERE day=?1", [day],
            |r| Ok((r.get::<_, i64>(0)? as u64, r.get::<_, i64>(1)? as u64,
                    r.get::<_, i64>(2)? as u64, r.get::<_, i64>(3)? as u64)))?;
        let events = self.journal_events(day, Some((200, offset)))?;
        let notes = self.conn.prepare("SELECT id, day, title, body, updated_at FROM journal_notes
            WHERE day=?1 ORDER BY updated_at DESC, id")?
            .query_map([day], note_row)?.collect::<rusqlite::Result<_>>()?;
        Ok(JournalDay { date: day.to_owned(), event_total, recorded_items, files_changed,
                        folders_scanned, events, notes, offset })
    }

    fn journal_events(&self, day: &str, page: Option<(usize, usize)>) -> rusqlite::Result<Vec<JournalEvent>> {
        let (limit, offset) = page.map(|(l, o)| (l as i64, o as i64)).unwrap_or((-1, 0));
        self.conn.prepare("SELECT id, occurred_at, folder_name, path, action, detail
            FROM journal_events WHERE day=?1 ORDER BY id DESC LIMIT ?2 OFFSET ?3")?
            .query_map(params![day, limit, offset], |r| Ok(JournalEvent {
                id: r.get(0)?, occurred_at: r.get(1)?, folder_name: r.get(2)?,
                path: r.get(3)?, action: r.get(4)?, detail: r.get(5)?,
            }))?.collect()
    }

    pub fn save_journal_note(&self, id: Option<&str>, day: &str, title: &str, body: &str)
        -> Result<JournalNote, CommandError> {
        validate_day(day)?;
        let title = title.trim();
        let body = body.trim();
        if body.is_empty() || title.chars().count() > 140 || body.chars().count() > 20_000 {
            return Err(CommandError::new("invalid-note", "Write a note, with a title up to 140 characters and text up to 20,000 characters."));
        }
        let id = if let Some(id) = id {
            let exists: bool = self.conn.query_row("SELECT EXISTS(SELECT 1 FROM journal_notes WHERE id=?1 AND day=?2)",
                params![id, day], |r| r.get(0))?;
            if !exists { return Err(CommandError::new("note-missing", "This note no longer exists. Reload the day.")); }
            id.to_owned()
        } else { uuid::Uuid::new_v4().to_string() };
        let note = JournalNote { id, day: day.to_owned(), title: title.to_owned(),
            body: body.to_owned(), updated_at: Utc::now().to_rfc3339() };
        self.conn.execute("INSERT INTO journal_notes(id,day,title,body,updated_at) VALUES (?1,?2,?3,?4,?5)
            ON CONFLICT(id) DO UPDATE SET title=excluded.title, body=excluded.body, updated_at=excluded.updated_at",
            params![note.id, note.day, note.title, note.body, note.updated_at])?;
        Ok(note)
    }

    pub fn delete_journal_note(&self, id: &str) -> rusqlite::Result<bool> {
        Ok(self.conn.execute("DELETE FROM journal_notes WHERE id=?1", [id])? > 0)
    }

    pub fn export_journal_day(&self, day: &str) -> Result<String, CommandError> {
        let summary = self.journal_day(day, 0)?;
        let mut text = format!("# LIST Journal — {day}\n\nRecorded by manual folder scans and your notes. Scan times show when LIST observed metadata, not when work occurred.\n\n");
        for note in summary.notes {
            text.push_str(&format!("## {}\n\n{}\n\n", if note.title.is_empty() { "Note" } else { &note.title }, note.body));
        }
        text.push_str("## Folder evidence\n\n");
        for event in self.journal_events(day, None)? {
            let line = format!("{} · {} · {} · {} — {}", event.occurred_at, event.action,
                event.folder_name, event.path, event.detail).replace(['\n', '\r'], " ");
            text.push_str(&format!("- {line}\n"));
        }
        Ok(text)
    }
}

fn note_row(r: &rusqlite::Row<'_>) -> rusqlite::Result<JournalNote> {
    Ok(JournalNote { id: r.get(0)?, day: r.get(1)?, title: r.get(2)?, body: r.get(3)?, updated_at: r.get(4)? })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::catalog::ScannedItem;
    use list_contracts::PerslisAiCatalogKind;

    fn scan(name: &str, size: u64) -> Scan {
        Scan { items: vec![ScannedItem { relative_path: name.into(), size_bytes: size,
            kind: PerslisAiCatalogKind::Document, modified_at: DateTime::<Utc>::UNIX_EPOCH }],
            total_seen: 1, ..Scan::default() }
    }

    #[test]
    fn scan_evidence_records_changes_without_inventing_creation_or_deletions() {
        let mut s = Store::open_in_memory().unwrap();
        let day = Local::now().date_naive().to_string();
        s.replace_folder_scan("f", "Docs", "/private/tmp/docs", &scan("old.txt", 1), None).unwrap();
        s.replace_folder_scan("f", "Docs", "/private/tmp/docs", &scan("old.txt", 1), None).unwrap();
        assert_eq!(s.journal_day(&day, 0).unwrap().recorded_items, 1, "unchanged rescan does not recapture files");
        s.replace_folder_scan("f", "Docs", "/private/tmp/docs", &scan("old.txt", 2), None).unwrap();
        let mut partial = scan("new.txt", 1);
        partial.truncated = true;
        s.replace_folder_scan("f", "Docs", "/private/tmp/docs", &partial, None).unwrap();
        let events = s.journal_day(&day, 0).unwrap().events;
        assert_eq!(events.iter().filter(|e| e.action == "changed").count(), 1);
        assert!(!events.iter().any(|e| e.action == "not-found"));
        s.replace_folder_scan("f", "Docs", "/private/tmp/docs", &Scan::default(), None).unwrap();
        assert!(s.journal_day(&day, 0).unwrap().events.iter().any(|e| e.action == "not-found"));
        assert!(s.remove_folder("f").unwrap());
        assert_eq!(s.journal_day(&day, 0).unwrap().event_total, 0, "removing a folder erases its journal metadata");
    }

    #[test]
    fn notes_survive_reopen_search_edit_and_export_without_entering_ai_catalog() {
        let dir = std::env::temp_dir().join(format!("list-journal-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("test.sqlite");
        let s = Store::open(&path).unwrap();
        let n = s.save_journal_note(None, "2026-11-11", "Decisions", "Kept the original artwork.").unwrap();
        drop(s);
        let s = Store::open(&path).unwrap();
        assert_eq!(s.journal_days("artwork").unwrap()[0].date, "2026-11-11");
        assert!(s.journal_days("%").unwrap().is_empty(), "search is literal");
        s.save_journal_note(Some(&n.id), &n.day, "Updated", "Private reflection").unwrap();
        assert!(s.export_journal_day(&n.day).unwrap().contains("Private reflection"));
        assert!(!serde_json::to_string(&s.catalog_projection().unwrap()).unwrap().contains("Private reflection"));
        assert!(s.save_journal_note(Some(&n.id), "2026-11-10", "", "wrong day").is_err());
        assert!(s.save_journal_note(None, "2026-02-30", "", "invalid date").is_err());
        assert!(s.delete_journal_note(&n.id).unwrap());
        assert!(s.journal_days("").unwrap().is_empty());
        drop(s);
        std::fs::remove_dir_all(dir).unwrap();
    }
}
