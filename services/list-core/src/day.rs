use crate::AppState;
use anyhow::{Context, Result, anyhow};
use chrono::{DateTime, Duration as ChronoDuration, Local, NaiveDate, NaiveDateTime, Utc};
use list_contracts::{
    DAY_INDEX_SCHEMA_V1, DAY_SUMMARY_SCHEMA_V1, DayEntryV1, DayEvidenceReceiptV1, DayIndexItemV1,
    DayIndexV1, DayMachineSummaryV1, DayRankedMetricV1, DaySummaryV1, DayTimelineEventV1,
};
use rusqlite::{Connection, OpenFlags, OptionalExtension, params};
use serde_json::Value;
use std::{
    collections::{BTreeMap, HashMap, HashSet},
    path::Path,
};

const MAX_OBSERVED_GAP_SECONDS: f64 = 15.0;
const ENGAGED_IDLE_SECONDS: f64 = 150.0;
const HEALTHY_AFTER_SECONDS: i64 = 20;

#[derive(Clone, Debug)]
struct Snapshot {
    machine_id: String,
    machine_name: String,
    platform: String,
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
    machine_id: String,
    machine_name: String,
    platform: String,
    start: NaiveDateTime,
    end: NaiveDateTime,
    priority: u8,
    app: Option<String>,
    doc_path: Option<String>,
    project_path: Option<String>,
    idle_seconds: Option<f64>,
}

#[derive(Default)]
struct Rollup {
    observed: f64,
    engaged: f64,
    focused: f64,
    runtime: f64,
    session: f64,
    unknown: f64,
    tracking_since: Option<String>,
    last_observed_at: Option<String>,
    collector_status: String,
    collector_message: String,
    permissions: BTreeMap<String, bool>,
    missing_permissions: Vec<String>,
    watch_roots: BTreeMap<String, String>,
    unavailable_roots: Vec<String>,
    event_count: u64,
    mode: String,
    apps: HashMap<String, f64>,
    projects: HashMap<String, f64>,
    machines: Vec<DayMachineSummaryV1>,
}

pub(crate) async fn index(state: &AppState, limit: usize) -> Result<DayIndexV1> {
    let path = state
        .source
        .catalog_path()
        .map(Path::to_path_buf)
        .ok_or_else(|| anyhow!("LIST activity catalog is not configured"))?;
    tokio::task::spawn_blocking(move || day_index(&path, limit.clamp(1, 366)))
        .await
        .context("join day index reader")?
}

pub(crate) async fn summary(state: &AppState, date: NaiveDate) -> Result<DaySummaryV1> {
    let path = state
        .source
        .catalog_path()
        .map(Path::to_path_buf)
        .ok_or_else(|| anyhow!("LIST activity catalog is not configured"))?;
    tokio::task::spawn_blocking(move || build_summary(&path, date, Local::now().naive_local()))
        .await
        .context("join day summary reader")?
}

fn open_catalog(path: &Path) -> Result<Connection> {
    let connection = Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
    )
    .with_context(|| format!("open LIST catalog read-only: {}", path.display()))?;
    connection.execute_batch("PRAGMA query_only = ON; PRAGMA busy_timeout = 3000;")?;
    Ok(connection)
}

fn table_exists(connection: &Connection, table: &str) -> Result<bool> {
    Ok(connection
        .query_row(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?1 LIMIT 1",
            [table],
            |_| Ok(()),
        )
        .optional()?
        .is_some())
}

fn day_index(path: &Path, limit: usize) -> Result<DayIndexV1> {
    let connection = open_catalog(path)?;
    let mut days: HashMap<String, DayIndexItemV1> = HashMap::new();
    if table_exists(&connection, "entries")? {
        let mut statement = connection.prepare(
            "SELECT date(saved_at), COUNT(DISTINCT id), MIN(saved_at), MAX(saved_at) \
             FROM entries WHERE saved_at IS NOT NULL \
               AND COALESCE(tags,'') NOT LIKE '%journal%' GROUP BY date(saved_at)",
        )?;
        let rows = statement.query_map([], |row| {
            Ok((
                row.get::<_, Option<String>>(0)?,
                row.get::<_, u64>(1)?,
                row.get::<_, Option<String>>(2)?,
                row.get::<_, Option<String>>(3)?,
            ))
        })?;
        for row in rows {
            let (Some(date), count, first, last) = row? else {
                continue;
            };
            days.insert(
                date.clone(),
                DayIndexItemV1 {
                    date,
                    item_count: count,
                    event_count: 0,
                    first_observed_at: first,
                    last_observed_at: last,
                },
            );
        }
    }
    if table_exists(&connection, "activity_events")? {
        let mut statement = connection.prepare(
            "SELECT date(occurred_at), COUNT(*), MIN(occurred_at), MAX(occurred_at) \
             FROM activity_events WHERE occurred_at IS NOT NULL GROUP BY date(occurred_at)",
        )?;
        let rows = statement.query_map([], |row| {
            Ok((
                row.get::<_, Option<String>>(0)?,
                row.get::<_, u64>(1)?,
                row.get::<_, Option<String>>(2)?,
                row.get::<_, Option<String>>(3)?,
            ))
        })?;
        for row in rows {
            let (Some(date), count, first, last) = row? else {
                continue;
            };
            let item = days.entry(date.clone()).or_insert(DayIndexItemV1 {
                date,
                item_count: 0,
                event_count: 0,
                first_observed_at: None,
                last_observed_at: None,
            });
            item.event_count = count;
            item.first_observed_at = min_timestamp(item.first_observed_at.take(), first);
            item.last_observed_at = max_timestamp(item.last_observed_at.take(), last);
        }
    }
    let mut days = days.into_values().collect::<Vec<_>>();
    days.sort_by(|left, right| right.date.cmp(&left.date));
    days.truncate(limit);
    let response = DayIndexV1 {
        schema_version: DAY_INDEX_SCHEMA_V1.to_owned(),
        days,
        source_records_modified: 0,
        generated_at: Utc::now(),
    };
    response.validate()?;
    Ok(response)
}

