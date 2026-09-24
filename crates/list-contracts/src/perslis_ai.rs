//! Versioned types for the Perslis-hosted AI lane used by the sandboxed LIST
//! store client.
//!
//! The store client ships zero local models: every question is answered by
//! Perslis over HTTPS. This boundary is therefore deliberately narrow. A
//! bounded, relative-path-only projection of the user's catalog travels with
//! each question (never file contents), the session states exactly what the
//! server keeps, and every payload carries its schema version. Deserializing a
//! payload is not permission to send it — `validate` enforces the same bounds
//! the JSON Schemas in `contracts/perslis-ai/v1` declare.

use crate::ContractError;
use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use std::collections::BTreeSet;

pub const PERSLIS_AI_SESSION_REQUEST_SCHEMA_V1: &str = "list.perslis-ai-session-request.v1";
pub const PERSLIS_AI_SESSION_SCHEMA_V1: &str = "list.perslis-ai-session.v1";
pub const PERSLIS_AI_ASK_REQUEST_SCHEMA_V1: &str = "list.perslis-ai-ask-request.v1";
pub const PERSLIS_AI_ANSWER_SCHEMA_V1: &str = "list.perslis-ai-answer.v1";
pub const PERSLIS_AI_ERROR_SCHEMA_V1: &str = "list.perslis-ai-error.v1";

/// The only client identity this lane serves today.
pub const PERSLIS_AI_STORE_CLIENT_APP: &str = "list-store";
pub const PERSLIS_AI_MAX_QUESTION_CHARACTERS: usize = 2000;
pub const PERSLIS_AI_MAX_CATALOG_FOLDERS: usize = 32;
pub const PERSLIS_AI_MAX_CATALOG_ITEMS: usize = 400;
pub const PERSLIS_AI_MAX_PATH_CHARACTERS: usize = 1024;
pub const PERSLIS_AI_MAX_CONVERSATION_TURNS: usize = 12;
pub const PERSLIS_AI_MAX_TURN_CHARACTERS: usize = 4000;
pub const PERSLIS_AI_MAX_ANSWER_CHARACTERS: usize = 20_000;
pub const PERSLIS_AI_MIN_ANSWER_TOKENS: u32 = 256;
pub const PERSLIS_AI_MAX_ANSWER_TOKENS: u32 = 8192;
pub const PERSLIS_AI_MIN_ACCESS_CODE_CHARACTERS: usize = 8;
pub const PERSLIS_AI_MAX_ACCESS_CODE_CHARACTERS: usize = 128;
/// Sign-in grants and refresh tokens are opaque signed tokens minted by Perslis.
pub const PERSLIS_AI_MIN_TOKEN_CHARACTERS: usize = 16;
pub const PERSLIS_AI_MAX_TOKEN_CHARACTERS: usize = 4096;
pub const PERSLIS_AI_MAX_ERROR_MESSAGE_CHARACTERS: usize = 1000;
pub const PERSLIS_AI_MAX_RETRY_AFTER_SECONDS: u32 = 86_400;
/// Transport ceiling for one serialized ask request. Larger than the sum of
/// every per-field bound so a contract-valid request can never be refused at
/// the wire; the server enforces the same number before parsing.
pub const PERSLIS_AI_MAX_REQUEST_BYTES: usize = 1_048_576;

fn require_schema(actual: &str, expected: &str) -> Result<(), ContractError> {
    if actual == expected {
        Ok(())
    } else {
        Err(ContractError::UnsupportedSchema(actual.to_owned()))
    }
}

fn require_text(value: &str, field: &'static str) -> Result<(), ContractError> {
    if value.trim().is_empty() {
        Err(ContractError::EmptyField(field))
    } else {
        Ok(())
    }
}

fn require_at_most_chars(value: &str, bound: usize, field: &'static str) -> Result<(), ContractError> {
    if value.chars().count() > bound {
        Err(ContractError::PerslisAiBound(field))
    } else {
        Ok(())
    }
}

