use crate::AppState;
use anyhow::{Context, Result};
use chrono::{DateTime, NaiveDateTime, TimeZone, Utc};
use list_contracts::{
    CLAIM_SCHEMA_V1, ClaimType, ClaimV1, EVIDENCE_SCHEMA_V1, EvidenceSourceKind, EvidenceV1,
    FILE_PREVIEW_SCHEMA_V1, FilePreviewRequestV1, FilePreviewResponseV1, FilePreviewStatus,
    JobStage, JobStatus, QueryJobV1, ReadOnlyStatus, SEARCH_RESPONSE_SCHEMA_V1, SearchRequestV1,
    SearchResponseV1,
};
use rusqlite::{Connection, OpenFlags};
use serde_json::{Value, json};
use std::{
    cmp::Reverse,
    collections::HashSet,
    path::{Path, PathBuf},
    process::{Command, Stdio},
    thread,
    time::Duration,
};
use tokio::io::AsyncReadExt;
use uuid::Uuid;

#[derive(Clone)]
pub struct SearchSource {
    catalog_path: Option<PathBuf>,
    project_roots: Vec<PathBuf>,
}

#[derive(Debug)]
struct GroundedHit {
    file_path: String,
    summary: String,
    why: Option<String>,
    tags: Option<String>,
    saved_at: String,
    score: usize,
    source_system: String,
    source_kind: EvidenceSourceKind,
    extraction_method: String,
    permissions_used: Vec<String>,
    metadata: Value,
}

#[derive(Debug)]
struct SearchResult {
    hits: Vec<GroundedHit>,
    records_examined: u64,
    warnings: Vec<String>,
}

impl SearchSource {
    pub fn new(catalog_path: Option<PathBuf>, project_roots: Vec<PathBuf>) -> Self {
        Self {
            catalog_path,
            project_roots,
        }
    }

    pub fn catalog_path(&self) -> Option<&std::path::Path> {
        self.catalog_path.as_deref()
    }

    pub fn project_roots(&self) -> &[PathBuf] {
        &self.project_roots
    }

    fn search_activity_projects(&self, question: &str) -> SearchResult {
        let terms = search_terms(question);
        if terms.is_empty() {
            return SearchResult {
                hits: Vec::new(),
                records_examined: 0,
                warnings: Vec::new(),
            };
        }
        self.search_observed_projects(&terms)
    }

    fn search_explicit_project_roots(&self, question: &str) -> SearchResult {
        let mut source = self.clone();
        source.catalog_path = None;
        source.search_projects(question)
    }

    fn search_catalog(&self, question: &str) -> Result<SearchResult> {
        let Some(path) = &self.catalog_path else {
            return Ok(SearchResult {
                hits: Vec::new(),
                records_examined: 0,
                warnings: vec!["No legacy LIST catalog is configured.".to_owned()],
            });
        };
        if !path.is_file() {
            return Ok(SearchResult {
                hits: Vec::new(),
                records_examined: 0,
                warnings: vec![format!(
                    "Configured catalog is not available: {}",
                    path.display()
                )],
            });
        }

        // URI read-only mode plus PRAGMA query_only forms a gate below the
        // planner: even a future query bug cannot mutate the source catalog.
        let connection = Connection::open_with_flags(
            path,
            OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
        )
        .with_context(|| format!("open legacy catalog read-only: {}", path.display()))?;
        connection.execute_batch("PRAGMA query_only = ON; PRAGMA busy_timeout = 3000;")?;

        let terms = search_terms(question);
        let mut statement = connection.prepare(
            "SELECT id,file_path,summary,why,tags,saved_at FROM entries ORDER BY datetime(saved_at) DESC LIMIT 5000",
        )?;
        let mut rows = statement.query([])?;
        let mut hits = Vec::new();
        let mut examined = 0_u64;
        while let Some(row) = rows.next()? {
            examined += 1;
            let file_path: String = row.get(1)?;
            let summary: String = row.get(2)?;
            let why: Option<String> = row.get(3)?;
            let tags: Option<String> = row.get(4)?;
            let relative_path = home_relative(&file_path).to_lowercase();
            let summary_lower = summary.to_lowercase();
            let why_lower = why.as_deref().unwrap_or_default().to_lowercase();
            let tags_lower = tags.as_deref().unwrap_or_default().to_lowercase();
            let anchors = terms
                .iter()
                .filter(|term| term.contains('-') || term.contains('_'));
            if anchors.clone().any(|term| {
                !text_matches_anchor(&relative_path, term)
                    && !text_matches_anchor(&summary_lower, term)
                    && !text_matches_anchor(&why_lower, term)
                    && !text_matches_anchor(&tags_lower, term)
            }) {
                continue;
            }
            let score = if terms.is_empty() {
                1
            } else {
                terms
                    .iter()
                    .map(|term| {
                        5 * term_matches(&relative_path, term)
                            + 3 * term_matches(&summary_lower, term)
                            + 3 * term_matches(&why_lower, term)
                            + 2 * term_matches(&tags_lower, term)
                    })
                    .sum()
            };
            if score > 0 {
                let row_id: i64 = row.get(0)?;
                let source_kind = source_kind_for_path(&file_path);
                hits.push(GroundedHit {
                    file_path,
                    summary,
                    why,
                    tags,
                    saved_at: row.get(5)?,
                    score,
                    source_system: "file_memory.catalog".to_owned(),
                    source_kind,
                    extraction_method: "sqlite-query-only".to_owned(),
                    permissions_used: vec!["local-catalog-read".to_owned()],
                    metadata: json!({"catalogRowId": row_id}),
                });
            }
        }
        hits.sort_by_key(|hit| (Reverse(hit.score), Reverse(hit.saved_at.clone())));
        hits.truncate(50);
        Ok(SearchResult {
            hits,
            records_examined: examined,
            warnings: Vec::new(),
        })
    }

