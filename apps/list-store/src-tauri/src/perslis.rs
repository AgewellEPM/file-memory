//! HTTPS client for the Perslis AI lane (`contracts/perslis-ai/v1`).
//!
//! Every request is validated against the contract before it leaves the
//! machine and every response is validated before it is shown. Errors are
//! typed so the UI can distinguish "retry later" from "this will never work"
//! without parsing prose.

use list_contracts::{
    ContractError, PERSLIS_AI_MAX_REQUEST_BYTES, PerslisAiAnswerV1, PerslisAiAskRequestV1,
    PerslisAiErrorCode, PerslisAiErrorV1, PerslisAiSessionRequestV1, PerslisAiSessionV1,
};
use serde::de::DeserializeOwned;
use std::time::Duration;

pub const PRODUCTION_BASE_URL: &str = "https://perslis.com";
pub const SESSION_PATH: &str = "/api/list/v1/session";
pub const ASK_PATH: &str = "/api/list/v1/ask";
const REQUEST_TIMEOUT: Duration = Duration::from_secs(75);

#[derive(Debug, thiserror::Error)]
pub enum PerslisError {
    #[error("{0}")]
    Contract(#[from] ContractError),
    #[error("Perslis declined the request: {}", .0.message)]
    Api(PerslisAiErrorV1),
    #[error("could not reach Perslis: {0}")]
    Transport(String),
    #[error("Perslis returned an unreadable response: {0}")]
    Malformed(String),
}

impl PerslisError {
    pub fn code(&self) -> &'static str {
        match self {
            PerslisError::Contract(_) => "contract",
            PerslisError::Api(error) => match error.code {
                PerslisAiErrorCode::InvalidRequest => "invalid-request",
                PerslisAiErrorCode::AccessCodeRequired => "access-code-required",
                PerslisAiErrorCode::Unauthorized => "unauthorized",
                PerslisAiErrorCode::SessionExpired => "session-expired",
                PerslisAiErrorCode::RateLimited => "rate-limited",
                PerslisAiErrorCode::UpstreamUnavailable => "upstream-unavailable",
                PerslisAiErrorCode::Refused => "refused",
                PerslisAiErrorCode::Internal => "internal",
            },
            PerslisError::Transport(_) => "transport",
            PerslisError::Malformed(_) => "malformed",
        }
    }

    pub fn retryable(&self) -> bool {
        match self {
            PerslisError::Api(error) => error.retryable,
            PerslisError::Transport(_) => true,
            PerslisError::Contract(_) | PerslisError::Malformed(_) => false,
        }
    }
}

/// Only perslis.com, or a loopback address for local end-to-end runs, may
/// serve this lane. Anything else is refused before a single byte is sent.
pub fn endpoint_is_allowed(base_url: &str) -> bool {
    if base_url == PRODUCTION_BASE_URL {
        return true;
    }
    let Some(rest) = base_url.strip_prefix("http://") else {
        return false;
    };
    let host_port = rest.trim_end_matches('/');
    let (host, port) = match host_port.rsplit_once(':') {
        Some((host, port)) => (host, port),
        None => return false,
    };
    matches!(host, "127.0.0.1" | "localhost") && port.parse::<u16>().is_ok()
}

#[derive(Clone)]
pub struct PerslisClient {
    base_url: String,
    http: reqwest::Client,
}

impl PerslisClient {
    pub fn new(base_url: &str) -> Result<Self, PerslisError> {
        if !endpoint_is_allowed(base_url) {
            return Err(PerslisError::Transport(format!(
                "{base_url} is not an allowed Perslis endpoint"
            )));
        }
        let http = reqwest::Client::builder()
            .timeout(REQUEST_TIMEOUT)
            .user_agent(concat!("list-store/", env!("CARGO_PKG_VERSION")))
            .build()
            .map_err(|error| PerslisError::Transport(error.to_string()))?;
        Ok(Self {
            base_url: base_url.trim_end_matches('/').to_owned(),
            http,
        })
    }

    pub fn base_url(&self) -> &str {
        &self.base_url
    }

