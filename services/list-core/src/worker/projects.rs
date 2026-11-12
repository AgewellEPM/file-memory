use super::search::GroundedHit;
use chrono::{DateTime, Utc};
use list_contracts::EvidenceSourceKind;
use serde_json::json;
use std::{
    cmp::Reverse,
    path::Path,
    process::{Command, Stdio},
    thread,
    time::Duration,
};

pub(super) fn project_hits(project: &Path, score: usize, terms: &[String]) -> Vec<GroundedHit> {
    let project_name = project
        .file_name()
        .and_then(|name| name.to_str())
        .unwrap_or("Local project")
        .to_owned();
    let mut folders = Vec::new();
    let mut files = Vec::new();
    let mut source_candidates = Vec::new();
    if let Ok(children) = std::fs::read_dir(project) {
        for entry in children.flatten().take(2_000) {
            let path = entry.path();
            let name = entry.file_name().to_string_lossy().to_string();
            if name.starts_with('.') || ignored_project_name(&name) {
                continue;
            }
            if path.is_dir() {
                folders.push(name);
            } else if path.is_file() {
                files.push(name.clone());
                if is_project_source(&path, terms) {
                    source_candidates.push(path);
                }
            }
        }
    }
    folders.sort_by_key(|name| name.to_lowercase());
    files.sort_by_key(|name| name.to_lowercase());
    source_candidates.sort_by_key(|path| source_priority(path, terms));
    source_candidates.truncate(10);

    let branch = git_output(project, &["branch", "--show-current"]);
    let first = git_output(
        project,
        &[
            "log",
            "--all",
            "--reverse",
            "-1",
            "--date=short",
            "--format=%ad|%s",
        ],
    );
    let latest = git_output(
        project,
        &["log", "--all", "-1", "--date=short", "--format=%ad|%s"],
    );
    let tracked_count = git_output(project, &["ls-files"])
        .lines()
        .filter(|line| !line.trim().is_empty())
        .count();
    let readme_summary = source_candidates
        .iter()
        .find(|path| {
            path.file_name()
                .and_then(|name| name.to_str())
                .is_some_and(|name| name.to_lowercase().starts_with("readme"))
        })
        .and_then(|path| read_source_excerpt(path))
        .and_then(|excerpt| explanatory_line(&excerpt));
    let project_summary = format!(
        "{}. Branch: {}. First recorded work: {}. Latest change: {}. {} tracked files. Top-level folders: {}. Top-level files: {}.",
        readme_summary.unwrap_or_else(|| "Matching local project directory".to_owned()),
        value_or(&branch, "no branch"),
        value_or(&first, "no Git history"),
        value_or(&latest, "no Git history"),
        tracked_count,
        compact_list(&folders),
        compact_list(&files),
    );
    let observed = modified_at(project);
    let mut hits = vec![GroundedHit {
        file_path: project.display().to_string(),
        summary: project_summary,
        why: Some(format!("project:{project_name}")),
        tags: Some("project,research,filesystem".to_owned()),
        saved_at: observed.clone(),
        score: 2_000 + score,
        source_system: "local-project-estate".to_owned(),
        source_kind: EvidenceSourceKind::File,
        extraction_method: "directory-metadata-read-only".to_owned(),
        permissions_used: vec!["authorized-project-roots-read".to_owned()],
        metadata: json!({
            "isDirectory": true,
            "project": project_name,
            "branch": branch,
            "firstRecordedWork": first,
            "latestChange": latest,
            "trackedFileCount": tracked_count,
            "folders": folders,
            "files": files,
        }),
    }];

    for source in source_candidates {
        let excerpt = read_source_excerpt(&source).unwrap_or_default();
        let summary = explanatory_line(&excerpt).unwrap_or_else(|| {
            format!(
                "Grounding {} file for {project_name}",
                source
                    .extension()
                    .and_then(|value| value.to_str())
                    .unwrap_or("source")
            )
        });
        hits.push(GroundedHit {
            file_path: source.display().to_string(),
            summary,
            why: Some(format!("project:{project_name}")),
            tags: Some("project,research,source".to_owned()),
            saved_at: modified_at(&source),
            score: 1_500 + score,
            source_system: "local-project-estate".to_owned(),
            source_kind: source_kind_for_path(&source.display().to_string()),
            extraction_method: "bounded-file-read".to_owned(),
            permissions_used: vec!["authorized-project-roots-read".to_owned()],
            metadata: json!({
                "project": project_name,
                "excerpt": excerpt,
                "maxExcerptCharacters": 6_500,
            }),
        });
    }
    hits
}

