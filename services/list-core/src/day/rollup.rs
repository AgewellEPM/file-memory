use super::{json_bool_map, local_naive, overlap_seconds, project_parent, table_exists};
use anyhow::{Result, anyhow};
use chrono::{Duration as ChronoDuration, NaiveDate, NaiveDateTime};
use rusqlite::{Connection, OptionalExtension, params};
use serde_json::Value;
use std::collections::{BTreeMap, HashMap};

const MAX_OBSERVED_GAP_SECONDS: f64 = 15.0;
const ENGAGED_IDLE_SECONDS: f64 = 150.0;
const HEALTHY_AFTER_SECONDS: i64 = 20;

#[derive(Clone, Debug)]
struct Snapshot {
    source: String,
    instance_id: String,
    occurred_at: NaiveDateTime,
    monotonic_seconds: Option<f64>,
    app: Option<String>,
    doc_path: Option<String>,
    project_path: Option<String>,
    idle_seconds: Option<f64>,
}

#[derive(Clone, Debug)]
struct Segment {
    start: NaiveDateTime,
    end: NaiveDateTime,
    priority: u8,
    app: Option<String>,
    doc_path: Option<String>,
    project_path: Option<String>,
    idle_seconds: Option<f64>,
}

#[derive(Default)]
pub(super) struct Rollup {
    pub(super) observed: f64,
    pub(super) engaged: f64,
    pub(super) focused: f64,
    pub(super) runtime: f64,
    pub(super) session: f64,
    pub(super) unknown: f64,
    pub(super) tracking_since: Option<String>,
    pub(super) last_observed_at: Option<String>,
    pub(super) collector_status: String,
    pub(super) collector_message: String,
    pub(super) permissions: BTreeMap<String, bool>,
    pub(super) missing_permissions: Vec<String>,
    pub(super) watch_roots: BTreeMap<String, String>,
    pub(super) unavailable_roots: Vec<String>,
    pub(super) event_count: u64,
    pub(super) mode: String,
    pub(super) apps: HashMap<String, f64>,
    pub(super) projects: HashMap<String, f64>,
}