fn build_summary(path: &Path, date: NaiveDate, now: NaiveDateTime) -> Result<DaySummaryV1> {
    let connection = open_catalog(path)?;
    let rollup = activity_rollup(&connection, date, now)?;
    let entries = collect_entries(&connection, date)?;
    let timeline = collect_timeline(&connection, date)?;
    let top_topics = top_topics(&entries);
    let apps = ranked(&rollup.apps, 8);
    let mut projects = ranked(&rollup.projects, 8);
    if projects.is_empty() {
        let mut counts: HashMap<String, u64> = HashMap::new();
        for project in entries.iter().filter_map(|entry| entry.project.as_deref()) {
            *counts.entry(project.to_owned()).or_default() += 1;
        }
        let mut counts = counts.into_iter().collect::<Vec<_>>();
        counts.sort_by(|left, right| right.1.cmp(&left.1).then_with(|| left.0.cmp(&right.0)));
        projects = counts
            .into_iter()
            .take(8)
            .map(|(name, _)| DayRankedMetricV1 { name, seconds: 0 })
            .collect();
    }
    let screenshots = entries
        .iter()
        .filter(|entry| entry.source_kind == "image")
        .count() as u64;
    let conversations = entries
        .iter()
        .filter(|entry| {
            entry
                .tags
                .iter()
                .any(|tag| tag.eq_ignore_ascii_case("conversation"))
        })
        .count() as u64;
    let notes = entries
        .iter()
        .filter(|entry| entry.source_kind == "note")
        .count() as u64;
    let project_names = projects
        .iter()
        .map(|project| project.name.clone())
        .chain(entries.iter().filter_map(|entry| entry.project.clone()))
        .collect::<HashSet<_>>();
    let narrative = narrative(&entries, &rollup, &apps, &projects);
    let response = DaySummaryV1 {
        schema_version: DAY_SUMMARY_SCHEMA_V1.to_owned(),
        date: date.to_string(),
        generated_at: Utc::now(),
        narrative,
        items_captured: entries.len() as u64,
        screenshots,
        conversations,
        notes,
        projects_observed: project_names.len() as u64,
        top_topics,
        apps,
        projects,
        entries,
        activity_timeline: timeline,
        machines: rollup.machines,
        receipt: DayEvidenceReceiptV1 {
            mode: rollup.mode,
            events_examined: rollup.event_count,
            observed_seconds: rounded(rollup.observed),
            engaged_seconds: rounded(rollup.engaged),
            focused_seconds: rounded(rollup.focused),
            runtime_seconds: rounded(rollup.runtime),
            session_seconds: rounded(rollup.session),
            unknown_seconds: rounded(rollup.unknown),
            coverage_percent: if rollup.session > 0.0 {
                ((rollup.observed / rollup.session) * 1000.0).round() / 10.0
            } else {
                0.0
            },
            tracking_since: rollup.tracking_since,
            last_observed_at: rollup.last_observed_at,
            collector_status: rollup.collector_status,
            collector_message: rollup.collector_message,
            permissions: rollup.permissions,
            missing_permissions: rollup.missing_permissions,
            watch_roots: rollup.watch_roots,
            unavailable_roots: rollup.unavailable_roots,
            source_records_modified: 0,
        },
    };
    response.validate()?;
    Ok(response)
}