    pub async fn open_session(
        &self,
        request: &PerslisAiSessionRequestV1,
    ) -> Result<PerslisAiSessionV1, PerslisError> {
        request.validate()?;
        let response = self
            .http
            .post(format!("{}{SESSION_PATH}", self.base_url))
            .json(request)
            .send()
            .await
            .map_err(|error| PerslisError::Transport(error.to_string()))?;
        let session: PerslisAiSessionV1 = decode(response).await?;
        session.validate()?;
        Ok(session)
    }

    pub async fn ask(
        &self,
        token: &str,
        request: &PerslisAiAskRequestV1,
    ) -> Result<PerslisAiAnswerV1, PerslisError> {
        request.validate()?;
        let body = serde_json::to_vec(request)
            .map_err(|error| PerslisError::Malformed(error.to_string()))?;
        if body.len() > PERSLIS_AI_MAX_REQUEST_BYTES {
            return Err(PerslisError::Contract(ContractError::PerslisAiBound("request bytes")));
        }
        let response = self
            .http
            .post(format!("{}{ASK_PATH}", self.base_url))
            .bearer_auth(token)
            .header(reqwest::header::CONTENT_TYPE, "application/json")
            .body(body)
            .send()
            .await
            .map_err(|error| PerslisError::Transport(error.to_string()))?;
        let answer: PerslisAiAnswerV1 = decode(response).await?;
        answer.validate()?;
        if answer.request_id != request.request_id {
            return Err(PerslisError::Malformed(
                "answer does not belong to this question".to_owned(),
            ));
        }
        Ok(answer)
    }
}

