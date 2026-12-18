//! A single operator, a single offline workspace. The official Tunnel client
//! owns authentication and delivery outside the private stdio child.
use std::{
    convert::Infallible, env, ffi::OsStr, io::Write, net::Ipv4Addr, path::Path, sync::Arc,
    time::Duration,
};

use ctutils::CtEq;
use http_body_util::{BodyExt, Empty, Full, LengthLimitError, Limited, combinators::BoxBody};
use hyper::{
    Request, Response, StatusCode,
    body::{Bytes, Incoming},
    header::{AUTHORIZATION, HOST, HeaderValue, WWW_AUTHENTICATE},
    server::conn::http1,
    service::service_fn,
};
use hyper_util::rt::TokioIo;
use rmcp::{
    model::CallToolRequestParams,
    transport::streamable_http_server::{
        StreamableHttpServerConfig, StreamableHttpService, session::local::LocalSessionManager,
    },
};
use tokio::{io::AsyncReadExt, net::TcpListener, sync::Mutex, task::JoinSet, time::timeout};
use uuid::Uuid;

use crate::{Failure, Fixture, Spike, dev_tasks, inventory, lower_hex};

const WORKSPACE: &str = "MCP_LAB_SPIKE_WORKSPACE";
const PROTOCOL: &str = "mcp-protocol-version";
const VERSION: &str = "2025-11-25";
const SESSION: &str = "mcp-session-id";
const MAX_SESSIONS: usize = 4;
const MAX_CONNECTIONS: usize = 16;
const MAX_HTTP_BODY: usize = 64 * 1024;
const BODY_TIMEOUT: Duration = Duration::from_secs(5);

#[derive(Clone)]
pub(super) struct Scope {
    pub(super) workspace_id: String,
    pub(super) http: bool,
}

impl Scope {
    pub(super) fn select(flag: Option<&OsStr>) -> Result<Option<Self>, Failure> {
        let http = match flag.and_then(OsStr::to_str) {
            Some("--fixture-http-read-only") => true,
            Some("--fixture-tunnel-read-only") => false,
            _ if env::var_os(WORKSPACE).is_some() => {
                return Err("scoped fixture requires an explicit scoped transport".into());
            }
            _ => return Ok(None),
        };
        if env::vars_os().any(|(name, _)| {
            name.as_encoded_bytes().starts_with(b"MCP_LAB_")
                && name != WORKSPACE
                && name != "MCP_LAB_SPIKE_DIR"
        }) {
            return Err("scoped transports reject other MCP Lab settings".into());
        }
        let workspace_id = env::var(WORKSPACE).map_err(|_| "missing transport workspace")?;
        if Uuid::parse_str(&workspace_id)?.to_string() != workspace_id {
            return Err("expected canonical transport workspace".into());
        }
        Ok(Some(Self { workspace_id, http }))
    }

    pub(super) fn fixture<'a>(&self, dir: &'a Path) -> Result<Fixture<'a>, Failure> {
        let fixture = Fixture::open_rollback_snapshot(dir)?;
        inventory::scoped_workspace(&fixture, &self.workspace_id)?;
        Ok(fixture)
    }

    /// An additional constraint, never an alternative to the profile checks.
    pub(super) fn permits(&self, params: &CallToolRequestParams) -> bool {
        let keys = match params.name.as_ref() {
            "workspace_list" => return params.arguments.as_ref().is_none_or(|a| a.is_empty()),
            "workspace_metadata_status" | "dev_tasks" => dev_tasks::DEV_TASKS_ARGUMENTS,
            "dev_task_search" => dev_tasks::DEV_TASK_SEARCH_ARGUMENTS,
            _ => return false,
        };
        params.arguments.as_ref().is_some_and(|args| {
            args.get("workspace_id").and_then(|v| v.as_str()) == Some(self.workspace_id.as_str())
                && args.keys().all(|k| keys.contains(&k.as_str()))
        })
    }
}