fn activity_rollup(connection: &Connection, date: NaiveDate, now: NaiveDateTime) -> Result<Rollup> {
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
        let machine_projection = if column_exists(connection, "activity_events", "machine_id")? {
            "machine_id,COALESCE(machine_name,machine_id),COALESCE(platform,'unknown')"
        } else {
            "'legacy-local','Legacy Mac','unknown'"
        };
        let query = format!(
            "SELECT source,COALESCE(instance_id,''),event_type,occurred_at,monotonic_seconds,\
                    app,doc_path,project_path,idle_seconds,payload,{machine_projection} \
             FROM activity_events \
             WHERE occurred_at>=?1 AND occurred_at<?2 \
             ORDER BY occurred_at,id"
        );
        let mut statement = connection.prepare(&query)?;
        let rows = statement.query_map(
            params![catalog_timestamp(scan_lower), catalog_timestamp(scan_upper)],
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
                    row.get::<_, String>(10)?,
                    row.get::<_, String>(11)?,
                    row.get::<_, String>(12)?,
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
            machine_id: row.10.clone(),
            machine_name: row.11.clone(),
            platform: row.12.clone(),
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

    let mut groups: HashMap<(String, String, String), Vec<Snapshot>> = HashMap::new();
    for snapshot in &snapshots {
        groups
            .entry((
                snapshot.machine_id.clone(), snapshot.source.clone(),
                snapshot.instance_id.clone(),
            ))
            .or_default()
            .push(snapshot.clone());
    }
    let mut segments = Vec::new();
    for ((_machine_id, source, _), source_rows) in &mut groups {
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
                machine_id: current.machine_id.clone(),
                machine_name: current.machine_name.clone(),
                platform: current.platform.clone(),
                start,
                end,
                priority: if source == "list-native" || source == "list-windows" {
                    3
                } else {
                    2
                },
                app: current.app.clone(),
                doc_path: current.doc_path.clone(),
                project_path: current.project_path.clone(),
                idle_seconds: current.idle_seconds,
            });
        }
    }
    let local_machine = catalog_local_machine(connection)?;
    add_legacy_segments(
        connection,
        has_sessions,
        scan_lower,
        scan_upper,
        lower,
        upper,
        &local_machine,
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
    let mut machine_rollups: HashMap<String, Rollup> = HashMap::new();
    let mut machine_metadata: HashMap<String, (String, String)> = HashMap::new();
    for snapshot in &snapshots {
        machine_rollups
            .entry(snapshot.machine_id.clone())
            .or_insert_with(|| Rollup {
                mode: "evidence".to_owned(),
                ..Rollup::default()
            });
        machine_metadata.insert(
            snapshot.machine_id.clone(),
            (snapshot.machine_name.clone(), snapshot.platform.clone()),
        );
    }
    for boundary in boundaries.windows(2) {
        let start = boundary[0];
        let end = boundary[1];
        while segment_index < segments.len() && segments[segment_index].start <= start {
            active.push(&segments[segment_index]);
            segment_index += 1;
        }
        active.retain(|segment| segment.end >= end);
        let mut selected_by_machine: HashMap<&str, &Segment> = HashMap::new();
        for segment in active
            .iter()
            .filter(|segment| segment.start <= start && segment.end >= end)
            .copied()
        {
            let selected = selected_by_machine.get(segment.machine_id.as_str()).copied();
            if selected.map_or(true, |selected| segment.priority > selected.priority) {
                selected_by_machine.insert(segment.machine_id.as_str(), segment);
            }
        }
        if selected_by_machine.is_empty() {
            continue;
        }
        let amount = (end - start).num_milliseconds() as f64 / 1000.0;
        rollup.observed += amount;
        let any_focused = selected_by_machine.values().any(|segment| {
            segment.app.as_deref().is_some_and(|app| !app.trim().is_empty())
        });
        if any_focused {
            rollup.focused += amount;
        }
        let any_engaged = selected_by_machine.values().any(|segment| {
            segment.app.as_deref().is_some_and(|app| !app.trim().is_empty())
                && segment.idle_seconds.is_some_and(|idle| idle < ENGAGED_IDLE_SECONDS)
        });
        if any_engaged {
            rollup.engaged += amount;
        }
        for selected in selected_by_machine.values().copied() {
            let machine = machine_rollups
                .entry(selected.machine_id.clone())
                .or_insert_with(|| Rollup {
                    mode: "evidence".to_owned(),
                    ..Rollup::default()
                });
            machine_metadata.insert(
                selected.machine_id.clone(),
                (selected.machine_name.clone(), selected.platform.clone()),
            );
            machine.observed += amount;
            let focused = selected
                .app
                .as_deref()
                .is_some_and(|app| !app.trim().is_empty());
            if focused {
                machine.focused += amount;
            }
            let engaged = focused
                && selected.idle_seconds.is_some_and(|idle| idle < ENGAGED_IDLE_SECONDS);
            if !engaged {
                continue;
            }
            machine.engaged += amount;
            if let Some(app) = &selected.app {
                *machine.apps.entry(app.clone()).or_default() += amount;
                *rollup.apps.entry(app.clone()).or_default() += amount;
            }
            if let Some(project) = selected
                .project_path
                .as_deref()
                .filter(|value| !value.is_empty())
            {
                *machine.projects.entry(project.to_owned()).or_default() += amount;
                *rollup.projects.entry(project.to_owned()).or_default() += amount;
            } else if let Some(project) = selected.doc_path.as_deref().and_then(project_parent) {
                *machine.projects.entry(project.clone()).or_default() += amount;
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
                 ORDER BY observed_at DESC LIMIT 1",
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
    let heartbeat_has_machine = table_exists(connection, "activity_heartbeats")?
        && column_exists(connection, "activity_heartbeats", "machine_id")?;
    let mut machines = Vec::new();
    for (machine_id, mut machine) in machine_rollups {
        let machine_inferred = all_events
            .iter()
            .filter(|(row, when)| {
                row.10 == machine_id && row.2 == "inferred_activity"
                    && *when >= lower && *when < upper
            })
            .map(|(_, when)| *when)
            .collect::<Vec<_>>();
        let machine_first = segments
            .iter()
            .filter(|segment| segment.machine_id == machine_id)
            .map(|segment| segment.start)
            .chain(machine_inferred.iter().copied())
            .min()
            .or_else(|| {
                snapshots.iter()
                    .filter(|snapshot| snapshot.machine_id == machine_id)
                    .map(|snapshot| snapshot.occurred_at.max(lower))
                    .min()
            });
        let mut machine_last = segments
            .iter()
            .filter(|segment| segment.machine_id == machine_id)
            .map(|segment| segment.end)
            .chain(machine_inferred.iter().copied())
            .max()
            .or_else(|| {
                snapshots.iter()
                    .filter(|snapshot| snapshot.machine_id == machine_id)
                    .map(|snapshot| snapshot.occurred_at.min(upper))
                    .max()
            });
        let heartbeat = if heartbeat_has_machine {
            connection.query_row(
                "SELECT observed_at,status FROM activity_heartbeats WHERE machine_id=?1 \
                 ORDER BY observed_at DESC LIMIT 1",
                [&machine_id],
                |row| Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?)),
            ).optional()?
        } else if machine_id == "legacy-local" && table_exists(connection, "activity_heartbeats")? {
            connection.query_row(
                "SELECT observed_at,status FROM activity_heartbeats \
                 ORDER BY observed_at DESC LIMIT 1",
                [],
                |row| Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?)),
            ).optional()?
        } else {
            None
        };
        let (collector_status, collector_message) = if let Some((observed, status)) = heartbeat {
            let observed_at = local_naive(&observed);
            if date == now.date() {
                if let Some(observed_at) = observed_at {
                    if machine_last.map_or(true, |last| observed_at > last) {
                        machine_last = Some(observed_at.min(upper).min(now));
                    }
                }
            }
            let age = observed_at.map(|at| (now - at).num_seconds().max(0)).unwrap_or(i64::MAX);
            if status == "running" && age <= HEALTHY_AFTER_SECONDS {
                ("healthy".to_owned(), "Collector is live".to_owned())
            } else if status == "paused" {
                ("paused".to_owned(), "Tracking is paused".to_owned())
            } else {
                ("stale".to_owned(), format!("No heartbeat for {age}s"))
            }
        } else {
            ("stale".to_owned(), "Collector heartbeat is unavailable".to_owned())
        };
        let (session, tracking_since, last_observed_at) = match (machine_first, machine_last) {
            (Some(first), Some(last)) => (
                ((last - first).num_milliseconds() as f64 / 1000.0).max(0.0),
                Some(first.format("%Y-%m-%dT%H:%M:%S").to_string()),
                Some(last.format("%Y-%m-%dT%H:%M:%S").to_string()),
            ),
            _ => (0.0, None, None),
        };
        machine.session = session;
        machine.unknown = (session - machine.observed).max(0.0);
        machine.event_count = all_events.iter().filter(|(row, when)| {
            row.10 == machine_id && *when >= lower && *when < upper
        }).count() as u64;
        let (machine_name, platform) = machine_metadata
            .remove(&machine_id)
            .unwrap_or_else(|| (machine_id.clone(), "unknown".to_owned()));
        machines.push(DayMachineSummaryV1 {
            machine_id,
            machine_name,
            platform,
            events_examined: machine.event_count,
            observed_seconds: rounded(machine.observed),
            engaged_seconds: rounded(machine.engaged),
            focused_seconds: rounded(machine.focused),
            runtime_seconds: rounded(machine.runtime),
            session_seconds: rounded(machine.session),
            unknown_seconds: rounded(machine.unknown),
            coverage_percent: if machine.session > 0.0 {
                ((machine.observed / machine.session) * 1000.0).round() / 10.0
            } else {
                0.0
            },
            tracking_since,
            last_observed_at,
            collector_status,
            collector_message,
            apps: ranked(&machine.apps, 8),
            projects: ranked(&machine.projects, 8),
        });
    }
    machines.sort_by(|left, right| {
        right.observed_seconds.cmp(&left.observed_seconds)
            .then_with(|| left.machine_name.cmp(&right.machine_name))
    });
    rollup.machines = machines;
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
    local_machine: &(String, String, String),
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
                machine_id: local_machine.0.clone(),
                machine_name: local_machine.1.clone(),
                platform: local_machine.2.clone(),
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