fn ignored_project_name(name: &str) -> bool {
    matches!(
        name,
        ".build"
            | ".git"
            | ".idea"
            | ".pytest_cache"
            | ".swiftpm"
            | ".venv"
            | "__pycache__"
            | "build"
            | "dist"
            | "node_modules"
            | "target"
            | "vendor"
    )
}

fn is_project_source(path: &Path, terms: &[String]) -> bool {
    const TEXT_EXTENSIONS: &[&str] = &[
        "", "c", "cc", "cfg", "conf", "cpp", "css", "go", "h", "hpp", "html", "ini", "java", "js",
        "json", "kt", "md", "mjs", "mm", "plist", "py", "rb", "rs", "sh", "sql", "swift", "toml",
        "ts", "tsx", "txt", "xml", "yaml", "yml",
    ];
    let extension = path
        .extension()
        .and_then(|value| value.to_str())
        .unwrap_or_default()
        .to_lowercase();
    if !TEXT_EXTENSIONS.contains(&extension.as_str()) {
        return false;
    }
    let Ok(metadata) = path.metadata() else {
        return false;
    };
    if metadata.len() > 750_000 {
        return false;
    }
    let name = path
        .file_name()
        .and_then(|value| value.to_str())
        .unwrap_or_default()
        .to_lowercase();
    name.starts_with("readme")
        || matches!(
            name.as_str(),
            "cargo.toml" | "package.json" | "package.swift" | "pyproject.toml"
        )
        || terms.iter().any(|term| text_matches_anchor(&name, term))
        || [
            "architecture",
            "captain",
            "design",
            "overview",
            "security",
            "system",
        ]
        .iter()
        .any(|hint| name.contains(hint))
}

fn source_priority(path: &Path, terms: &[String]) -> (Reverse<usize>, String) {
    let name = path
        .file_name()
        .and_then(|value| value.to_str())
        .unwrap_or_default()
        .to_lowercase();
    let score = usize::from(name.starts_with("readme")) * 500
        + usize::from(matches!(
            name.as_str(),
            "cargo.toml" | "package.json" | "package.swift" | "pyproject.toml"
        )) * 100
        + terms
            .iter()
            .filter(|term| text_matches_anchor(&name, term))
            .count()
            * 50;
    (Reverse(score), name)
}

fn read_source_excerpt(path: &Path) -> Option<String> {
    std::fs::read_to_string(path)
        .ok()
        .map(|text| text.chars().take(6_500).collect::<String>())
}

pub(super) fn previewable_text_file(path: &Path) -> bool {
    const TEXT_EXTENSIONS: &[&str] = &[
        "", "c", "cc", "cfg", "conf", "cpp", "css", "go", "h", "hpp", "html", "ini", "java", "js",
        "json", "kt", "log", "md", "mjs", "mm", "plist", "py", "rb", "rs", "sh", "sql", "swift",
        "toml", "ts", "tsx", "txt", "xml", "yaml", "yml",
    ];
    let Ok(metadata) = path.metadata() else {
        return false;
    };
    if !metadata.is_file() || metadata.len() > 750_000 {
        return false;
    }
    let extension = path
        .extension()
        .and_then(|value| value.to_str())
        .unwrap_or_default()
        .to_lowercase();
    TEXT_EXTENSIONS.contains(&extension.as_str())
}