    fn location_is_indexed(&self, location: &str) -> bool {
        let Some(path) = &self.catalog_path else {
            return false;
        };
        let Ok(connection) = Connection::open_with_flags(
            path,
            OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
        ) else {
            return false;
        };
        let _ = connection.execute_batch("PRAGMA query_only = ON; PRAGMA busy_timeout = 1000;");
        let in_entries = connection
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM entries WHERE file_path=?1 LIMIT 1)",
                [location],
                |row| row.get::<_, bool>(0),
            )
            .unwrap_or(false);
        if in_entries {
            return true;
        }
        connection
            .query_row(
                "SELECT EXISTS(
                    SELECT 1 FROM activity_events WHERE project_path=?1 LIMIT 1
                )",
                [location],
                |row| row.get::<_, bool>(0),
            )
            .unwrap_or(false)
    }

    fn search_projects(&self, question: &str) -> SearchResult {
        let terms = search_terms(question);
        if terms.is_empty() {
            return SearchResult {
                hits: Vec::new(),
                records_examined: 0,
                warnings: Vec::new(),
            };
        }
        let mut result = self.search_observed_projects(&terms);
        if self.project_roots.is_empty() {
            return result;
        }
        let mut seen = HashSet::new();
        let mut examined = 0_u64;
        let mut candidates = Vec::new();
        for parent in &self.project_roots {
            let Ok(children) = std::fs::read_dir(parent) else {
                continue;
            };
            for entry in children.flatten().take(10_000) {
                let path = entry.path();
                let name = entry.file_name();
                if name.to_string_lossy().starts_with('.')
                    || !entry.file_type().is_ok_and(|kind| kind.is_dir())
                {
                    continue;
                }
                examined += 1;
                let normalized = normalize_name(&name.to_string_lossy());
                let matched = terms
                    .iter()
                    .filter(|term| text_matches_anchor(&normalized, term))
                    .count();
                if matched == 0 {
                    continue;
                }
                let canonical = path.canonicalize().unwrap_or_else(|_| path.clone());
                if !seen.insert(canonical.clone()) {
                    continue;
                }
                let exact_bonus = terms
                    .iter()
                    .filter(|term| normalized == normalize_name(term))
                    .count();
                let git_bonus = usize::from(path.join(".git").exists());
                candidates.push((matched * 50 + exact_bonus * 100 + git_bonus * 10, canonical));
            }
        }
        candidates.sort_by_key(|(score, path)| (Reverse(*score), path.clone()));
        candidates.truncate(8);

        let mut hits = Vec::new();
        for (project_score, project) in candidates {
            hits.extend(project_hits(&project, project_score, &terms));
        }
        result.hits.extend(hits);
        result.records_examined += examined;
        result
    }

    fn search_observed_projects(&self, terms: &[String]) -> SearchResult {
        let empty = || SearchResult {
            hits: Vec::new(),
            records_examined: 0,
            warnings: Vec::new(),
        };
        let Some(path) = &self.catalog_path else {
            return empty();
        };
        let Ok(connection) = Connection::open_with_flags(
            path,
            OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
        ) else {
            return empty();
        };
        let _ = connection.execute_batch("PRAGMA query_only = ON; PRAGMA busy_timeout = 3000;");
        let normalized_path = "lower(replace(replace(project_path, '_', '-'), ' ', '-'))";
        let filters =
            std::iter::repeat_n(format!("{normalized_path} LIKE ? ESCAPE '\\'"), terms.len())
                .collect::<Vec<_>>()
                .join(" OR ");
        let query = format!(
            "SELECT project_path,MIN(occurred_at),MAX(occurred_at),COUNT(*) \
             FROM activity_events WHERE project_path IS NOT NULL AND project_path != '' \
             AND ({filters}) \
             GROUP BY project_path ORDER BY MAX(occurred_at) DESC LIMIT 2000"
        );
        let patterns = terms
            .iter()
            .map(|term| format!("%{}%", escape_like_pattern(&normalize_name(term))))
            .collect::<Vec<_>>();
        let Ok(mut statement) = connection.prepare(&query) else {
            return empty();
        };
        let Ok(mut rows) = statement.query(rusqlite::params_from_iter(patterns.iter())) else {
            return empty();
        };
        let mut hits = Vec::new();
        let mut examined = 0_u64;
        while let Ok(Some(row)) = rows.next() {
            examined += 1;
            let Ok(project_path) = row.get::<_, String>(0) else {
                continue;
            };
            let project = Path::new(&project_path);
            if !project.is_absolute() {
                continue;
            }
            let name = project
                .file_name()
                .and_then(|value| value.to_str())
                .unwrap_or(&project_path);
            let normalized = normalize_name(name);
            let matched = terms
                .iter()
                .filter(|term| text_matches_anchor(&normalized, term))
                .count();
            if matched == 0 {
                continue;
            }
            let first_observed: String = row.get(1).unwrap_or_default();
            let last_observed: String = row.get(2).unwrap_or_default();
            let event_count: u64 = row.get(3).unwrap_or(0);
            hits.push(GroundedHit {
                file_path: project_path.clone(),
                summary: format!(
                    "LIST observed {event_count} activity events for this project between {} and {}. Exact project contents require the collector's granted file access.",
                    value_or(&first_observed, "an unknown start time"),
                    value_or(&last_observed, "an unknown end time"),
                ),
                why: Some(format!("project:{name}")),
                tags: Some("project,activity,collector".to_owned()),
                saved_at: if last_observed.is_empty() {
                    Utc::now().to_rfc3339()
                } else {
                    last_observed.clone()
                },
                score: 2_500 + matched * 100,
                source_system: "file_memory.activity".to_owned(),
                source_kind: EvidenceSourceKind::Event,
                extraction_method: "activity-project-registry-query-only".to_owned(),
                permissions_used: vec!["collector-derived-project-paths-read".to_owned()],
                metadata: json!({
                    "project": name,
                    "firstObserved": first_observed,
                    "lastObserved": last_observed,
                    "activityEventCount": event_count,
                    "contentsInspected": false,
                }),
            });
        }
        SearchResult {
            hits,
            records_examined: examined,
            warnings: Vec::new(),
        }
    }
}