fn catalog_local_machine(connection: &Connection) -> Result<(String, String, String)> {
    if table_exists(connection, "activity_events")?
        && column_exists(connection, "activity_events", "machine_id")?
    {
        let identity = connection.query_row(
            "SELECT machine_id,COALESCE(machine_name,machine_id),COALESCE(platform,'macos') \
             FROM activity_events WHERE platform='macos' \
             ORDER BY id DESC LIMIT 1",
            [],
            |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
        ).optional()?;
        if let Some(identity) = identity {
            return Ok(identity);
        }
    }
    Ok((
        "legacy-local".to_owned(),
        "Legacy Mac".to_owned(),
        "unknown".to_owned(),
    ))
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
        String,
        String,
        String,
    ),
    NaiveDateTime,
);

fn command_runtime(
    events: &[RawEvent],
    lower: NaiveDateTime,
    upper: NaiveDateTime,
    runtime_end: NaiveDateTime,
) -> Result<f64> {
    let mut starts: HashMap<(String, String), NaiveDateTime> = HashMap::new();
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
        let key = (row.10.clone(), command_id.to_owned());
        if row.2 == "command_start" {
            starts.insert(key, *when);
        } else if let Some(start) = starts.remove(&key) {
            runtime += overlap_seconds(start, *when, lower, upper);
        }
    }
    for start in starts.into_values() {
        runtime += overlap_seconds(start, runtime_end, lower, upper);
    }
    Ok(runtime)
}

