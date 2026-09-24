use super::projects::{
    escape_like_pattern, home_relative, normalize_name, project_hits, source_kind_for_path,
    term_matches, text_matches_anchor, value_or,
};
use anyhow::{Context, Result};
use chrono::Utc;
use list_contracts::EvidenceSourceKind;
use rusqlite::{Connection, OpenFlags};
use serde_json::{Value, json};
use std::{
    cmp::Reverse,
    collections::HashSet,
    path::{Path, PathBuf},
};

#[derive(Clone)]
pub struct SearchSource {
    catalog_path: Option<PathBuf>,
    project_roots: Vec<PathBuf>,
}

#[derive(Debug)]
pub(super) struct GroundedHit {
    pub(super) file_path: String,
    pub(super) summary: String,
    pub(super) why: Option<String>,
    pub(super) tags: Option<String>,
    pub(super) saved_at: String,
    pub(super) score: usize,
    pub(super) source_system: String,
    pub(super) source_kind: EvidenceSourceKind,
    pub(super) extraction_method: String,
    pub(super) permissions_used: Vec<String>,
    pub(super) metadata: Value,
}

#[derive(Debug)]
pub(super) struct SearchResult {
    pub(super) hits: Vec<GroundedHit>,
    pub(super) records_examined: u64,
    pub(super) warnings: Vec<String>,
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

    pub(super) fn location_is_indexed(&self, location: &str) -> bool {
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

pub(super) async fn search_with_partial_results(
    source: &SearchSource,
    question: &str,
) -> SearchResult {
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

pub(super) fn search_terms(question: &str) -> Vec<String> {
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
}