pub(super) fn activity_rollup(
    connection: &Connection,
    date: NaiveDate,
    now: NaiveDateTime,
) -> Result<Rollup> {
    let lower = date
        .and_hms_opt(0, 0, 0)
        .ok_or_else(|| anyhow!("invalid day boundary"))?;
    let upper = lower + ChronoDuration::days(1);
    let scan_lower = lower - ChronoDuration::seconds(MAX_OBSERVED_GAP_SECONDS as i64);
    let scan_upper = upper + ChronoDuration::seconds(MAX_OBSERVED_GAP_SECONDS as i64);
    let has_events = table_exists(connection, "activity_events")?;
    let has_sessions = table_exists(connection, "activity_sessions")?;
    if !has_events && !has_sessions {
        return Ok(unobserved_rollup());
    }

    let mut all_events = Vec::new();
    if has_events {
        let mut statement = connection.prepare(
            "SELECT source,COALESCE(instance_id,''),event_type,occurred_at,monotonic_seconds,\
                    app,doc_path,project_path,idle_seconds,payload \
             FROM activity_events \
             WHERE datetime(occurred_at)>=datetime(?1) AND datetime(occurred_at)<datetime(?2) \
             ORDER BY datetime(occurred_at),id",
        )?;
        let rows = statement.query_map(
            params![scan_lower.to_string(), scan_upper.to_string()],
            |row| {
                Ok((
                    row.get::<_, String>(0)?,
                    row.get::<_, String>(1)?,
                    row.get::<_, String>(2)?,
                    row.get::<_, String>(3)?,
                    row.get::<_, Option<f64>>(4)?,
                    row.get::<_, Option<String>>(5)?,
                    row.get::<_, Option<String>>(6)?,
                    row.get::<_, Option<String>>(7)?,
                    row.get::<_, Option<f64>>(8)?,
                    row.get::<_, Option<String>>(9)?,
                ))
            },
        )?;
        for row in rows {
            let row = row?;
            if let Some(when) = local_naive(&row.3) {
                all_events.push((row, when));
            }
        }
    }
    let snapshots = all_events
        .iter()
        .filter(|(row, _)| row.2 == "snapshot")
        .map(|(row, occurred_at)| Snapshot {
            source: row.0.clone(),
            instance_id: row.1.clone(),
            occurred_at: *occurred_at,
            monotonic_seconds: row.4,
            app: row.5.clone(),
            doc_path: row.6.clone(),
            project_path: row.7.clone(),
            idle_seconds: row.8,
        })
        .collect::<Vec<_>>();

    if snapshots.is_empty() {
        return legacy_rollup(connection, date, has_sessions, all_events.len() as u64);
    }

    let mut groups: HashMap<(String, String), Vec<Snapshot>> = HashMap::new();
    for snapshot in &snapshots {
        groups
            .entry((snapshot.source.clone(), snapshot.instance_id.clone()))
            .or_default()
            .push(snapshot.clone());
    }
    let mut segments = Vec::new();
    for ((source, _), source_rows) in &mut groups {
        source_rows.sort_by(|left, right| {
            match (left.monotonic_seconds, right.monotonic_seconds) {
                (Some(left), Some(right)) => left.total_cmp(&right),
                (Some(_), None) => std::cmp::Ordering::Less,
                (None, Some(_)) => std::cmp::Ordering::Greater,
                (None, None) => left.occurred_at.cmp(&right.occurred_at),
            }
        });
        for pair in source_rows.windows(2) {
            let current = &pair[0];
            let following = &pair[1];
            let wall_delta =
                (following.occurred_at - current.occurred_at).num_milliseconds() as f64 / 1000.0;
            let delta = match (current.monotonic_seconds, following.monotonic_seconds) {
                (Some(current), Some(following))
                    if following > current && following - current <= MAX_OBSERVED_GAP_SECONDS =>
                {
                    following - current
                }
                _ => wall_delta,
            };
            if delta <= 0.0 || delta > MAX_OBSERVED_GAP_SECONDS {
                continue;
            }
            let end =
                current.occurred_at + ChronoDuration::milliseconds((delta * 1000.0).round() as i64);
            let start = current.occurred_at.max(lower);
            let end = end.min(upper);
            if end <= start {
                continue;
            }
            segments.push(Segment {
                start,
                end,
                priority: if source == "list-native" { 3 } else { 2 },
                app: current.app.clone(),
                doc_path: current.doc_path.clone(),
                project_path: current.project_path.clone(),
                idle_seconds: current.idle_seconds,
            });
        }
    }
    add_legacy_segments(
        connection,
        has_sessions,
        scan_lower,
        scan_upper,
        lower,
        upper,
        &mut segments,
    )?;

    let mut boundaries = segments
        .iter()
        .flat_map(|segment| [segment.start, segment.end])
        .collect::<Vec<_>>();
    boundaries.sort_unstable();
    boundaries.dedup();
    segments.sort_by_key(|segment| segment.start);
    let mut active: Vec<&Segment> = Vec::new();
    let mut segment_index = 0;
    let mut rollup = Rollup {
        mode: "evidence".to_owned(),
        event_count: all_events
            .iter()
            .filter(|(_, when)| *when >= lower && *when < upper)
            .count() as u64,
        ..Rollup::default()
    };
    for boundary in boundaries.windows(2) {
        let start = boundary[0];
        let end = boundary[1];
        while segment_index < segments.len() && segments[segment_index].start <= start {
            active.push(&segments[segment_index]);
            segment_index += 1;
        }
        active.retain(|segment| segment.end >= end);
        let Some(chosen) = active
            .iter()
            .filter(|segment| segment.start <= start && segment.end >= end)
            .max_by_key(|segment| segment.priority)
            .copied()
        else {
            continue;
        };
        let amount = (end - start).num_milliseconds() as f64 / 1000.0;
        rollup.observed += amount;
        if chosen
            .app
            .as_deref()
            .is_some_and(|app| !app.trim().is_empty())
        {
            rollup.focused += amount;
        }
        if chosen
            .app
            .as_deref()
            .is_some_and(|app| !app.trim().is_empty())
            && chosen
                .idle_seconds
                .is_some_and(|idle| idle < ENGAGED_IDLE_SECONDS)
        {
            rollup.engaged += amount;
            if let Some(app) = &chosen.app {
                *rollup.apps.entry(app.clone()).or_default() += amount;
            }
            if let Some(project) = chosen
                .project_path
                .as_deref()
                .filter(|value| !value.is_empty())
            {
                *rollup.projects.entry(project.to_owned()).or_default() += amount;
            } else if let Some(project) = chosen.doc_path.as_deref().and_then(project_parent) {
                *rollup.projects.entry(project).or_default() += amount;
            }
        }
    }

    let inferred = all_events
        .iter()
        .filter(|(row, when)| row.2 == "inferred_activity" && *when >= lower && *when < upper)
        .map(|(_, when)| *when)
        .collect::<Vec<_>>();
    let first = segments
        .iter()
        .map(|segment| segment.start)
        .chain(inferred.iter().copied())
        .min()
        .unwrap_or_else(|| snapshots[0].occurred_at.max(lower));
    let mut last = segments
        .iter()
        .map(|segment| segment.end)
        .chain(inferred.iter().copied())
        .max()
        .unwrap_or_else(|| {
            snapshots
                .last()
                .map(|row| row.occurred_at.min(upper))
                .unwrap_or(first)
        });

    let mut heartbeat_at = None;
    if table_exists(connection, "activity_heartbeats")? {
        let heartbeat = connection
            .query_row(
                "SELECT observed_at,status,permissions,details FROM activity_heartbeats \
                 ORDER BY datetime(observed_at) DESC LIMIT 1",
                [],
                |row| {
                    Ok((
                        row.get::<_, String>(0)?,
                        row.get::<_, String>(1)?,
                        row.get::<_, Option<String>>(2)?,
                        row.get::<_, Option<String>>(3)?,
                    ))
                },
            )
            .optional()?;
        if let Some((observed_at, raw_status, permissions, details)) = heartbeat {
            heartbeat_at = local_naive(&observed_at);
            rollup.permissions = json_bool_map(permissions.as_deref());
            let details: Value = details
                .as_deref()
                .and_then(|value| serde_json::from_str(value).ok())
                .unwrap_or(Value::Null);
            rollup.watch_roots = details
                .get("watch_root_status")
                .and_then(Value::as_object)
                .map(|roots| {
                    roots
                        .iter()
                        .filter_map(|(path, status)| {
                            status
                                .as_str()
                                .map(|status| (path.clone(), status.to_owned()))
                        })
                        .collect()
                })
                .unwrap_or_default();
            rollup.unavailable_roots = rollup
                .watch_roots
                .iter()
                .filter(|(_, status)| status.as_str() != "watching")
                .map(|(path, _)| path.clone())
                .collect();
            let privacy_mode = details
                .get("privacy_mode")
                .and_then(Value::as_str)
                .unwrap_or("balanced");
            let required = [
                ("accessibility", privacy_mode != "basic"),
                ("input_monitoring", privacy_mode != "basic"),
                (
                    "screen_recording",
                    privacy_mode == "deep"
                        && details.get("screen_capture").and_then(Value::as_str)
                            == Some("transitions"),
                ),
            ];
            rollup.missing_permissions = required
                .into_iter()
                .filter(|(name, required)| {
                    *required && !rollup.permissions.get(*name).copied().unwrap_or(false)
                })
                .map(|(name, _)| name.to_owned())
                .collect();
            let age = heartbeat_at
                .map(|at| (now - at).num_seconds().max(0))
                .unwrap_or(i64::MAX);
            if raw_status == "running" && age <= HEALTHY_AFTER_SECONDS {
                rollup.collector_status = "healthy".to_owned();
                rollup.collector_message = "Collector is live".to_owned();
            } else if raw_status == "paused" {
                rollup.collector_status = "paused".to_owned();
                rollup.collector_message = "Tracking is paused".to_owned();
            } else {
                rollup.collector_status = "stale".to_owned();
                rollup.collector_message = format!("No heartbeat for {age}s");
            }
        }
    }
    if rollup.collector_status.is_empty() {
        rollup.collector_status = "stale".to_owned();
        rollup.collector_message = "Collector heartbeat is unavailable".to_owned();
    }
    if date == now.date() {
        if let Some(heartbeat) = heartbeat_at.filter(|heartbeat| *heartbeat > last) {
            last = heartbeat.min(upper).min(now);
        }
    }
    rollup.session = ((last - first).num_milliseconds() as f64 / 1000.0).max(0.0);
    rollup.unknown = (rollup.session - rollup.observed).max(0.0);
    rollup.tracking_since = Some(first.format("%Y-%m-%dT%H:%M:%S").to_string());
    rollup.last_observed_at = Some(last.format("%Y-%m-%dT%H:%M:%S").to_string());
    rollup.runtime = command_runtime(&all_events, lower, upper, last.min(now))?;
    Ok(rollup)
}

