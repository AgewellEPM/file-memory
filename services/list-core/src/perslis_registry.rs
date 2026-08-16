use anyhow::{Context, Result};
use chrono::{DateTime, Utc};
use list_contracts::{BRIDGE_SYSTEM_SCHEMA_V1, BridgeSystemState, BridgeSystemV1, ReadOnlyStatus};
use serde::Deserialize;
use std::{collections::BTreeMap, fs, path::Path};

#[derive(Deserialize)]
struct Registry {
    #[serde(default)]
    systems: BTreeMap<String, RegisteredSystem>,
}

#[derive(Deserialize)]
struct RegisteredSystem {
    kind: Option<String>,
    backend: Option<String>,
    name: Option<String>,
    ready_hint: Option<String>,
}

pub(crate) fn load(path: &Path) -> Result<Vec<BridgeSystemV1>> {
    if !path.is_file() {
        return Ok(Vec::new());
    }
    let bytes = fs::read(path).with_context(|| format!("read {}", path.display()))?;
    let registry: Registry =
        serde_json::from_slice(&bytes).with_context(|| format!("parse {}", path.display()))?;
    let observed_at = fs::metadata(path)
        .and_then(|metadata| metadata.modified())
        .map(DateTime::<Utc>::from)
        .unwrap_or_else(|_| Utc::now());

    registry
        .systems
        .into_iter()
        .map(|(id, source)| {
            let operating_system = operating_system_label(&id);
            let display_name = source
                .name
                .filter(|name| !name.trim().is_empty())
                .unwrap_or_else(|| operating_system.clone());
            let mut applications = Vec::new();
            if let Some(kind) = source.kind.filter(|value| !value.trim().is_empty()) {
                applications.push(kind);
            }
            if let Some(backend) = source.backend.filter(|value| !value.trim().is_empty()) {
                applications.push(backend);
            }
            let mut blockers = vec!["authorization-required".to_owned()];
            if let Some(hint) = source.ready_hint.filter(|value| !value.trim().is_empty()) {
                blockers.push(hint);
            }
            let system = BridgeSystemV1 {
                schema_version: BRIDGE_SYSTEM_SCHEMA_V1.to_owned(),
                id: format!("system-perslis-{id}"),
                organization_id: "org-local".to_owned(),
                network_id: "network-perslis-local".to_owned(),
                machine_id: id,
                display_name,
                operating_system: Some(operating_system),
                applications,
                state: BridgeSystemState::Identified,
                read_only_status: ReadOnlyStatus::Unverified,
                capabilities: Vec::new(),
                last_observed_at: observed_at,
                blockers,
                contract_versions: vec![BRIDGE_SYSTEM_SCHEMA_V1.to_owned()],
                bridge_id: Some("bridge-perslis-local-registry".to_owned()),
            };
            system.validate()?;
            Ok(system)
        })
        .collect()
}

fn operating_system_label(id: &str) -> String {
    match id {
        "win31" => "Windows 3.1",
        "win95" => "Windows 95",
        "win98" => "Windows 98 SE",
        "winnt4" => "Windows NT 4",
        "win2000" => "Windows 2000",
        "winxp" => "Windows XP",
        "win7" => "Windows 7",
        "win8" => "Windows 8",
        "win10" => "Windows 10",
        "win11" => "Windows 11",
        "dos" => "FreeDOS",
        "cobol" => "COBOL / Win95",
        "ps1" => "PlayStation 1",
        other => other,
    }
    .to_owned()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn registry_targets_are_identified_but_never_implicitly_authorized() {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("legacy-registry.json");
        fs::write(
            &path,
            r#"{"systems":{"win98":{"kind":"vm","backend":"qemu","name":"legacy-win98","ready_hint":"Private guest controls are ready."}}}"#,
        )
        .unwrap();
        let systems = load(&path).unwrap();
        assert_eq!(systems.len(), 1);
        assert_eq!(systems[0].state, BridgeSystemState::Identified);
        assert_eq!(systems[0].read_only_status, ReadOnlyStatus::Unverified);
        assert!(systems[0].capabilities.is_empty());
        assert!(
            systems[0]
                .blockers
                .contains(&"authorization-required".to_owned())
        );
    }
}