fn collect_entries(connection: &Connection, date: NaiveDate) -> Result<Vec<DayEntryV1>> {
    if !table_exists(connection, "entries")? {
        return Ok(Vec::new());
    }
    let has_linked_to = column_exists(connection, "entries", "linked_to")?;
    let has_origin = column_exists(connection, "entries", "origin")?;
    let linked = if has_linked_to { "linked_to" } else { "NULL" };
    let origin = if has_origin { "origin" } else { "NULL" };
    let query = format!(
        "SELECT id,file_path,summary,why,tags,saved_at,{linked},{origin} FROM entries \
         WHERE date(saved_at)=?1 ORDER BY datetime(saved_at) DESC LIMIT 240"
    );
    let mut statement = connection.prepare(&query)?;
    let rows = statement.query_map([date.to_string()], |row| {
        Ok((
            row.get::<_, i64>(0)?,
            row.get::<_, String>(1)?,
            row.get::<_, String>(2)?,
            row.get::<_, Option<String>>(3)?,
            row.get::<_, Option<String>>(4)?,
            row.get::<_, String>(5)?,
            row.get::<_, Option<String>>(6)?,
            row.get::<_, Option<String>>(7)?,
        ))
    })?;
    let mut entries = Vec::new();
    for row in rows {
        let (id, location, summary, why, raw_tags, saved_at, linked_to, origin) = row?;
        let tags = split_tags(raw_tags.as_deref());
        if tags.iter().any(|tag| tag.eq_ignore_ascii_case("journal")) {
            continue;
        }
        let source_kind = source_kind(&location, &tags);
        let title = Path::new(&location)
            .file_name()
            .and_then(|name| name.to_str())
            .filter(|name| !name.is_empty())
            .unwrap_or("Untitled")
            .to_owned();
        entries.push(DayEntryV1 {
            id: format!("entry-{id}"),
            location: location.clone(),
            title,
            summary,
            why,
            tags,
            project: linked_to.or(origin),
            saved_at,
            thumbnail_location: (source_kind == "image").then_some(location),
            source_kind,
        });
    }
    Ok(entries)
}

fn collect_timeline(connection: &Connection, date: NaiveDate) -> Result<Vec<DayTimelineEventV1>> {
    if !table_exists(connection, "activity_events")? {
        return Ok(Vec::new());
    }
    let lower = date.and_hms_opt(0, 0, 0).unwrap();
    let upper = lower + ChronoDuration::days(1);
    let machine_projection = if column_exists(connection, "activity_events", "machine_id")? {
        "machine_id,COALESCE(machine_name,machine_id),COALESCE(platform,'unknown')"
    } else {
        "'legacy-local','Legacy Mac','unknown'"
    };
    let query = format!(
        "SELECT id,event_type,occurred_at,app,window_title,doc_path,project_path,volume_path,inferred,payload,{machine_projection} \
         FROM activity_events WHERE occurred_at>=?1 AND occurred_at<?2 \
         AND event_type IN ('app_activated','command_start','command_end','file_changed','volume_mounted',\
           'volume_unmounted','system_sleep','system_wake','session_inactive','session_active',\
           'screen_capture','collector_started','inferred_activity','session_start','session_end') \
         ORDER BY occurred_at DESC LIMIT 500"
    );
    let mut statement = connection.prepare(&query)?;
    let rows = statement.query_map(
        params![catalog_timestamp(lower), catalog_timestamp(upper)],
        |row| {
        Ok((
            row.get::<_, i64>(0)?,
            row.get::<_, String>(1)?,
            row.get::<_, String>(2)?,
            row.get::<_, Option<String>>(3)?,
            row.get::<_, Option<String>>(4)?,
            row.get::<_, Option<String>>(5)?,
            row.get::<_, Option<String>>(6)?,
            row.get::<_, Option<String>>(7)?,
            row.get::<_, i64>(8)?,
            row.get::<_, Option<String>>(9)?,
            row.get::<_, String>(10)?,
            row.get::<_, String>(11)?,
            row.get::<_, String>(12)?,
        ))
        },
    )?;
    let mut timeline = Vec::new();
    let mut seen = HashSet::new();
    let mut file_changes = 0;
    for row in rows {
        let (
            id,
            event_type,
            occurred_at,
            app,
            window_title,
            doc_path,
            project_path,
            volume_path,
            inferred,
            payload,
            machine_id,
            machine_name,
            platform,
        ) = row?;
        if event_type == "file_changed" && file_changes >= 5 {
            continue;
        }
        let location = doc_path.or(volume_path);
        if location.as_deref().is_some_and(is_internal_artifact) {
            continue;
        }
        let minute = occurred_at.get(..16).unwrap_or(&occurred_at);
        if !seen.insert((
            machine_id.clone(),
            event_type.clone(),
            app.clone(),
            location.clone(),
            minute.to_owned(),
        )) {
            continue;
        }
        if event_type == "file_changed" {
            file_changes += 1;
        }
        let payload: Value = payload
            .as_deref()
            .and_then(|raw| serde_json::from_str(raw).ok())
            .unwrap_or(Value::Null);
        let detail = payload
            .get("command")
            .or_else(|| payload.get("subject"))
            .or_else(|| payload.get("summary"))
            .and_then(Value::as_str)
            .map(ToOwned::to_owned)
            .or_else(|| window_title.clone())
            .or_else(|| project_path.clone())
            .or_else(|| location.as_ref().map(|value| file_name(value)))
            .or_else(|| app.clone())
            .unwrap_or_default();
        let label = timeline_label(&event_type, app.as_deref(), location.as_deref());
        timeline.push(DayTimelineEventV1 {
            id: format!("activity-{id}"),
            event_type,
            occurred_at,
            label,
            detail: detail.chars().take(180).collect(),
            app,
            location,
            project: project_path,
            machine_id: Some(machine_id),
            machine_name: Some(machine_name),
            platform: Some(platform),
            inferred: inferred != 0,
        });
        if timeline.len() >= 20 {
            break;
        }
    }
    Ok(timeline)
}