type Reply = Response<BoxBody<Bytes, Infallible>>;

fn refuse(status: StatusCode) -> Reply {
    let mut reply = Response::new(Empty::new().boxed());
    *reply.status_mut() = status;
    if status == StatusCode::UNAUTHORIZED {
        reply
            .headers_mut()
            .insert(WWW_AUTHENTICATE, HeaderValue::from_static("Bearer"));
    }
    reply
}

struct Endpoint {
    authorization: String,
    authority: String,
    service: StreamableHttpService<Arc<Spike>, LocalSessionManager>,
    sessions: Arc<LocalSessionManager>,
    admission: Mutex<()>,
}

impl Endpoint {
    async fn handle(&self, req: Request<Incoming>) -> Reply {
        // Check every method, including GET/DELETE for an existing session.
        // Do not put credentials in the SDK's per-request extensions.
        let headers = req.headers();
        let mut credentials = headers.get_all(AUTHORIZATION).iter();
        if !credentials
            .next()
            .is_some_and(|v| bool::from(v.as_bytes().ct_eq(self.authorization.as_bytes())))
            || credentials.next().is_some()
        {
            return refuse(StatusCode::UNAUTHORIZED);
        }
        if req.uri() != "/mcp" || req.uri().authority().is_some() {
            return refuse(StatusCode::NOT_FOUND);
        }
        let mut hosts = headers.get_all(HOST).iter();
        if !hosts.next().is_some_and(|v| v == self.authority.as_str()) || hosts.next().is_some() {
            return refuse(StatusCode::FORBIDDEN);
        }
        // Rehearse the same session-based protocol as the stdio oracle.
        let mut versions = headers.get_all(PROTOCOL).iter();
        if versions.next().is_some_and(|v| v != VERSION) || versions.next().is_some() {
            return refuse(StatusCode::BAD_REQUEST);
        }
        let mut ids = headers.get_all(SESSION).iter();
        let id = ids.next();
        if ids.next().is_some() || id.is_some_and(|v| v.to_str().is_err()) {
            return refuse(StatusCode::BAD_REQUEST);
        }
        let creates_session = id.is_none() && req.method() == hyper::Method::POST;
        // Never hold the session admission lock while reading network data.
        // Bound the body before dispatch; Full reuses the collected bytes.
        let (parts, body) = req.into_parts();
        let body = match timeout(BODY_TIMEOUT, Limited::new(body, MAX_HTTP_BODY).collect()).await {
            Ok(Ok(body)) => body.to_bytes(),
            Ok(Err(error)) if error.is::<LengthLimitError>() => {
                return refuse(StatusCode::PAYLOAD_TOO_LARGE);
            }
            Ok(Err(_)) => return refuse(StatusCode::BAD_REQUEST),
            Err(_) => return refuse(StatusCode::REQUEST_TIMEOUT),
        };
        let mut req = Request::from_parts(parts, Full::new(body));
        // Only a POST without a session id can allocate a new session. Keep
        // admission until the SDK has registered it; deletion remains concurrent.
        let _admission = if creates_session {
            let guard = self.admission.lock().await;
            if self.sessions.sessions.read().await.len() >= MAX_SESSIONS {
                return refuse(StatusCode::TOO_MANY_REQUESTS);
            }
            Some(guard)
        } else {
            None
        };
        req.headers_mut().remove(AUTHORIZATION);
        req.headers_mut()
            .insert(PROTOCOL, HeaderValue::from_static(VERSION));
        let deleting = req.method() == hyper::Method::DELETE;
        let mut reply = self.service.handle(req).await;
        // rmcp 3.15 waits for close_session before returning an empty 202.
        // The pinned Python SDK reports that as failure. Only normalize that
        // completed DELETE, never POST notifications or unknown sessions.
        if deleting && reply.status() == StatusCode::ACCEPTED {
            *reply.status_mut() = StatusCode::NO_CONTENT;
        }
        reply
    }
}

