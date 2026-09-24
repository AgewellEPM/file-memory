//! Secret storage for the access code and the Perslis session token.
//!
//! On macOS these live in the user's Keychain under the app's own service
//! name; nothing secret is written to the catalog database. Tests and
//! non-macOS builds use an in-memory store with the same contract.

use std::collections::HashMap;
use std::sync::Mutex;

pub const SERVICE: &str = "com.list.memory.store";
pub const KEY_ACCESS_CODE: &str = "access-code";
pub const KEY_SESSION: &str = "perslis-session";
/// Long-lived refresh token from a Google sign-in; renews sessions silently.
pub const KEY_REFRESH: &str = "perslis-refresh";

pub trait SecretStore: Send + Sync {
    fn get(&self, key: &str) -> Result<Option<String>, String>;
    fn set(&self, key: &str, value: &str) -> Result<(), String>;
    fn delete(&self, key: &str) -> Result<(), String>;
}

/// In-memory store for tests and platforms without a keychain.
#[derive(Default)]
#[cfg_attr(target_os = "macos", allow(dead_code))]
pub struct MemoryStore {
    values: Mutex<HashMap<String, String>>,
}

impl SecretStore for MemoryStore {
    fn get(&self, key: &str) -> Result<Option<String>, String> {
        Ok(self.values.lock().map_err(|_| "secret store poisoned")?.get(key).cloned())
    }

    fn set(&self, key: &str, value: &str) -> Result<(), String> {
        self.values
            .lock()
            .map_err(|_| "secret store poisoned")?
            .insert(key.to_owned(), value.to_owned());
        Ok(())
    }

    fn delete(&self, key: &str) -> Result<(), String> {
        self.values.lock().map_err(|_| "secret store poisoned")?.remove(key);
        Ok(())
    }
}

#[cfg(target_os = "macos")]
pub struct KeychainStore {
    service: String,
}

#[cfg(target_os = "macos")]
impl KeychainStore {
    pub fn new(service: &str) -> Self {
        Self {
            service: service.to_owned(),
        }
    }
}

#[cfg(target_os = "macos")]
const ERR_SEC_ITEM_NOT_FOUND: i32 = -25300;

#[cfg(target_os = "macos")]
impl SecretStore for KeychainStore {
    fn get(&self, key: &str) -> Result<Option<String>, String> {
        match security_framework::passwords::get_generic_password(&self.service, key) {
            Ok(bytes) => String::from_utf8(bytes)
                .map(Some)
                .map_err(|_| "keychain item is not valid UTF-8".to_owned()),
            Err(error) if error.code() == ERR_SEC_ITEM_NOT_FOUND => Ok(None),
            Err(error) => Err(format!("keychain read failed: {error}")),
        }
    }

    fn set(&self, key: &str, value: &str) -> Result<(), String> {
        security_framework::passwords::set_generic_password(&self.service, key, value.as_bytes())
            .map_err(|error| format!("keychain write failed: {error}"))
    }

    fn delete(&self, key: &str) -> Result<(), String> {
        match security_framework::passwords::delete_generic_password(&self.service, key) {
            Ok(()) => Ok(()),
            Err(error) if error.code() == ERR_SEC_ITEM_NOT_FOUND => Ok(()),
            Err(error) => Err(format!("keychain delete failed: {error}")),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn memory_store_round_trips_and_deletes() {
        let store = MemoryStore::default();
        assert_eq!(store.get(KEY_ACCESS_CODE).unwrap(), None);
        store.set(KEY_ACCESS_CODE, "beta-code-1234").unwrap();
        assert_eq!(store.get(KEY_ACCESS_CODE).unwrap().as_deref(), Some("beta-code-1234"));
        store.delete(KEY_ACCESS_CODE).unwrap();
        store.delete(KEY_ACCESS_CODE).unwrap();
        assert_eq!(store.get(KEY_ACCESS_CODE).unwrap(), None);
    }

    /// Touches the real login keychain under a throwaway service name and
    /// cleans up after itself. Ignored by default; run with
    /// `cargo test -p list-store -- --ignored keychain` on a Mac.
    #[cfg(target_os = "macos")]
    #[test]
    #[ignore]
    fn keychain_store_round_trips_and_deletes() {
        let service = format!("com.list.memory.store.test-{}", uuid::Uuid::new_v4());
        let store = KeychainStore::new(&service);
        assert_eq!(store.get(KEY_SESSION).unwrap(), None);
        store.set(KEY_SESSION, "v1.token.sig").unwrap();
        assert_eq!(store.get(KEY_SESSION).unwrap().as_deref(), Some("v1.token.sig"));
        store.set(KEY_SESSION, "v1.token.sig2").unwrap();
        assert_eq!(store.get(KEY_SESSION).unwrap().as_deref(), Some("v1.token.sig2"));
        store.delete(KEY_SESSION).unwrap();
        assert_eq!(store.get(KEY_SESSION).unwrap(), None);
    }
}