fn narrative(
    entries: &[DayEntryV1],
    rollup: &Rollup,
    apps: &[DayRankedMetricV1],
    projects: &[DayRankedMetricV1],
) -> String {
    if entries.is_empty() && rollup.observed == 0.0 {
        return "The day is still quiet. LIST has no direct collector evidence or captured items for this date.".to_owned();
    }
    let mut project_names = projects
        .iter()
        .take(3)
        .map(|item| display_project(&item.name))
        .collect::<Vec<_>>();
    if project_names.is_empty() {
        let mut counts: HashMap<String, usize> = HashMap::new();
        for project in entries.iter().filter_map(|entry| entry.project.as_deref()) {
            *counts.entry(project.to_owned()).or_default() += 1;
        }
        let mut counts = counts.into_iter().collect::<Vec<_>>();
        counts.sort_by(|left, right| right.1.cmp(&left.1).then_with(|| left.0.cmp(&right.0)));
        project_names = counts
            .into_iter()
            .take(3)
            .map(|(name, _)| display_project(&name))
            .collect();
    }
    let app_names = apps
        .iter()
        .take(3)
        .map(|item| item.name.clone())
        .collect::<Vec<_>>();
    let mut first = Vec::new();
    if !project_names.is_empty() {
        first.push(format!("Work centered on {}.", human_join(&project_names)));
    }
    if rollup.engaged > 0.0 {
        let apps = if app_names.is_empty() {
            String::new()
        } else {
            format!(" across {}", human_join(&app_names))
        };
        first.push(format!(
            "LIST measured {} of engaged input{apps}.",
            duration(rounded(rollup.engaged))
        ));
    }
    if rollup.observed > 0.0 {
        first.push(format!(
            "{} of the session is backed by direct activity evidence.",
            duration(rounded(rollup.observed))
        ));
    }
    if !entries.is_empty() {
        first.push(format!(
            "The record contains {} captured item{}.",
            entries.len(),
            if entries.len() == 1 { "" } else { "s" }
        ));
    }
    let mut second = Vec::new();
    if rollup.unknown > 0.0 {
        second.push(format!("{} remains unknown because the collector has no direct coverage for those gaps; LIST does not label that time idle.", duration(rounded(rollup.unknown))));
    }
    if !rollup.missing_permissions.is_empty() {
        second.push(format!(
            "Coverage can improve after granting {}.",
            human_join(
                &rollup
                    .missing_permissions
                    .iter()
                    .map(|value| value.replace('_', " "))
                    .collect::<Vec<_>>()
            )
        ));
    }
    format!(
        "{}{}",
        first.join(" "),
        if second.is_empty() {
            String::new()
        } else {
            format!("\n\n{}", second.join(" "))
        }
    )
}

fn ranked(values: &HashMap<String, f64>, limit: usize) -> Vec<DayRankedMetricV1> {
    let mut values = values
        .iter()
        .map(|(name, seconds)| DayRankedMetricV1 {
            name: name.clone(),
            seconds: rounded(*seconds),
        })
        .collect::<Vec<_>>();
    values.sort_by(|left, right| {
        right
            .seconds
            .cmp(&left.seconds)
            .then_with(|| left.name.cmp(&right.name))
    });
    values.truncate(limit);
    values
}

fn top_topics(entries: &[DayEntryV1]) -> Vec<String> {
    let ignored = [
        "png",
        "jpg",
        "jpeg",
        "image",
        "screenshot",
        "daily",
        "journal",
    ];
    let mut counts: HashMap<String, (String, usize)> = HashMap::new();
    for entry in entries {
        for topic in entry.tags.iter().chain(entry.project.iter()) {
            let topic = topic.trim();
            if topic.is_empty() || ignored.contains(&topic.to_ascii_lowercase().as_str()) {
                continue;
            }
            let key = topic.to_ascii_lowercase();
            let value = counts.entry(key).or_insert((topic.to_owned(), 0));
            value.1 += 1;
        }
    }
    let mut counts = counts.into_values().collect::<Vec<_>>();
    counts.sort_by(|left, right| right.1.cmp(&left.1).then_with(|| left.0.cmp(&right.0)));
    counts.into_iter().take(5).map(|(name, _)| name).collect()
}

fn column_exists(connection: &Connection, table: &str, column: &str) -> Result<bool> {
    let mut statement = connection.prepare(&format!("PRAGMA table_info({table})"))?;
    let names = statement.query_map([], |row| row.get::<_, String>(1))?;
    for name in names {
        if name? == column {
            return Ok(true);
        }
    }
    Ok(false)
}

fn local_naive(value: &str) -> Option<NaiveDateTime> {
    DateTime::parse_from_rfc3339(value)
        .ok()
        .map(|value| value.with_timezone(&Local).naive_local())
        .or_else(|| NaiveDateTime::parse_from_str(value, "%Y-%m-%dT%H:%M:%S%.f").ok())
        .or_else(|| NaiveDateTime::parse_from_str(value, "%Y-%m-%d %H:%M:%S%.f").ok())
}