pub(super) async fn serve_http(server: Spike) -> Result<(), Failure> {
    if server.scope.is_none() || server.profile != crate::Profile::ReadOnly || server.writable {
        return Err("expected scoped read-only server".into());
    }
    // Private parent pipe only. No secret in argv, environment, URLs or files.
    if rustix::fs::FileType::from_raw_mode(rustix::fs::fstat(std::io::stdin())?.st_mode)
        != rustix::fs::FileType::Fifo
    {
        return Err("HTTP requires a private startup pipe".into());
    }
    let mut input = tokio::io::stdin();
    let mut key = [0u8; 32];
    input
        .read_exact(&mut key)
        .await
        .map_err(|_| "missing HTTP credentials")?;
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).await?;
    let address = listener.local_addr()?;
    let config = StreamableHttpServerConfig::default()
        .with_allowed_hosts([address.to_string()])
        .enforce_origin_validation()
        .with_legacy_session_mode(true)
        .with_max_request_body_bytes(MAX_HTTP_BODY);
    let cancel = config.cancellation_token.clone();
    let mut manager = LocalSessionManager::default();
    manager.session_config.keep_alive = Some(Duration::from_secs(60));
    manager.session_config.init_timeout = Some(Duration::from_secs(5));
    let sessions = Arc::new(manager);
    let server = Arc::new(server);
    let endpoint = Arc::new(Endpoint {
        authorization: format!("Bearer {}", lower_hex(&key)),
        authority: address.to_string(),
        service: StreamableHttpService::new(move || Ok(server.clone()), sessions.clone(), config),
        sessions,
        admission: Mutex::new(()),
    });
    let mut connections = JoinSet::new();
    writeln!(std::io::stdout(), "{}", address.port())?;
    std::io::stdout().flush()?;
    let mut shutdown = std::pin::pin!(input.read_u8());
    loop {
        tokio::select! {
            biased;
            _ = &mut shutdown => break,
            _ = connections.join_next(), if !connections.is_empty() => {},
            accepted = listener.accept(), if connections.len() < MAX_CONNECTIONS => {
                let (stream, _) = accepted?;
                let endpoint = endpoint.clone();
                connections.spawn(async move {
                    let service = service_fn(move |request| {
                        let endpoint = endpoint.clone();
                        async move { Ok::<_, Infallible>(endpoint.handle(request).await) }
                    });
                    let io = TokioIo::new(stream);
                    let connection = http1::Builder::new()
                        .max_headers(40)
                        .max_buf_size(16 * 1024)
                        .serve_connection(io, service);
                    let _ = timeout(Duration::from_secs(60), connection).await;
                });
            }
        }
    }
    cancel.cancel();
    connections.shutdown().await;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{Catalog, DESCRIPTORS};

    #[test]
    fn scope_denies_other_tools_without_executing_them() {
        let catalog = Catalog::new(&DESCRIPTORS, |_| true).unwrap();
        let scope = Scope {
            workspace_id: Uuid::new_v4().to_string(),
            http: true,
        };
        let with_id = |name, id: &str| {
            CallToolRequestParams::new(name)
                .with_arguments([("workspace_id".into(), id.into())].into_iter().collect())
        };
        for tool in &catalog.tools {
            let name = &tool.name;
            let no_args = CallToolRequestParams::new(name.clone());
            assert_eq!(scope.permits(&no_args), name == "workspace_list", "{name}");
            assert_eq!(
                scope.permits(&with_id(name.clone(), &scope.workspace_id)),
                matches!(
                    name.as_ref(),
                    "workspace_metadata_status" | "dev_tasks" | "dev_task_search"
                ),
                "{name}",
            );
            assert!(!scope.permits(&with_id(name.clone(), "other")), "{name}");
        }
        assert!(!scope.permits(&CallToolRequestParams::new("new_unclassified_tool")));
    }
}