/// Catalog paths are relative to the folder the user granted. Absolute paths,
/// Windows drive letters, and parent traversal must never leave the client.
pub fn catalog_path_is_relative(path: &str) -> bool {
    if path.is_empty() || path.contains('\0') {
        return false;
    }
    if path.starts_with('/') || path.starts_with('\\') {
        return false;
    }
    let bytes = path.as_bytes();
    if bytes.len() >= 2 && bytes[0].is_ascii_alphabetic() && bytes[1] == b':' {
        return false;
    }
    !path.split(['/', '\\']).any(|segment| segment == "..")
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum PerslisAiClientPlatform {
    Macos,
    Windows,
    Linux,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct PerslisAiClientV1 {
    pub app: String,
    pub version: String,
    pub platform: PerslisAiClientPlatform,
}

/// Exactly one of `access_code`, `grant`, or `refresh_token` opens a session:
/// a beta access code, the short-lived grant the perslis.com Google sign-in
/// hands back through the app's URL scheme, or the refresh token of an
/// earlier sign-in session (so signing in happens once).
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct PerslisAiSessionRequestV1 {
    pub schema_version: String,
    pub installation_id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub access_code: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub grant: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub refresh_token: Option<String>,
    pub client: PerslisAiClientV1,
}

fn require_token_shape(value: &str, field: &'static str) -> Result<(), ContractError> {
    require_text(value, field)?;
    let length = value.chars().count();
    if !(PERSLIS_AI_MIN_TOKEN_CHARACTERS..=PERSLIS_AI_MAX_TOKEN_CHARACTERS).contains(&length) {
        return Err(ContractError::PerslisAiBound(field));
    }
    Ok(())
}

impl PerslisAiSessionRequestV1 {
    pub fn validate(&self) -> Result<(), ContractError> {
        require_schema(&self.schema_version, PERSLIS_AI_SESSION_REQUEST_SCHEMA_V1)?;
        require_text(&self.installation_id, "installationId")?;
        let credentials = [
            self.access_code.is_some(),
            self.grant.is_some(),
            self.refresh_token.is_some(),
        ]
        .iter()
        .filter(|present| **present)
        .count();
        if credentials != 1 {
            return Err(ContractError::PerslisAiInvalid(
                "exactly one of accessCode, grant, or refreshToken must be present",
            ));
        }
        if let Some(access_code) = &self.access_code {
            require_text(access_code, "accessCode")?;
            let code_length = access_code.chars().count();
            if !(PERSLIS_AI_MIN_ACCESS_CODE_CHARACTERS..=PERSLIS_AI_MAX_ACCESS_CODE_CHARACTERS)
                .contains(&code_length)
            {
                return Err(ContractError::PerslisAiBound("accessCode"));
            }
        }
        if let Some(grant) = &self.grant {
            require_token_shape(grant, "grant")?;
        }
        if let Some(refresh_token) = &self.refresh_token {
            require_token_shape(refresh_token, "refreshToken")?;
        }
        if self.client.app != PERSLIS_AI_STORE_CLIENT_APP {
            return Err(ContractError::PerslisAiInvalid(
                "only the list-store client may open a Perslis AI session",
            ));
        }
        require_text(&self.client.version, "client.version")
    }
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct PerslisAiLimitsV1 {
    pub max_question_characters: u32,
    pub max_catalog_items: u32,
    pub max_conversation_turns: u32,
    pub max_answer_tokens: u32,
}

impl PerslisAiLimitsV1 {
    pub fn validate(&self) -> Result<(), ContractError> {
        if self.max_question_characters as usize != PERSLIS_AI_MAX_QUESTION_CHARACTERS {
            return Err(ContractError::PerslisAiInvalid("limits.maxQuestionCharacters"));
        }
        if self.max_catalog_items as usize != PERSLIS_AI_MAX_CATALOG_ITEMS {
            return Err(ContractError::PerslisAiInvalid("limits.maxCatalogItems"));
        }
        if self.max_conversation_turns as usize != PERSLIS_AI_MAX_CONVERSATION_TURNS {
            return Err(ContractError::PerslisAiInvalid("limits.maxConversationTurns"));
        }
        if !(PERSLIS_AI_MIN_ANSWER_TOKENS..=PERSLIS_AI_MAX_ANSWER_TOKENS)
            .contains(&self.max_answer_tokens)
        {
            return Err(ContractError::PerslisAiBound("limits.maxAnswerTokens"));
        }
        Ok(())
    }
}

/// What Perslis and its provider keep. The client shows this before the first
/// question leaves the machine, so an unsafe policy fails validation instead
/// of being rendered.
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct PerslisAiDataPolicyV1 {
    pub provider: String,
    pub stored_by_perslis: bool,
    pub used_for_training: bool,
    pub provider_retention_days: u32,
}

impl PerslisAiDataPolicyV1 {
    pub fn validate(&self) -> Result<(), ContractError> {
        require_text(&self.provider, "dataPolicy.provider")?;
        if self.stored_by_perslis || self.used_for_training {
            return Err(ContractError::PerslisAiUnsafeDataPolicy);
        }
        Ok(())
    }
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "kebab-case")]
pub enum PerslisAiAccountProvider {
    Google,
    AccessCode,
}

/// Who a session belongs to, for display only ("Signed in as …").
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct PerslisAiAccountV1 {
    pub provider: PerslisAiAccountProvider,
    pub email: Option<String>,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct PerslisAiSessionV1 {
    pub schema_version: String,
    pub token: String,
    pub issued_at: DateTime<Utc>,
    pub expires_at: DateTime<Utc>,
    /// Present for sign-in sessions; renews the session without another sign-in.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub refresh_token: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub account: Option<PerslisAiAccountV1>,
    pub limits: PerslisAiLimitsV1,
    pub model: String,
    pub data_policy: PerslisAiDataPolicyV1,
}

impl PerslisAiSessionV1 {
    pub fn validate(&self) -> Result<(), ContractError> {
        require_schema(&self.schema_version, PERSLIS_AI_SESSION_SCHEMA_V1)?;
        require_text(&self.token, "token")?;
        require_text(&self.model, "model")?;
        if let Some(refresh_token) = &self.refresh_token {
            require_token_shape(refresh_token, "refreshToken")?;
        }
        if let Some(account) = &self.account {
            if let Some(email) = &account.email {
                require_at_most_chars(email, 320, "account.email")?;
            }
        }
        if self.expires_at <= self.issued_at {
            return Err(ContractError::PerslisAiInvalid(
                "session must expire after it is issued",
            ));
        }
        self.limits.validate()?;
        self.data_policy.validate()
    }

    /// True when the session can still authorize a question at `now`.
    pub fn is_live_at(&self, now: DateTime<Utc>) -> bool {
        now < self.expires_at
    }
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "kebab-case")]
pub enum PerslisAiCatalogKind {
    Document,
    Image,
    Video,
    Audio,
    Archive,
    Code,
    Data,
    Spreadsheet,
    Presentation,
    Folder,
    Other,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct PerslisAiFolderV1 {
    pub id: String,
    pub name: String,
    pub item_count: u64,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct PerslisAiCatalogItemV1 {
    pub folder: String,
    pub path: String,
    pub kind: PerslisAiCatalogKind,
    pub size_bytes: u64,
    pub modified_at: DateTime<Utc>,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct PerslisAiCatalogV1 {
    pub folders: Vec<PerslisAiFolderV1>,
    pub items: Vec<PerslisAiCatalogItemV1>,
    pub total_items: u64,
    pub truncated: bool,
}

impl PerslisAiCatalogV1 {
    pub fn validate(&self) -> Result<(), ContractError> {
        if self.folders.len() > PERSLIS_AI_MAX_CATALOG_FOLDERS {
            return Err(ContractError::PerslisAiBound("catalog.folders"));
        }
        if self.items.len() > PERSLIS_AI_MAX_CATALOG_ITEMS {
            return Err(ContractError::PerslisAiBound("catalog.items"));
        }
        let mut folder_ids = BTreeSet::new();
        for folder in &self.folders {
            require_text(&folder.id, "catalog.folders[].id")?;
            require_text(&folder.name, "catalog.folders[].name")?;
            if !folder_ids.insert(folder.id.as_str()) {
                return Err(ContractError::PerslisAiInvalid("duplicate catalog folder id"));
            }
        }
        for item in &self.items {
            if !folder_ids.contains(item.folder.as_str()) {
                return Err(ContractError::PerslisAiInvalid(
                    "catalog item references an unknown folder",
                ));
            }
            require_at_most_chars(&item.path, PERSLIS_AI_MAX_PATH_CHARACTERS, "catalog.items[].path")?;
            if !catalog_path_is_relative(&item.path) {
                return Err(ContractError::PerslisAiInvalid(
                    "catalog item path must be relative to the granted folder",
                ));
            }
        }
        if !self.truncated && self.total_items != self.items.len() as u64 {
            return Err(ContractError::PerslisAiInvalid(
                "an untruncated catalog must report exactly the items it carries",
            ));
        }
        if self.truncated && self.total_items < self.items.len() as u64 {
            return Err(ContractError::PerslisAiInvalid(
                "a truncated catalog cannot report fewer items than it carries",
            ));
        }
        Ok(())
    }
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum PerslisAiRole {
    User,
    Assistant,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct PerslisAiTurnV1 {
    pub role: PerslisAiRole,
    pub text: String,
}

/// The replayable window of a conversation: the last
/// `PERSLIS_AI_MAX_CONVERSATION_TURNS` turns, each cut to
/// `PERSLIS_AI_MAX_TURN_CHARACTERS`, blank turns dropped. A long answer that
/// was valid to *receive* must never make the next question invalid to *send*.
pub fn conversation_window(turns: Vec<PerslisAiTurnV1>) -> Vec<PerslisAiTurnV1> {
    let kept: Vec<PerslisAiTurnV1> = turns
        .into_iter()
        .filter(|turn| !turn.text.trim().is_empty())
        .map(|turn| PerslisAiTurnV1 {
            role: turn.role,
            text: turn.text.chars().take(PERSLIS_AI_MAX_TURN_CHARACTERS).collect(),
        })
        .collect();
    let skip = kept.len().saturating_sub(PERSLIS_AI_MAX_CONVERSATION_TURNS);
    kept.into_iter().skip(skip).collect()
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct PerslisAiAskRequestV1 {
    pub schema_version: String,
    pub request_id: String,
    pub question: String,
    pub catalog: PerslisAiCatalogV1,
    pub conversation: Vec<PerslisAiTurnV1>,
}

impl PerslisAiAskRequestV1 {
    pub fn validate(&self) -> Result<(), ContractError> {
        require_schema(&self.schema_version, PERSLIS_AI_ASK_REQUEST_SCHEMA_V1)?;
        require_text(&self.request_id, "requestId")?;
        require_text(&self.question, "question")?;
        require_at_most_chars(&self.question, PERSLIS_AI_MAX_QUESTION_CHARACTERS, "question")?;
        self.catalog.validate()?;
        if self.conversation.len() > PERSLIS_AI_MAX_CONVERSATION_TURNS {
            return Err(ContractError::PerslisAiBound("conversation"));
        }
        for turn in &self.conversation {
            require_text(&turn.text, "conversation[].text")?;
            require_at_most_chars(&turn.text, PERSLIS_AI_MAX_TURN_CHARACTERS, "conversation[].text")?;
        }
        Ok(())
    }
}

#[derive(Clone, Copy, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct PerslisAiUsageV1 {
    pub input_tokens: u64,
    pub output_tokens: u64,
    pub cache_read_input_tokens: u64,
    pub cache_creation_input_tokens: u64,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct PerslisAiReferenceV1 {
    pub folder: String,
    pub path: String,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct PerslisAiAnswerV1 {
    pub schema_version: String,
    pub request_id: String,
    pub answer: String,
    pub model: String,
    pub usage: PerslisAiUsageV1,
    pub references: Vec<PerslisAiReferenceV1>,
    pub answered_at: DateTime<Utc>,
    pub warnings: Vec<String>,
}

impl PerslisAiAnswerV1 {
    pub fn validate(&self) -> Result<(), ContractError> {
        require_schema(&self.schema_version, PERSLIS_AI_ANSWER_SCHEMA_V1)?;
        require_text(&self.request_id, "requestId")?;
        require_text(&self.answer, "answer")?;
        require_at_most_chars(&self.answer, PERSLIS_AI_MAX_ANSWER_CHARACTERS, "answer")?;
        require_text(&self.model, "model")?;
        if self.references.len() > PERSLIS_AI_MAX_CATALOG_ITEMS {
            return Err(ContractError::PerslisAiBound("references"));
        }
        for reference in &self.references {
            require_text(&reference.folder, "references[].folder")?;
            require_text(&reference.path, "references[].path")?;
        }
        Ok(())
    }
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "kebab-case")]
pub enum PerslisAiErrorCode {
    InvalidRequest,
    AccessCodeRequired,
    Unauthorized,
    SessionExpired,
    RateLimited,
    UpstreamUnavailable,
    Refused,
    Internal,
}

impl PerslisAiErrorCode {
    /// Retryability is a property of the code, never of the message, so a
    /// client can never be talked into retrying a refusal.
    pub fn is_retryable(self) -> bool {
        matches!(
            self,
            PerslisAiErrorCode::RateLimited
                | PerslisAiErrorCode::UpstreamUnavailable
                | PerslisAiErrorCode::Internal
        )
    }

    pub fn http_status(self) -> u16 {
        match self {
            PerslisAiErrorCode::InvalidRequest => 400,
            PerslisAiErrorCode::AccessCodeRequired => 401,
            PerslisAiErrorCode::Unauthorized => 401,
            PerslisAiErrorCode::SessionExpired => 401,
            PerslisAiErrorCode::RateLimited => 429,
            PerslisAiErrorCode::UpstreamUnavailable => 503,
            PerslisAiErrorCode::Refused => 422,
            PerslisAiErrorCode::Internal => 500,
        }
    }
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct PerslisAiErrorV1 {
    pub schema_version: String,
    pub code: PerslisAiErrorCode,
    pub message: String,
    pub retryable: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub retry_after_seconds: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub request_id: Option<String>,
}

impl PerslisAiErrorV1 {
    pub fn validate(&self) -> Result<(), ContractError> {
        require_schema(&self.schema_version, PERSLIS_AI_ERROR_SCHEMA_V1)?;
        require_text(&self.message, "message")?;
        require_at_most_chars(&self.message, PERSLIS_AI_MAX_ERROR_MESSAGE_CHARACTERS, "message")?;
        if let Some(seconds) = self.retry_after_seconds {
            if seconds == 0 || seconds > PERSLIS_AI_MAX_RETRY_AFTER_SECONDS {
                return Err(ContractError::PerslisAiBound("retryAfterSeconds"));
            }
        }
        if self.retryable != self.code.is_retryable() {
            return Err(ContractError::PerslisAiInvalid(
                "retryable flag disagrees with the error code",
            ));
        }
        if self.retry_after_seconds.is_some() && !self.retryable {
            return Err(ContractError::PerslisAiInvalid(
                "a non-retryable error cannot carry a retry delay",
            ));
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn session_request() -> PerslisAiSessionRequestV1 {
        serde_json::from_str(include_str!(
            "../../../contracts/fixtures/perslis-ai-session-request.v1.json"
        ))
        .expect("session request fixture deserializes")
    }

    fn session() -> PerslisAiSessionV1 {
        serde_json::from_str(include_str!(
            "../../../contracts/fixtures/perslis-ai-session.v1.json"
        ))
        .expect("session fixture deserializes")
    }

    fn ask_request() -> PerslisAiAskRequestV1 {
        serde_json::from_str(include_str!(
            "../../../contracts/fixtures/perslis-ai-ask-request.v1.json"
        ))
        .expect("ask request fixture deserializes")
    }

    fn answer() -> PerslisAiAnswerV1 {
        serde_json::from_str(include_str!(
            "../../../contracts/fixtures/perslis-ai-answer.v1.json"
        ))
        .expect("answer fixture deserializes")
    }

    fn error() -> PerslisAiErrorV1 {
        serde_json::from_str(include_str!(
            "../../../contracts/fixtures/perslis-ai-error.v1.json"
        ))
        .expect("error fixture deserializes")
    }

    #[test]
    fn every_perslis_ai_fixture_validates() {
        session_request().validate().expect("session request fixture");
        session().validate().expect("session fixture");
        ask_request().validate().expect("ask request fixture");
        answer().validate().expect("answer fixture");
        error().validate().expect("error fixture");
    }

    #[test]
    fn fixtures_round_trip_without_losing_fields() {
        let request = ask_request();
        let encoded = serde_json::to_string(&request).expect("serialize");
        let decoded: PerslisAiAskRequestV1 = serde_json::from_str(&encoded).expect("deserialize");
        assert_eq!(request, decoded);
        let value: serde_json::Value = serde_json::from_str(&encoded).expect("value");
        assert_eq!(value["catalog"]["items"][0]["sizeBytes"], 184320);
        assert_eq!(value["conversation"][1]["role"], "assistant");
    }

    #[test]
    fn schema_versions_are_enforced() {
        let mut request = ask_request();
        request.schema_version = "list.perslis-ai-ask-request.v0".to_owned();
        assert_eq!(
            request.validate(),
            Err(ContractError::UnsupportedSchema(
                "list.perslis-ai-ask-request.v0".to_owned()
            ))
        );
    }

    fn grant_request() -> PerslisAiSessionRequestV1 {
        serde_json::from_str(include_str!(
            "../../../contracts/fixtures/perslis-ai-session-request-grant.v1.json"
        ))
        .expect("grant request fixture deserializes")
    }

    #[test]
    fn session_request_requires_the_store_client_and_a_bounded_code() {
        let mut request = session_request();
        request.client.app = "list-desktop".to_owned();
        assert!(matches!(request.validate(), Err(ContractError::PerslisAiInvalid(_))));
        let mut short = session_request();
        short.access_code = Some("short".to_owned());
        assert_eq!(short.validate(), Err(ContractError::PerslisAiBound("accessCode")));
    }

    #[test]
    fn session_request_takes_exactly_one_credential() {
        grant_request().validate().expect("grant fixture validates");
        let mut none = session_request();
        none.access_code = None;
        assert!(matches!(none.validate(), Err(ContractError::PerslisAiInvalid(_))));
        let mut two = session_request();
        two.grant = Some("v1.grant.signature-long-enough".to_owned());
        assert!(matches!(two.validate(), Err(ContractError::PerslisAiInvalid(_))));
        let mut refresh = session_request();
        refresh.access_code = None;
        refresh.refresh_token = Some("v1.refresh.signature-long-enough".to_owned());
        refresh.validate().expect("refresh token request validates");
        let mut tiny = session_request();
        tiny.access_code = None;
        tiny.grant = Some("short".to_owned());
        assert_eq!(tiny.validate(), Err(ContractError::PerslisAiBound("grant")));
        let encoded = serde_json::to_string(&refresh).unwrap();
        assert!(!encoded.contains("accessCode"), "absent credentials are omitted on the wire: {encoded}");
    }

    #[test]
    fn session_carries_the_account_and_refresh_token_for_sign_in_sessions() {
        let session = session();
        assert_eq!(session.account.as_ref().map(|account| account.provider), Some(PerslisAiAccountProvider::Google));
        assert_eq!(session.account.as_ref().and_then(|account| account.email.clone()).as_deref(), Some("someone@example.com"));
        assert!(session.refresh_token.is_some());
        let mut code_session = session;
        code_session.refresh_token = None;
        code_session.account = Some(PerslisAiAccountV1 { provider: PerslisAiAccountProvider::AccessCode, email: None });
        code_session.validate().expect("access-code sessions carry no refresh token");
        let encoded = serde_json::to_string(&code_session).unwrap();
        assert!(!encoded.contains("refreshToken"));
    }

    #[test]
    fn session_rejects_unsafe_data_policy_and_bad_expiry() {
        let mut stored = session();
        stored.data_policy.stored_by_perslis = true;
        assert_eq!(stored.validate(), Err(ContractError::PerslisAiUnsafeDataPolicy));
        let mut trained = session();
        trained.data_policy.used_for_training = true;
        assert_eq!(trained.validate(), Err(ContractError::PerslisAiUnsafeDataPolicy));
        let mut expired = session();
        expired.expires_at = expired.issued_at;
        assert!(matches!(expired.validate(), Err(ContractError::PerslisAiInvalid(_))));
        let live = session();
        assert!(live.is_live_at(live.issued_at));
        assert!(!live.is_live_at(live.expires_at));
    }

    #[test]
    fn session_limits_must_match_the_contract_constants() {
        let mut session = session();
        session.limits.max_catalog_items = 401;
        assert_eq!(
            session.validate(),
            Err(ContractError::PerslisAiInvalid("limits.maxCatalogItems"))
        );
    }

    #[test]
    fn ask_request_rejects_oversized_question_and_conversation() {
        let mut long_question = ask_request();
        long_question.question = "x".repeat(PERSLIS_AI_MAX_QUESTION_CHARACTERS + 1);
        assert_eq!(
            long_question.validate(),
            Err(ContractError::PerslisAiBound("question"))
        );
        let mut long_conversation = ask_request();
        long_conversation.conversation = (0..PERSLIS_AI_MAX_CONVERSATION_TURNS + 1)
            .map(|index| PerslisAiTurnV1 {
                role: if index % 2 == 0 { PerslisAiRole::User } else { PerslisAiRole::Assistant },
                text: "turn".to_owned(),
            })
            .collect();
        assert_eq!(
            long_conversation.validate(),
            Err(ContractError::PerslisAiBound("conversation"))
        );
    }

    #[test]
    fn catalog_paths_must_stay_relative() {
        for rejected in [
            "/Users/someone/Documents/secret.pdf",
            "\\\\server\\share\\file.txt",
            "C:\\Users\\someone\\file.txt",
            "../outside.txt",
            "photos/../../etc/passwd",
            "",
        ] {
            assert!(!catalog_path_is_relative(rejected), "{rejected:?} must be rejected");
            let mut request = ask_request();
            request.catalog.items[0].path = rejected.to_owned();
            assert!(
                request.validate().is_err(),
                "ask request with path {rejected:?} must not validate"
            );
        }
        for accepted in ["Taxes/2025/W-2.pdf", "notes.md", "a..b/c", "sub\\win-style.txt"] {
            assert!(catalog_path_is_relative(accepted), "{accepted:?} must be accepted");
        }
    }

    #[test]
    fn catalog_items_must_reference_a_declared_folder_and_report_counts_honestly() {
        let mut orphan = ask_request();
        orphan.catalog.items[0].folder = "f-missing".to_owned();
        assert!(matches!(orphan.validate(), Err(ContractError::PerslisAiInvalid(_))));
        let mut miscounted = ask_request();
        miscounted.catalog.total_items = 99;
        assert!(matches!(miscounted.validate(), Err(ContractError::PerslisAiInvalid(_))));
        let mut truncated = ask_request();
        truncated.catalog.truncated = true;
        truncated.catalog.total_items = 5000;
        truncated.validate().expect("a truncated catalog may report more items than it carries");
        let mut too_many = ask_request();
        let template = too_many.catalog.items[0].clone();
        too_many.catalog.items = (0..PERSLIS_AI_MAX_CATALOG_ITEMS + 1)
            .map(|index| PerslisAiCatalogItemV1 {
                path: format!("file-{index}.txt"),
                ..template.clone()
            })
            .collect();
        too_many.catalog.truncated = true;
        too_many.catalog.total_items = too_many.catalog.items.len() as u64;
        assert_eq!(
            too_many.validate(),
            Err(ContractError::PerslisAiBound("catalog.items"))
        );
    }

    #[test]
    fn answer_requires_text_and_a_known_model() {
        let mut empty = answer();
        empty.answer = "   ".to_owned();
        assert_eq!(empty.validate(), Err(ContractError::EmptyField("answer")));
        let mut no_model = answer();
        no_model.model = String::new();
        assert_eq!(no_model.validate(), Err(ContractError::EmptyField("model")));
    }

    #[test]
    fn conversation_window_keeps_the_last_turns_and_cuts_long_answers() {
        let turns: Vec<PerslisAiTurnV1> = (0..PERSLIS_AI_MAX_CONVERSATION_TURNS + 3)
            .map(|index| PerslisAiTurnV1 {
                role: if index % 2 == 0 { PerslisAiRole::User } else { PerslisAiRole::Assistant },
                text: if index == 5 { "x".repeat(PERSLIS_AI_MAX_TURN_CHARACTERS + 500) } else { format!("turn {index}") },
            })
            .chain(std::iter::once(PerslisAiTurnV1 { role: PerslisAiRole::Assistant, text: "   ".to_owned() }))
            .collect();
        let window = conversation_window(turns);
        assert_eq!(window.len(), PERSLIS_AI_MAX_CONVERSATION_TURNS);
        assert_eq!(window.last().unwrap().text, format!("turn {}", PERSLIS_AI_MAX_CONVERSATION_TURNS + 2));
        assert!(window.iter().all(|turn| turn.text.chars().count() <= PERSLIS_AI_MAX_TURN_CHARACTERS));
        let mut request = ask_request();
        request.conversation = window;
        request.validate().expect("a windowed conversation always validates");
    }

    #[test]
    fn error_bounds_are_enforced() {
        let mut long = error();
        long.message = "m".repeat(PERSLIS_AI_MAX_ERROR_MESSAGE_CHARACTERS + 1);
        assert_eq!(long.validate(), Err(ContractError::PerslisAiBound("message")));
        let mut delay = error();
        delay.retry_after_seconds = Some(PERSLIS_AI_MAX_RETRY_AFTER_SECONDS + 1);
        assert_eq!(delay.validate(), Err(ContractError::PerslisAiBound("retryAfterSeconds")));
        delay.retry_after_seconds = Some(0);
        assert_eq!(delay.validate(), Err(ContractError::PerslisAiBound("retryAfterSeconds")));
    }

    #[test]
    fn error_retryability_is_fixed_by_code() {
        let mut refused = error();
        refused.code = PerslisAiErrorCode::Refused;
        assert!(matches!(refused.validate(), Err(ContractError::PerslisAiInvalid(_))));
        refused.retryable = false;
        assert!(matches!(refused.validate(), Err(ContractError::PerslisAiInvalid(_))));
        refused.retry_after_seconds = None;
        refused.validate().expect("a non-retryable refusal without a delay validates");
        assert_eq!(PerslisAiErrorCode::Refused.http_status(), 422);
        assert_eq!(PerslisAiErrorCode::RateLimited.http_status(), 429);
        assert!(!PerslisAiErrorCode::InvalidRequest.is_retryable());
        assert!(PerslisAiErrorCode::UpstreamUnavailable.is_retryable());
    }
}