async fn decode<T: DeserializeOwned>(response: reqwest::Response) -> Result<T, PerslisError> {
    let status = response.status();
    let body = response
        .text()
        .await
        .map_err(|error| PerslisError::Transport(error.to_string()))?;
    if status.is_success() {
        return serde_json::from_str(&body)
            .map_err(|error| PerslisError::Malformed(format!("HTTP {status}: {error}")));
    }
    match serde_json::from_str::<PerslisAiErrorV1>(&body) {
        Ok(error) if error.validate().is_ok() => Err(PerslisError::Api(error)),
        _ => Err(PerslisError::Malformed(format!(
            "HTTP {status} without a contract error body"
        ))),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Read, Write};
    use std::net::TcpListener;
    use std::sync::{Arc, Mutex};

    /// One-shot fake Perslis: records the request head + body, replies with
    /// the given status and JSON body.
    fn fake_server(status: &'static str, body: &'static str) -> (String, Arc<Mutex<String>>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let address = format!("http://127.0.0.1:{}", listener.local_addr().unwrap().port());
        let captured = Arc::new(Mutex::new(String::new()));
        let sink = Arc::clone(&captured);
        std::thread::spawn(move || {
            let (mut socket, _) = listener.accept().unwrap();
            let mut raw = Vec::new();
            let mut buffer = [0_u8; 4096];
            loop {
                let read = socket.read(&mut buffer).unwrap();
                raw.extend_from_slice(&buffer[..read]);
                let text = String::from_utf8_lossy(&raw).into_owned();
                if let Some(head_end) = text.find("\r\n\r\n") {
                    let head = &text[..head_end];
                    let length = head
                        .lines()
                        .find_map(|line| {
                            line.to_ascii_lowercase()
                                .strip_prefix("content-length:")
                                .map(|value| value.trim().parse::<usize>().unwrap())
                        })
                        .unwrap_or(0);
                    if raw.len() >= head_end + 4 + length {
                        break;
                    }
                }
                if read == 0 {
                    break;
                }
            }
            *sink.lock().unwrap() = String::from_utf8_lossy(&raw).into_owned();
            let response = format!(
                "HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                body.len()
            );
            socket.write_all(response.as_bytes()).unwrap();
        });
        (address, captured)
    }

    fn ask_request() -> PerslisAiAskRequestV1 {
        serde_json::from_str(include_str!(
            "../../../../contracts/fixtures/perslis-ai-ask-request.v1.json"
        ))
        .unwrap()
    }

    #[test]
    fn only_perslis_or_loopback_endpoints_are_allowed() {
        assert!(endpoint_is_allowed("https://perslis.com"));
        assert!(endpoint_is_allowed("http://127.0.0.1:8765"));
        assert!(endpoint_is_allowed("http://localhost:8765"));
        assert!(!endpoint_is_allowed("https://perslis.com.evil.example"));
        assert!(!endpoint_is_allowed("http://perslis.com"));
        assert!(!endpoint_is_allowed("http://10.0.0.5:8765"));
        assert!(!endpoint_is_allowed("http://127.0.0.1"));
        assert!(PerslisClient::new("https://example.com").is_err());
    }

    #[tokio::test]
    async fn ask_sends_bearer_token_and_validates_the_answer() {
        let (address, captured) = fake_server(
            "200 OK",
            include_str!("../../../../contracts/fixtures/perslis-ai-answer.v1.json"),
        );
        let client = PerslisClient::new(&address).unwrap();
        let answer = client.ask("v1.token.sig", &ask_request()).await.unwrap();
        assert_eq!(answer.references.len(), 3);
        let request = captured.lock().unwrap().clone();
        assert!(request.starts_with(&format!("POST {ASK_PATH} HTTP/1.1")), "{request}");
        assert!(request.to_ascii_lowercase().contains("authorization: bearer v1.token.sig"));
        assert!(request.contains("\"schemaVersion\":\"list.perslis-ai-ask-request.v1\""));
        assert!(!request.contains("/private/"), "no absolute paths may be sent");
    }

    #[tokio::test]
    async fn ask_rejects_an_answer_for_a_different_question() {
        let (address, _) = fake_server(
            "200 OK",
            include_str!("../../../../contracts/fixtures/perslis-ai-answer.v1.json"),
        );
        let client = PerslisClient::new(&address).unwrap();
        let mut request = ask_request();
        request.request_id = "11111111-2222-4333-8444-555555555555".to_owned();
        let error = client.ask("token", &request).await.unwrap_err();
        assert!(matches!(error, PerslisError::Malformed(_)), "{error}");
    }

    #[tokio::test]
    async fn contract_errors_are_typed_and_keep_their_retryability() {
        let (address, _) = fake_server(
            "429 Too Many Requests",
            include_str!("../../../../contracts/fixtures/perslis-ai-error.v1.json"),
        );
        let client = PerslisClient::new(&address).unwrap();
        let error = client.ask("token", &ask_request()).await.unwrap_err();
        assert_eq!(error.code(), "rate-limited");
        assert!(error.retryable());
    }

    #[tokio::test]
    async fn non_contract_failures_are_malformed_not_retried_blindly() {
        let (address, _) = fake_server("502 Bad Gateway", "<html>upstream</html>");
        let client = PerslisClient::new(&address).unwrap();
        let error = client.ask("token", &ask_request()).await.unwrap_err();
        assert_eq!(error.code(), "malformed");
        assert!(!error.retryable());
    }

    #[tokio::test]
    async fn open_session_validates_the_data_policy_before_trusting_it() {
        let (address, _) = fake_server(
            "200 OK",
            r#"{"schemaVersion":"list.perslis-ai-session.v1","token":"v1.abcdefghijklmnop.q","issuedAt":"2026-09-23T04:00:00Z","expiresAt":"2026-09-24T04:00:00Z","limits":{"maxQuestionCharacters":2000,"maxCatalogItems":400,"maxConversationTurns":12,"maxAnswerTokens":1500},"model":"claude-opus-5","dataPolicy":{"provider":"anthropic","storedByPerslis":true,"usedForTraining":false,"providerRetentionDays":30}}"#,
        );
        let client = PerslisClient::new(&address).unwrap();
        let request: PerslisAiSessionRequestV1 = serde_json::from_str(include_str!(
            "../../../../contracts/fixtures/perslis-ai-session-request.v1.json"
        ))
        .unwrap();
        let error = client.open_session(&request).await.unwrap_err();
        assert!(matches!(
            error,
            PerslisError::Contract(ContractError::PerslisAiUnsafeDataPolicy)
        ));
    }
}