fn legacy_rollup(
    connection: &Connection,
    date: NaiveDate,
    has_sessions: bool,
    event_count: u64,
) -> Result<Rollup> {
    if !has_sessions {
        return Ok(unobserved_rollup());
    }
    let lower = date.and_hms_opt(0, 0, 0).unwrap();
    let upper = lower + ChronoDuration::days(1);
    let mut rollup = Rollup {
        mode: "legacy".to_owned(),
        collector_status: "legacy".to_owned(),
        collector_message: "Legacy session estimate".to_owned(),
        event_count,
        ..Rollup::default()
    };
    let mut statement = connection.prepare(
        "SELECT app,started_at,ended_at,seconds FROM activity_sessions \
         WHERE datetime(ended_at)>=datetime(?1) AND datetime(started_at)<datetime(?2)",
    )?;
    let rows = statement.query_map(params![lower.to_string(), upper.to_string()], |row| {
        Ok((
            row.get::<_, String>(0)?,
            row.get::<_, String>(1)?,
            row.get::<_, String>(2)?,
            row.get::<_, i64>(3)?,
        ))
    })?;
    for row in rows {
        let (app, start, end, seconds) = row?;
        let (Some(start), Some(end)) = (local_naive(&start), local_naive(&end)) else {
            continue;
        };
        let wall = ((end - start).num_seconds() as f64).max(1.0);
        let overlap = overlap_seconds(start, end, lower, upper);
        let amount = (seconds.max(0) as f64).min(wall) * overlap / wall;
        rollup.engaged += amount;
        *rollup.apps.entry(app).or_default() += amount;
    }
    rollup.observed = rollup.engaged;
    rollup.focused = rollup.engaged;
    rollup.session = rollup.engaged;
    Ok(rollup)
}

