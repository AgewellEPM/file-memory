//! Bounded, metadata-only scan of a folder the user granted through the
//! system open panel.
//!
//! File contents are never read. Hidden entries, symlinks, and dependency or
//! build folders are skipped, and the walk stops at hard bounds so a huge
//! folder can neither hang the sandboxed app nor produce an unbounded
//! request. Everything here is plain `std` so it can be unit-tested without
//! the Tauri runtime.

use chrono::{DateTime, Utc};
use list_contracts::PerslisAiCatalogKind;
use std::collections::VecDeque;
use std::path::{Path, PathBuf};

/// Hard ceiling on catalogued files per folder.
pub const MAX_ITEMS: usize = 20_000;
/// Hard ceiling on directory depth below the granted folder.
pub const MAX_DEPTH: usize = 12;

const SKIPPED_DIRECTORIES: &[&str] = &["node_modules", "target", "__pycache__", "Library"];

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ScannedItem {
    /// Forward-slash path relative to the granted folder.
    pub relative_path: String,
    pub kind: PerslisAiCatalogKind,
    pub size_bytes: u64,
    pub modified_at: DateTime<Utc>,
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Scan {
    pub items: Vec<ScannedItem>,
    /// Regular files seen, including those dropped by `MAX_ITEMS`.
    pub total_seen: u64,
    /// True when `MAX_ITEMS` or `MAX_DEPTH` cut the walk short.
    pub truncated: bool,
    /// Entries whose metadata could not be read (still counted honestly).
    pub skipped_unreadable: u64,
}

/// Classify a file by extension only; contents are never inspected.
pub fn kind_for_name(name: &str) -> PerslisAiCatalogKind {
    let extension = name
        .rsplit_once('.')
        .map(|(_, extension)| extension.to_ascii_lowercase())
        .unwrap_or_default();
    match extension.as_str() {
        "pdf" | "doc" | "docx" | "txt" | "md" | "rtf" | "pages" | "odt" | "tex" | "epub" => {
            PerslisAiCatalogKind::Document
        }
        "png" | "jpg" | "jpeg" | "gif" | "heic" | "heif" | "webp" | "tiff" | "tif" | "bmp"
        | "svg" | "dng" | "raw" => PerslisAiCatalogKind::Image,
        "mp4" | "mov" | "m4v" | "avi" | "mkv" | "webm" => PerslisAiCatalogKind::Video,
        "mp3" | "m4a" | "wav" | "aac" | "flac" | "aiff" | "ogg" => PerslisAiCatalogKind::Audio,
        "zip" | "tar" | "gz" | "tgz" | "bz2" | "xz" | "7z" | "rar" | "dmg" | "pkg" => {
            PerslisAiCatalogKind::Archive
        }
        "rs" | "py" | "js" | "ts" | "tsx" | "jsx" | "swift" | "go" | "java" | "kt" | "c" | "h"
        | "cpp" | "hpp" | "cs" | "rb" | "php" | "sh" | "zsh" | "sql" | "html" | "css"
        | "scss" => PerslisAiCatalogKind::Code,
        "json" | "yaml" | "yml" | "xml" | "csv" | "tsv" | "sqlite" | "db" | "plist" | "toml" => {
            PerslisAiCatalogKind::Data
        }
        "xls" | "xlsx" | "numbers" | "ods" => PerslisAiCatalogKind::Spreadsheet,
        "ppt" | "pptx" | "key" | "odp" => PerslisAiCatalogKind::Presentation,
        _ => PerslisAiCatalogKind::Other,
    }
}

/// Stable wire label for a kind (matches the contract's kebab-case enum).
pub fn kind_label(kind: PerslisAiCatalogKind) -> &'static str {
    match kind {
        PerslisAiCatalogKind::Document => "document",
        PerslisAiCatalogKind::Image => "image",
        PerslisAiCatalogKind::Video => "video",
        PerslisAiCatalogKind::Audio => "audio",
        PerslisAiCatalogKind::Archive => "archive",
        PerslisAiCatalogKind::Code => "code",
        PerslisAiCatalogKind::Data => "data",
        PerslisAiCatalogKind::Spreadsheet => "spreadsheet",
        PerslisAiCatalogKind::Presentation => "presentation",
        PerslisAiCatalogKind::Folder => "folder",
        PerslisAiCatalogKind::Other => "other",
    }
}

/// Inverse of [`kind_label`]; unknown labels degrade to `Other` rather than
/// failing a catalog load.
pub fn kind_from_label(label: &str) -> PerslisAiCatalogKind {
    match label {
        "document" => PerslisAiCatalogKind::Document,
        "image" => PerslisAiCatalogKind::Image,
        "video" => PerslisAiCatalogKind::Video,
        "audio" => PerslisAiCatalogKind::Audio,
        "archive" => PerslisAiCatalogKind::Archive,
        "code" => PerslisAiCatalogKind::Code,
        "data" => PerslisAiCatalogKind::Data,
        "spreadsheet" => PerslisAiCatalogKind::Spreadsheet,
        "presentation" => PerslisAiCatalogKind::Presentation,
        "folder" => PerslisAiCatalogKind::Folder,
        _ => PerslisAiCatalogKind::Other,
    }
}

