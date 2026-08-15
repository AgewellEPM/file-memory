use base64::Engine;
use tauri::Manager;
use tauri_plugin_shell::ShellExt;

fn resolve_reveal_target(path: &str) -> Result<std::path::PathBuf, String> {
    let requested = std::path::PathBuf::from(path);
    if !requested.is_absolute() {
        return Err("LIST can reveal only absolute indexed locations".to_owned());
    }
    requested
        .canonicalize()
        .map_err(|_| "The indexed location is no longer available".to_owned())
}

#[tauri::command]
async fn reveal_location(path: String) -> Result<(), String> {
    if !std::path::Path::new(&path).is_absolute() {
        return Err("LIST can reveal only absolute indexed locations".to_owned());
    }
    let authorization = reqwest::Client::new()
        .post("http://127.0.0.1:47321/v1/files/preview")
        .json(&serde_json::json!({"location": &path}))
        .timeout(std::time::Duration::from_secs(3))
        .send()
        .await
        .map_err(|error| format!("LIST Core could not authorize this location: {error}"))?;
    if !authorization.status().is_success() {
        return Err(
            "LIST Core denied this location because it is not in the authorized index".to_owned(),
        );
    }
    let target = resolve_reveal_target(&path)?;
    #[cfg(target_os = "macos")]
    let mut command = {
        let mut command = std::process::Command::new("/usr/bin/open");
        if target.is_file() {
            command.arg("-R");
        }
        command.arg(&target);
        command
    };
    #[cfg(target_os = "windows")]
    let mut command = {
        let mut command = std::process::Command::new("explorer.exe");
        if target.is_file() {
            command.arg(format!("/select,{}", target.display()));
        } else {
            command.arg(&target);
        }
        command
    };
    #[cfg(target_os = "linux")]
    let mut command = {
        let mut command = std::process::Command::new("xdg-open");
        command.arg(if target.is_dir() {
            target.as_path()
        } else {
            target.parent().unwrap_or(target.as_path())
        });
        command
    };
    command
        .spawn()
        .map(|_| ())
        .map_err(|error| format!("Could not reveal the indexed location: {error}"))
}

#[tauri::command]
async fn load_indexed_image(path: String) -> Result<String, String> {
    if !std::path::Path::new(&path).is_absolute() {
        return Err("LIST can load only absolute indexed locations".to_owned());
    }
    let authorization = reqwest::Client::new()
        .post("http://127.0.0.1:47321/v1/files/preview")
        .json(&serde_json::json!({"location": &path}))
        .timeout(std::time::Duration::from_secs(3))
        .send()
        .await
        .map_err(|error| format!("LIST Core could not authorize this image: {error}"))?;
    if !authorization.status().is_success() {
        return Err(
            "LIST Core denied this image because it is not in the authorized index".to_owned(),
        );
    }
    tauri::async_runtime::spawn_blocking(move || {
        let target = resolve_reveal_target(&path)?;
        let extension = target
            .extension()
            .and_then(|value| value.to_str())
            .unwrap_or_default()
            .to_ascii_lowercase();
        let mime = match extension.as_str() {
            "png" => "image/png",
            "jpg" | "jpeg" => "image/jpeg",
            "gif" => "image/gif",
            "webp" => "image/webp",
            "avif" => "image/avif",
            _ => return Err("This indexed file is not a webview-safe image".to_owned()),
        };
        let metadata = std::fs::metadata(&target)
            .map_err(|error| format!("Could not inspect the indexed image: {error}"))?;
        if !metadata.is_file() || metadata.len() > 24 * 1024 * 1024 {
            return Err(
                "The indexed image is unavailable or exceeds the 24 MB preview bound".to_owned(),
            );
        }
        let bytes = std::fs::read(&target)
            .map_err(|error| format!("Could not read the indexed image: {error}"))?;
        Ok(format!(
            "data:{mime};base64,{}",
            base64::engine::general_purpose::STANDARD.encode(bytes)
        ))
    })
    .await
    .map_err(|error| format!("Image preview worker failed: {error}"))?
}

#[tauri::command]
fn core_url() -> &'static str {
    "http://127.0.0.1:47321/v1"
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let builder = tauri::Builder::default()
        .plugin(tauri_plugin_process::init())
        .plugin(tauri_plugin_shell::init());
    #[cfg(feature = "production-updater")]
    let builder = builder.plugin(tauri_plugin_updater::Builder::new().build());
    builder
        .setup(|app| {
            // Personal installs use the bundled sidecar. Managed installs may
            // already have list-core running as an OS service; in that
            // case this second process exits harmlessly when the port is busy.
            match app.shell().sidecar("list-core") {
                Ok(command) => {
                    if let Err(error) = command.spawn() {
                        eprintln!("could not start bundled list-core: {error}");
                    }
                }
                Err(error) => eprintln!("list-core sidecar unavailable: {error}"),
            }
            if let Some(window) = app.get_webview_window("main") {
                window.show()?;
                window.set_focus()?;
            }
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            core_url,
            reveal_location,
            load_indexed_image
        ])
        .build(tauri::generate_context!())
        .expect("error while building LIST")
        .run(|app, event| {
            #[cfg(target_os = "macos")]
            if matches!(event, tauri::RunEvent::Reopen { .. }) {
                if let Some(window) = app.get_webview_window("main") {
                    let _ = window.show();
                    let _ = window.unminimize();
                    let _ = window.set_focus();
                }
            }
        });
}

#[cfg(test)]
mod tests {
    use super::resolve_reveal_target;

    #[test]
    fn reveal_target_requires_an_existing_absolute_path() {
        assert!(resolve_reveal_target("relative/file.md").is_err());
        assert!(resolve_reveal_target("/definitely/not/a/list/path").is_err());
        assert!(resolve_reveal_target(env!("CARGO_MANIFEST_DIR")).is_ok());
    }
}