fn explanatory_line(text: &str) -> Option<String> {
    text.lines()
        .map(|line| {
            line.trim()
                .trim_start_matches(['#', '>', '*', '-', ' '])
                .replace(['`', '*', '_'], "")
        })
        .find(|line| line.len() >= 25 && !line.starts_with("![") && !line.starts_with("[!["))
        .map(|line| line.chars().take(360).collect())
}

fn git_output(project: &Path, arguments: &[&str]) -> String {
    let Ok(mut child) = Command::new("git")
        .arg("-C")
        .arg(project)
        .args(arguments)
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
    else {
        return String::new();
    };
    for _ in 0..20 {
        match child.try_wait() {
            Ok(Some(status)) if status.success() => {
                return child
                    .wait_with_output()
                    .ok()
                    .map(|output| String::from_utf8_lossy(&output.stdout).trim().to_owned())
                    .unwrap_or_default();
            }
            Ok(Some(_)) | Err(_) => return String::new(),
            Ok(None) => thread::sleep(Duration::from_millis(50)),
        }
    }
    let _ = child.kill();
    let _ = child.wait();
    String::new()
}

fn modified_at(path: &Path) -> String {
    path.metadata()
        .and_then(|metadata| metadata.modified())
        .map(DateTime::<Utc>::from)
        .unwrap_or_else(|_| Utc::now())
        .to_rfc3339()
}

fn compact_list(values: &[String]) -> String {
    if values.is_empty() {
        "none".to_owned()
    } else {
        values
            .iter()
            .take(24)
            .cloned()
            .collect::<Vec<_>>()
            .join(", ")
    }
}

pub(super) fn value_or<'a>(value: &'a str, fallback: &'a str) -> &'a str {
    if value.is_empty() { fallback } else { value }
}

pub(super) fn home_relative(path: &str) -> String {
    let Some(home) = std::env::var_os("HOME") else {
        return path.to_owned();
    };
    Path::new(path)
        .strip_prefix(home)
        .map(|relative| relative.display().to_string())
        .unwrap_or_else(|_| path.to_owned())
}

pub(super) fn normalize_name(value: &str) -> String {
    let mut normalized = String::new();
    let mut separator = false;
    for character in value.to_lowercase().chars() {
        if character.is_alphanumeric() {
            normalized.push(character);
            separator = false;
        } else if !separator && !normalized.is_empty() {
            normalized.push('-');
            separator = true;
        }
    }
    normalized.trim_matches('-').to_owned()
}

pub(super) fn text_matches_anchor(text: &str, term: &str) -> bool {
    normalize_name(text).contains(&normalize_name(term))
}

pub(super) fn escape_like_pattern(value: &str) -> String {
    value
        .replace('\\', "\\\\")
        .replace('%', "\\%")
        .replace('_', "\\_")
}

pub(super) fn term_matches(text: &str, term: &str) -> usize {
    text.matches(term).count()
        + usize::from((term.contains('-') || term.contains('_')) && text_matches_anchor(text, term))
}

pub(super) fn source_kind_for_path(path: &str) -> EvidenceSourceKind {
    match std::path::Path::new(path)
        .extension()
        .and_then(|value| value.to_str())
        .unwrap_or_default()
        .to_lowercase()
        .as_str()
    {
        "png" | "jpg" | "jpeg" | "gif" | "heic" | "webp" | "avif" => EvidenceSourceKind::Screen,
        "md" if path.contains("conversations") => EvidenceSourceKind::Conversation,
        _ => EvidenceSourceKind::File,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn text_preview_is_bounded_and_binary_files_are_rejected() {
        let temporary = tempfile::tempdir().expect("temporary files");
        let text = temporary.path().join("README.md");
        let binary = temporary.path().join("image.png");
        std::fs::write(&text, "x".repeat(8_000)).expect("write text");
        std::fs::write(&binary, [0_u8, 159, 146, 150]).expect("write binary");

        assert!(previewable_text_file(&text));
        assert_eq!(
            read_source_excerpt(&text).expect("excerpt").chars().count(),
            6_500
        );
        assert!(!previewable_text_file(&binary));
    }
}
