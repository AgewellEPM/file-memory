//! Structural pin for the list-core module split.
//!
//! The owner's rule is one responsibility per file with a 1,000-line ceiling.
//! These assertions name every source file individually so a regression tells
//! you *which* module grew back into a monolith without re-reading the diff.

use std::path::Path;

/// Every source file in the crate that the split is responsible for, paired
/// with the label used in the failure message.
const SOURCES: &[(&str, &str)] = &[
    (
        "worker/mod.rs",
        concat!(env!("CARGO_MANIFEST_DIR"), "/src/worker/mod.rs"),
    ),
    (
        "worker/search.rs",
        concat!(env!("CARGO_MANIFEST_DIR"), "/src/worker/search.rs"),
    ),
    (
        "worker/projects.rs",
        concat!(env!("CARGO_MANIFEST_DIR"), "/src/worker/projects.rs"),
    ),
    (
        "day/mod.rs",
        concat!(env!("CARGO_MANIFEST_DIR"), "/src/day/mod.rs"),
    ),
    (
        "day/rollup.rs",
        concat!(env!("CARGO_MANIFEST_DIR"), "/src/day/rollup.rs"),
    ),
    ("api.rs", concat!(env!("CARGO_MANIFEST_DIR"), "/src/api.rs")),
    (
        "database.rs",
        concat!(env!("CARGO_MANIFEST_DIR"), "/src/database.rs"),
    ),
    ("lib.rs", concat!(env!("CARGO_MANIFEST_DIR"), "/src/lib.rs")),
];

/// Files the split removed. They must not come back: a re-created `worker.rs`
/// next to `worker/mod.rs` would silently shadow nothing and confuse readers.
const REMOVED: &[(&str, &str)] = &[
    (
        "src/worker.rs",
        concat!(env!("CARGO_MANIFEST_DIR"), "/src/worker.rs"),
    ),
    (
        "src/day.rs",
        concat!(env!("CARGO_MANIFEST_DIR"), "/src/day.rs"),
    ),
];

const MAX_LINES: usize = 1_000;

#[test]
fn every_module_stays_under_the_line_ceiling() {
    for (label, path) in SOURCES {
        let source = std::fs::read_to_string(path)
            .unwrap_or_else(|error| panic!("read {label} at {path}: {error}"));
        let lines = source.lines().count();
        assert!(
            lines <= MAX_LINES,
            "{label} is {lines} lines, over the {MAX_LINES}-line ceiling"
        );
    }
}

#[test]
fn split_monoliths_are_not_recreated() {
    for (label, path) in REMOVED {
        assert!(
            !Path::new(path).exists(),
            "{label} exists again; it was split into a module directory"
        );
    }
}