fn unobserved_rollup() -> Rollup {
    Rollup {
        mode: "unobserved".to_owned(),
        collector_status: "unobserved".to_owned(),
        collector_message: "No collector evidence".to_owned(),
        ..Rollup::default()
    }
}

fn add_legacy_segments(
    connection: &Connection,
    has_sessions: bool,
    scan_lower: NaiveDateTime,
    scan_upper: NaiveDateTime,
    lower: NaiveDateTime,
    upper: NaiveDateTime,
    segments: &mut Vec<Segment>,
) -> Result<()> {
    if !has_sessions {
        return Ok(());
    }
    let mut statement = connection.prepare(
        "SELECT app,doc_path,started_at,ended_at,seconds FROM activity_sessions \
         WHERE datetime(ended_at)>=datetime(?1) AND datetime(started_at)<datetime(?2)",
    )?;
    let rows = statement.query_map(
        params![scan_lower.to_string(), scan_upper.to_string()],
        |row| {
            Ok((
                row.get::<_, String>(0)?,
                row.get::<_, Option<String>>(1)?,
                row.get::<_, String>(2)?,
                row.get::<_, String>(3)?,
                row.get::<_, i64>(4)?,
            ))
        },
    )?;
    for row in rows {
        let (app, doc_path, start, end, seconds) = row?;
        let (Some(start), Some(wall_end)) = (local_naive(&start), local_naive(&end)) else {
            continue;
        };
        let end = wall_end.max(start + ChronoDuration::seconds(seconds.max(0)));
        let start = start.max(lower);
        let end = end.min(upper);
        if end > start {
            segments.push(Segment {
                start,
                end,
                priority: 1,
                app: Some(app),
                doc_path,
                project_path: None,
                idle_seconds: Some(0.0),
            });
        }
    }
    Ok(())
}

type RawEvent = (
    (
        String,
        String,
        String,
        String,
        Option<f64>,
        Option<String>,
        Option<String>,
        Option<String>,
        Option<f64>,
        Option<String>,
    ),
    NaiveDateTime,
);

fn command_runtime(
    events: &[RawEvent],
    lower: NaiveDateTime,
    upper: NaiveDateTime,
    runtime_end: NaiveDateTime,
) -> Result<f64> {
    let mut starts: HashMap<String, NaiveDateTime> = HashMap::new();
    let mut runtime = 0.0;
    for (row, when) in events {
        if row.2 != "command_start" && row.2 != "command_end" {
            continue;
        }
        let payload: Value = row
            .9
            .as_deref()
            .and_then(|raw| serde_json::from_str(raw).ok())
            .unwrap_or(Value::Null);
        let Some(command_id) = payload
            .get("command_id")
            .and_then(Value::as_str)
            .filter(|value| !value.is_empty())
        else {
            continue;
        };
        if row.2 == "command_start" {
            starts.insert(command_id.to_owned(), *when);
        } else if let Some(start) = starts.remove(command_id) {
            runtime += overlap_seconds(start, *when, lower, upper);
        }
    }
    for start in starts.into_values() {
        runtime += overlap_seconds(start, runtime_end, lower, upper);
    }
    Ok(runtime)
}