/// Walk `root` breadth-first within the hard bounds.
pub fn scan_folder(root: &Path) -> std::io::Result<Scan> {
    let root = root.canonicalize()?;
    let mut scan = Scan::default();
    let mut queue: VecDeque<(PathBuf, usize)> = VecDeque::from([(root.clone(), 0)]);
    while let Some((directory, depth)) = queue.pop_front() {
        let entries = match std::fs::read_dir(&directory) {
            Ok(entries) => entries,
            Err(error) if directory == root => return Err(error),
            Err(_) => {
                scan.skipped_unreadable += 1;
                continue;
            }
        };
        let mut children: Vec<_> = entries.filter_map(Result::ok).collect();
        children.sort_by_key(|entry| entry.file_name());
        for entry in children {
            let name = entry.file_name().to_string_lossy().into_owned();
            if name.starts_with('.') {
                continue;
            }
            let file_type = match entry.file_type() {
                Ok(file_type) => file_type,
                Err(_) => {
                    scan.skipped_unreadable += 1;
                    continue;
                }
            };
            if file_type.is_symlink() {
                continue;
            }
            if file_type.is_dir() {
                if SKIPPED_DIRECTORIES.contains(&name.as_str()) {
                    continue;
                }
                if depth + 1 < MAX_DEPTH {
                    queue.push_back((entry.path(), depth + 1));
                } else {
                    scan.truncated = true;
                }
                continue;
            }
            if !file_type.is_file() {
                continue;
            }
            scan.total_seen += 1;
            if scan.items.len() >= MAX_ITEMS {
                scan.truncated = true;
                continue;
            }
            let metadata = match entry.metadata() {
                Ok(metadata) => metadata,
                Err(_) => {
                    scan.skipped_unreadable += 1;
                    continue;
                }
            };
            let modified_at = metadata
                .modified()
                .ok()
                .map(DateTime::<Utc>::from)
                .unwrap_or(DateTime::<Utc>::UNIX_EPOCH);
            let relative_path = entry
                .path()
                .strip_prefix(&root)
                .map(|relative| relative.to_string_lossy().replace('\\', "/"))
                .unwrap_or_else(|_| name.clone());
            scan.items.push(ScannedItem {
                relative_path,
                kind: kind_for_name(&name),
                size_bytes: metadata.len(),
                modified_at,
            });
        }
    }
    Ok(scan)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    fn scratch(label: &str) -> PathBuf {
        let root = std::env::temp_dir()
            .join("list-store-tests")
            .join(format!("{label}-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(&root).expect("scratch dir");
        root
    }

    #[test]
    fn classifies_by_extension_only() {
        let cases = [
            ("W-2.pdf", PerslisAiCatalogKind::Document),
            ("photo.JPG", PerslisAiCatalogKind::Image),
            ("clip.mov", PerslisAiCatalogKind::Video),
            ("song.m4a", PerslisAiCatalogKind::Audio),
            ("backup.tar.gz", PerslisAiCatalogKind::Archive),
            ("main.rs", PerslisAiCatalogKind::Code),
            ("config.yaml", PerslisAiCatalogKind::Data),
            ("budget.xlsx", PerslisAiCatalogKind::Spreadsheet),
            ("deck.key", PerslisAiCatalogKind::Presentation),
            ("README", PerslisAiCatalogKind::Other),
            ("weird.unknownext", PerslisAiCatalogKind::Other),
        ];
        for (name, expected) in cases {
            assert_eq!(kind_for_name(name), expected, "{name}");
            assert_eq!(kind_from_label(kind_label(expected)), expected, "{name} round trip");
        }
    }

    #[test]
    fn scan_skips_hidden_symlinks_and_dependency_folders() {
        let root = scratch("scan");
        fs::write(root.join("a.pdf"), b"pdf").unwrap();
        fs::write(root.join("notes.md"), b"notes").unwrap();
        fs::create_dir_all(root.join(".hidden")).unwrap();
        fs::write(root.join(".hidden/secret.txt"), b"x").unwrap();
        fs::write(root.join(".DS_Store"), b"x").unwrap();
        fs::create_dir_all(root.join("node_modules/dep")).unwrap();
        fs::write(root.join("node_modules/dep/index.js"), b"x").unwrap();
        fs::create_dir_all(root.join("sub/deep")).unwrap();
        fs::write(root.join("sub/deep/photo.JPG"), b"jpg").unwrap();
        #[cfg(unix)]
        std::os::unix::fs::symlink(root.join("a.pdf"), root.join("link.pdf")).unwrap();

        let scan = scan_folder(&root).expect("scan");
        let paths: Vec<_> = scan.items.iter().map(|item| item.relative_path.as_str()).collect();
        assert_eq!(paths, vec!["a.pdf", "notes.md", "sub/deep/photo.JPG"]);
        assert_eq!(scan.total_seen, 3);
        assert!(!scan.truncated);
        assert_eq!(scan.items[2].kind, PerslisAiCatalogKind::Image);
        assert_eq!(scan.items[0].size_bytes, 3);
        fs::remove_dir_all(&root).ok();
    }

    #[test]
    fn scan_reports_depth_truncation_honestly() {
        let root = scratch("depth");
        let mut deep = root.clone();
        for level in 0..=MAX_DEPTH {
            deep = deep.join(format!("level{level}"));
        }
        fs::create_dir_all(&deep).unwrap();
        fs::write(deep.join("buried.txt"), b"x").unwrap();
        fs::write(root.join("top.txt"), b"x").unwrap();
        let scan = scan_folder(&root).expect("scan");
        assert!(scan.truncated, "a folder deeper than MAX_DEPTH must report truncation");
        assert_eq!(scan.items.len(), 1);
        assert_eq!(scan.items[0].relative_path, "top.txt");
        fs::remove_dir_all(&root).ok();
    }

    #[test]
    fn scan_of_a_missing_folder_fails_instead_of_returning_empty() {
        let missing = std::env::temp_dir().join(format!("list-store-missing-{}", uuid::Uuid::new_v4()));
        assert!(scan_folder(&missing).is_err());
    }
}