fn catalog_timestamp(value: NaiveDateTime) -> String {
    // Activity facts are normalized to local, millisecond ISO-8601 strings at
    // ingestion. Matching that representation keeps range queries on the
    // occurred_at indexes instead of forcing a full-catalog datetime() scan.
    value.format("%Y-%m-%dT%H:%M:%S%.3f").to_string()
}

fn json_bool_map(raw: Option<&str>) -> BTreeMap<String, bool> {
    raw.and_then(|value| serde_json::from_str::<Value>(value).ok())
        .and_then(|value| value.as_object().cloned())
        .map(|map| {
            map.into_iter()
                .filter_map(|(key, value)| value.as_bool().map(|value| (key, value)))
                .collect()
        })
        .unwrap_or_default()
}

fn min_timestamp(left: Option<String>, right: Option<String>) -> Option<String> {
    match (left, right) {
        (Some(left), Some(right)) => Some(left.min(right)),
        (left, right) => left.or(right),
    }
}

fn max_timestamp(left: Option<String>, right: Option<String>) -> Option<String> {
    match (left, right) {
        (Some(left), Some(right)) => Some(left.max(right)),
        (left, right) => left.or(right),
    }
}

fn rounded(value: f64) -> u64 {
    value.max(0.0).round() as u64
}

fn overlap_seconds(
    start: NaiveDateTime,
    end: NaiveDateTime,
    lower: NaiveDateTime,
    upper: NaiveDateTime,
) -> f64 {
    let start = start.max(lower);
    let end = end.min(upper);
    ((end - start).num_milliseconds() as f64 / 1000.0).max(0.0)
}

fn project_parent(path: &str) -> Option<String> {
    let path = Path::new(path);
    path.parent()
        .and_then(|parent| parent.file_name())
        .and_then(|name| name.to_str())
        .map(ToOwned::to_owned)
}

fn split_tags(raw: Option<&str>) -> Vec<String> {
    raw.unwrap_or_default()
        .split(',')
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .map(ToOwned::to_owned)
        .collect()
}

fn source_kind(location: &str, tags: &[String]) -> String {
    let extension = Path::new(location)
        .extension()
        .and_then(|value| value.to_str())
        .unwrap_or_default()
        .to_ascii_lowercase();
    if ["png", "jpg", "jpeg", "gif", "webp", "heic", "avif"].contains(&extension.as_str()) {
        "image".to_owned()
    } else if tags
        .iter()
        .any(|tag| tag.eq_ignore_ascii_case("conversation"))
    {
        "conversation".to_owned()
    } else if ["md", "txt", "rtf"].contains(&extension.as_str())
        || tags.iter().any(|tag| tag.eq_ignore_ascii_case("note"))
    {
        "note".to_owned()
    } else {
        "file".to_owned()
    }
}

fn file_name(path: &str) -> String {
    Path::new(path)
        .file_name()
        .and_then(|name| name.to_str())
        .unwrap_or(path)
        .to_owned()
}

fn is_internal_artifact(path: &str) -> bool {
    [
        "/.git/",
        "/.build/",
        "/build/",
        "/target/",
        "/DerivedData/",
        "/node_modules/",
        "/__pycache__/",
        "/.venv/",
        "/dist/",
        ".app/Contents/",
    ]
    .iter()
    .any(|fragment| path.contains(fragment))
}

fn timeline_label(event_type: &str, app: Option<&str>, location: Option<&str>) -> String {
    match event_type {
        "app_activated" => app.unwrap_or("App opened").to_owned(),
        "command_start" => "Terminal task started".to_owned(),
        "command_end" => "Terminal task finished".to_owned(),
        "file_changed" => format!(
            "Changed {}",
            location.map(file_name).unwrap_or_else(|| "file".to_owned())
        ),
        "volume_mounted" => "Drive connected".to_owned(),
        "volume_unmounted" => "Drive disconnected".to_owned(),
        "system_sleep" => "Computer slept".to_owned(),
        "system_wake" => "Computer woke".to_owned(),
        "session_inactive" => "Session locked".to_owned(),
        "session_active" => "Session resumed".to_owned(),
        "screen_capture" => "Context captured".to_owned(),
        "collector_started" => "Tracking started".to_owned(),
        "inferred_activity" => "Earlier work evidence".to_owned(),
        "session_start" => "Work session started".to_owned(),
        "session_end" => "Work session ended".to_owned(),
        other => other.replace('_', " "),
    }
}

fn display_project(value: &str) -> String {
    Path::new(value)
        .file_name()
        .and_then(|name| name.to_str())
        .unwrap_or(value)
        .to_owned()
}

fn human_join(values: &[String]) -> String {
    match values {
        [] => String::new(),
        [one] => one.clone(),
        [left, right] => format!("{left} and {right}"),
        _ => format!(
            "{}, and {}",
            values[..values.len() - 1].join(", "),
            values.last().unwrap()
        ),
    }
}