fn project_hits(project: &Path, score: usize, terms: &[String]) -> Vec<GroundedHit> {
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

fn previewable_text_file(path: &Path) -> bool {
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

fn value_or<'a>(value: &'a str, fallback: &'a str) -> &'a str {
    if value.is_empty() { fallback } else { value }
}

fn home_relative(path: &str) -> String {
    let Some(home) = std::env::var_os("HOME") else {
        return path.to_owned();
    };
    Path::new(path)
        .strip_prefix(home)
        .map(|relative| relative.display().to_string())
        .unwrap_or_else(|_| path.to_owned())
}

fn normalize_name(value: &str) -> String {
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

fn text_matches_anchor(text: &str, term: &str) -> bool {
    normalize_name(text).contains(&normalize_name(term))
}

fn escape_like_pattern(value: &str) -> String {
    value
        .replace('\\', "\\\\")
        .replace('%', "\\%")
        .replace('_', "\\_")
}

fn term_matches(text: &str, term: &str) -> usize {
    text.matches(term).count()
        + usize::from((term.contains('-') || term.contains('_')) && text_matches_anchor(text, term))
}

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

async fn search_with_partial_results(source: &SearchSource, question: &str) -> SearchResult {
    let source = source.clone();
    let question = question.to_owned();
    // Catalog entries and observed projects live in the same SQLite database.
    // Search them sequentially on one blocking task so they cannot contend
    // with each other. Tokio cannot cancel spawn_blocking work after a timeout,
    // so per-source timeout wrappers would leak work and can report false
    // empty results while the underlying read is still running.
    let sources = tokio::task::spawn_blocking(move || {
        let catalog = source.search_catalog(&question);
        let activity = source.search_activity_projects(&question);
        let roots = source.search_explicit_project_roots(&question);
        (catalog, activity, roots)
    })
    .await;
    let mut result = SearchResult {
        hits: Vec::new(),
        records_examined: 0,
        warnings: Vec::new(),
    };
    match sources {
        Ok((catalog, activity, roots)) => {
            match catalog {
                Ok(catalog) => merge_results(&mut result, catalog),
                Err(error) => result.warnings.push(format!("LIST catalog: {error:#}")),
            }
            merge_results(&mut result, activity);
            merge_results(&mut result, roots);
        }
        Err(error) => result
            .warnings
            .push(format!("search worker stopped unexpectedly: {error}")),
    }
    result
        .hits
        .sort_by_key(|hit| (Reverse(hit.score), Reverse(hit.saved_at.clone())));
    result.hits.truncate(80);
    result
}

fn merge_results(target: &mut SearchResult, mut source: SearchResult) {
    target.records_examined += source.records_examined;
    target.hits.append(&mut source.hits);
    target.warnings.append(&mut source.warnings);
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

fn search_terms(question: &str) -> Vec<String> {
    let stop: HashSet<&str> = [
        "a",
        "about",
        "all",
        "and",
        "are",
        "associated",
        "did",
        "do",
        "file",
        "files",
        "find",
        "for",
        "from",
        "give",
        "i",
        "in",
        "is",
        "it",
        "layout",
        "me",
        "of",
        "on",
        "our",
        "project",
        "projects",
        "prove",
        "research",
        "show",
        "system",
        "systems",
        "tell",
        "that",
        "the",
        "this",
        "to",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "with",
        "work",
        "worked",
        "working",
        "you",
    ]
    .into_iter()
    .collect();
    let mut terms = question
        .to_lowercase()
        .split(|character: char| {
            !character.is_alphanumeric() && character != '-' && character != '_'
        })
        .filter(|term| term.len() > 1 && !stop.contains(*term))
        .map(str::to_owned)
        .collect::<Vec<_>>();
    terms.sort();
    terms.dedup();
    terms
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

fn source_kind_for_path(path: &str) -> EvidenceSourceKind {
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn question_terms_keep_project_identifiers() {
        assert_eq!(
            search_terms("Tell me about the kist-loop project"),
            vec!["kist-loop"]
        );
    }

    #[test]
    fn observed_project_search_filters_before_aggregation() {
        let temporary = tempfile::tempdir().expect("temporary catalog");
        let catalog = temporary.path().join("catalog.sqlite");
        let connection = Connection::open(&catalog).expect("create catalog");
        connection
            .execute_batch(
                "CREATE TABLE activity_events (
                    project_path TEXT,
                    occurred_at TEXT NOT NULL
                );
                CREATE INDEX idx_activity_events_project_time
                    ON activity_events(project_path, occurred_at);",
            )
            .expect("activity schema");
        let transaction = connection.unchecked_transaction().expect("transaction");
        for index in 0..20_000 {
            transaction
                .execute(
                    "INSERT INTO activity_events(project_path, occurred_at) VALUES (?1, ?2)",
                    rusqlite::params![
                        format!("/authorized/noise/project-{index}"),
                        "2026-08-12T00:00:00Z"
                    ],
                )
                .expect("noise activity");
        }
        transaction
            .execute(
                "INSERT INTO activity_events(project_path, occurred_at) VALUES (?1, ?2)",
                rusqlite::params!["/Users/example/kist_loops", "2026-08-12T04:00:00Z"],
            )
            .expect("matching activity");
        transaction.commit().expect("commit activity");

        let source = SearchSource::new(Some(catalog), Vec::new());
        let result = source.search_activity_projects("Tell me about kist-loops");
        assert_eq!(result.records_examined, 1);
        assert_eq!(result.hits.len(), 1);
        assert_eq!(result.hits[0].file_path, "/Users/example/kist_loops");
    }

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
