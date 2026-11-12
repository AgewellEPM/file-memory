//! Security-scoped bookmarks: the only way a sandboxed app keeps access to a
//! folder the user picked once the process that showed the open panel exits.
//!
//! Creation is fail-soft — a folder still works for the current launch if a
//! bookmark cannot be made — and resolution returns a guard that ends the
//! scoped access when dropped, so access never outlives the scan that needed
//! it. Everything Objective-C stays inside the blocking thread that uses it.

use std::path::{Path, PathBuf};

/// Live access to a bookmarked folder. Dropping it stops the scoped access.
pub struct FolderAccess {
    #[cfg(target_os = "macos")]
    url: Option<objc2::rc::Retained<objc2_foundation::NSURL>>,
    /// The folder the bookmark resolved to (it may have moved since it was picked).
    pub path: PathBuf,
    /// macOS asked for the bookmark to be re-created (the folder moved or the
    /// bookmark data is old). Callers should store the refreshed bytes.
    pub stale: bool,
}

impl Drop for FolderAccess {
    fn drop(&mut self) {
        #[cfg(target_os = "macos")]
        if let Some(url) = self.url.take() {
            // SAFETY: balanced with the startAccessingSecurityScopedResource call in `resolve`.
            unsafe { url.stopAccessingSecurityScopedResource() };
        }
    }
}

#[cfg(target_os = "macos")]
pub fn create(path: &Path) -> Result<Vec<u8>, String> {
    use objc2_foundation::{NSString, NSURL, NSURLBookmarkCreationOptions};
    let text = path
        .to_str()
        .ok_or_else(|| "folder path is not valid UTF-8".to_owned())?;
    let url = NSURL::fileURLWithPath(&NSString::from_str(text));
    let data = url
        .bookmarkDataWithOptions_includingResourceValuesForKeys_relativeToURL_error(
            NSURLBookmarkCreationOptions::WithSecurityScope
                | NSURLBookmarkCreationOptions::SecurityScopeAllowOnlyReadAccess,
            None,
            None,
        )
        .map_err(|error| error.localizedDescription().to_string())?;
    Ok(data.to_vec())
}

#[cfg(target_os = "macos")]
pub fn resolve(bookmark: &[u8]) -> Result<FolderAccess, String> {
    use objc2::runtime::Bool;
    use objc2_foundation::{NSData, NSURL, NSURLBookmarkResolutionOptions};
    let data = NSData::with_bytes(bookmark);
    let mut stale = Bool::NO;
    let url = unsafe {
        NSURL::URLByResolvingBookmarkData_options_relativeToURL_bookmarkDataIsStale_error(
            &data,
            NSURLBookmarkResolutionOptions::WithSecurityScope,
            None,
            &mut stale,
        )
    }
    .map_err(|error| error.localizedDescription().to_string())?;
    let path = url
        .path()
        .map(|text| PathBuf::from(text.to_string()))
        .ok_or_else(|| "bookmark did not resolve to a folder path".to_owned())?;
    // SAFETY: the matching stop call happens in `FolderAccess::drop`.
    let started = unsafe { url.startAccessingSecurityScopedResource() };
    Ok(FolderAccess {
        url: if started { Some(url) } else { None },
        path,
        stale: stale.as_bool(),
    })
}

#[cfg(not(target_os = "macos"))]
pub fn create(_path: &Path) -> Result<Vec<u8>, String> {
    Err("security-scoped bookmarks exist only on macOS".to_owned())
}

#[cfg(not(target_os = "macos"))]
pub fn resolve(_bookmark: &[u8]) -> Result<FolderAccess, String> {
    Err("security-scoped bookmarks exist only on macOS".to_owned())
}

#[cfg(all(test, target_os = "macos"))]
mod tests {
    use super::*;

    #[test]
    fn bookmark_round_trip_resolves_to_the_same_folder() {
        let dir = std::env::temp_dir().join(format!("list-store-bookmark-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&dir).unwrap();
        let canonical = dir.canonicalize().unwrap();
        match create(&canonical) {
            Ok(bookmark) => {
                assert!(!bookmark.is_empty());
                let access = resolve(&bookmark).expect("bookmark resolves");
                assert_eq!(access.path.canonicalize().unwrap(), canonical);
                assert!(!access.stale, "a freshly created bookmark is not stale");
                drop(access);
                assert!(resolve(b"not a bookmark").is_err());
            }
            Err(error) => {
                // Outside an App Sandbox some macOS versions refuse to mint a
                // security-scoped bookmark; the app degrades to per-launch access.
                eprintln!("bookmark creation unavailable in this test process: {error}");
            }
        }
        std::fs::remove_dir_all(&dir).ok();
    }
}