fn duration(seconds: u64) -> String {
    let hours = seconds / 3600;
    let minutes = (seconds % 3600) / 60;
    if hours > 0 {
        format!("{hours}h {minutes:02}m")
    } else if minutes > 0 {
        format!("{minutes}m")
    } else {
        format!("{seconds}s")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn summary_keeps_unknown_time_distinct_from_engaged_time() {
        let directory = tempfile::TempDir::new().unwrap();
        let path = directory.path().join("catalog.sqlite");
        let connection = Connection::open(&path).unwrap();
        connection.execute_batch(
            "CREATE TABLE activity_events(\
                id INTEGER PRIMARY KEY,event_type TEXT,source TEXT,instance_id TEXT,occurred_at TEXT,\
                monotonic_seconds REAL,app TEXT,window_title TEXT,doc_path TEXT,project_path TEXT,\
                volume_path TEXT,idle_seconds REAL,inferred INTEGER DEFAULT 0,payload TEXT);\
             CREATE TABLE activity_heartbeats(source TEXT PRIMARY KEY,observed_at TEXT,status TEXT,permissions TEXT,details TEXT);\
             CREATE TABLE entries(id INTEGER PRIMARY KEY,file_path TEXT,summary TEXT,why TEXT,tags TEXT,saved_at TEXT,linked_to TEXT,origin TEXT);",
        ).unwrap();
        for seconds in [0, 5, 10, 70, 75] {
            connection.execute(
                "INSERT INTO activity_events(event_type,source,instance_id,occurred_at,monotonic_seconds,app,idle_seconds,payload) VALUES('snapshot','list-native','n',?1,?2,'Xcode',0,'{}')",
                params![format!("2026-08-10T09:{:02}:{:02}", seconds / 60, seconds % 60), seconds as f64],
            ).unwrap();
        }
        connection.execute(
            "INSERT INTO activity_heartbeats VALUES('list-native','2026-08-10T09:01:15','running','{\"accessibility\":true,\"input_monitoring\":true}','{\"privacy_mode\":\"balanced\"}')",
            [],
        ).unwrap();
        drop(connection);
        let summary = build_summary(
            &path,
            NaiveDate::from_ymd_opt(2026, 8, 10).unwrap(),
            NaiveDate::from_ymd_opt(2026, 8, 10)
                .unwrap()
                .and_hms_opt(9, 1, 15)
                .unwrap(),
        )
        .unwrap();
        assert_eq!(summary.receipt.observed_seconds, 15);
        assert_eq!(summary.receipt.engaged_seconds, 15);
        assert_eq!(summary.receipt.session_seconds, 75);
        assert_eq!(summary.receipt.unknown_seconds, 60);
        assert_eq!(summary.receipt.coverage_percent, 20.0);
        assert_eq!(summary.receipt.source_records_modified, 0);
        assert!(summary.narrative.contains("does not label that time idle"));
    }

    #[test]
    fn summary_keeps_parallel_machines_separate_and_unions_wall_clock_time() {
        let directory = tempfile::TempDir::new().unwrap();
        let path = directory.path().join("catalog.sqlite");
        let connection = Connection::open(&path).unwrap();
        connection.execute_batch(
            "CREATE TABLE activity_events(\
                id INTEGER PRIMARY KEY,event_type TEXT,source TEXT,instance_id TEXT,occurred_at TEXT,\
                monotonic_seconds REAL,app TEXT,window_title TEXT,doc_path TEXT,project_path TEXT,\
                volume_path TEXT,idle_seconds REAL,inferred INTEGER DEFAULT 0,payload TEXT,\
                machine_id TEXT,machine_name TEXT,platform TEXT);\
             CREATE TABLE activity_heartbeats(machine_id TEXT,source TEXT,observed_at TEXT,status TEXT,permissions TEXT,details TEXT,PRIMARY KEY(machine_id,source));\
             CREATE TABLE entries(id INTEGER PRIMARY KEY,file_path TEXT,summary TEXT,why TEXT,tags TEXT,saved_at TEXT,linked_to TEXT,origin TEXT);",
        ).unwrap();
        for (machine_id, machine_name, platform, source, app) in [
            ("mac-one", "Luke's Mac", "macos", "list-native", "Xcode"),
            ("win-one", "Windows 11", "windows", "list-windows", "PowerShell"),
        ] {
            for seconds in [0, 5, 10] {
                connection.execute(
                    "INSERT INTO activity_events(event_type,source,instance_id,occurred_at,monotonic_seconds,app,idle_seconds,payload,machine_id,machine_name,platform) VALUES('snapshot',?1,?1,?2,?3,?4,0,'{}',?5,?6,?7)",
                    params![source, format!("2026-08-10T12:00:{seconds:02}"), seconds as f64, app, machine_id, machine_name, platform],
                ).unwrap();
            }
            connection.execute(
                "INSERT INTO activity_heartbeats(machine_id,source,observed_at,status,permissions,details) VALUES(?1,?2,'2026-08-10T12:00:10','running','{}','{}')",
                params![machine_id, source],
            ).unwrap();
        }
        drop(connection);
        let summary = build_summary(
            &path,
            NaiveDate::from_ymd_opt(2026, 8, 10).unwrap(),
            NaiveDate::from_ymd_opt(2026, 8, 10).unwrap().and_hms_opt(12, 0, 10).unwrap(),
        ).unwrap();
        assert_eq!(summary.receipt.observed_seconds, 10);
        assert_eq!(summary.receipt.engaged_seconds, 10);
        assert_eq!(summary.machines.len(), 2);
        assert!(summary.machines.iter().all(|machine| machine.engaged_seconds == 10));
        assert_eq!(summary.apps.len(), 2);
    }
}
