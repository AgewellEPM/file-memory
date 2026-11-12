use anyhow::{Context, Result};
use list_core::CoreConfig;

#[cfg(windows)]
mod windows_service;

fn main() -> Result<()> {
    let arguments = std::env::args().collect::<Vec<_>>();
    if arguments
        .get(1)
        .is_some_and(|argument| argument == "--preview-helper")
    {
        let location = arguments
            .get(2)
            .context("preview helper requires a location")?;
        println!(
            "{}",
            serde_json::to_string(&list_core::preview_file_helper(location))?
        );
        return Ok(());
    }

    #[cfg(windows)]
    if arguments
        .iter()
        .any(|argument| argument == "--windows-service")
    {
        return windows_service::run().context("run LIST Core Windows service");
    }

    let config = CoreConfig::from_env()?;
    tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()
        .context("build LIST Core runtime")?
        .block_on(list_core::serve(config))
}
