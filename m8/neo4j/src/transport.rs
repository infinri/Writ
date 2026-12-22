use std::convert::Infallible;
use std::io::{self, Write};
use std::net::SocketAddr;
use std::pin::Pin;
use std::task::{Context, Poll};
use std::time::Duration;

use base64::{engine::general_purpose::STANDARD, Engine as _};
use bytes::Bytes;
use hyper::body::{Body, Frame, SizeHint};
use hyper::header::{HeaderValue, ACCEPT, AUTHORIZATION, CONTENT_TYPE};
use hyper::{Request, StatusCode, Uri};
use hyper_rustls::{HttpsConnector, HttpsConnectorBuilder};
use hyper_util::client::legacy::{connect::HttpConnector, Client};
use hyper_util::rt::{TokioExecutor, TokioTimer};
use serde::{de::DeserializeOwned, Deserialize, Serialize};
use serde_json::Value;

use crate::GraphError;

const MAX_WIRE_BYTES: usize = 16 * 1024 * 1024;

// Refuse oversized publications while serializing. A scoped graph can reach
// the topology count ceiling before its JSON representation fits on the wire.
struct RequestBuffer(Vec<u8>);

impl Write for RequestBuffer {
    fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
        if bytes.len() > MAX_WIRE_BYTES - self.0.len() {
            return Err(io::Error::other("Neo4j request exceeds wire limit"));
        }
        let needed = self.0.len() + bytes.len();
        if needed > self.0.capacity() {
            let capacity = (self.0.capacity() * 2).clamp(needed, MAX_WIRE_BYTES);
            self.0
                .try_reserve_exact(capacity - self.0.len())
                .map_err(io::Error::other)?;
        }
        self.0.extend_from_slice(bytes);
        Ok(bytes.len())
    }

    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

struct RequestBody(Option<Bytes>);

impl Body for RequestBody {
    type Data = Bytes;
    type Error = Infallible;

    fn poll_frame(
        mut self: Pin<&mut Self>,
        _: &mut Context<'_>,
    ) -> Poll<Option<Result<Frame<Self::Data>, Self::Error>>> {
        Poll::Ready(self.0.take().map(|bytes| Ok(Frame::data(bytes))))
    }

    fn is_end_stream(&self) -> bool {
        self.0.is_none()
    }

    fn size_hint(&self) -> SizeHint {
        SizeHint::with_exact(self.0.as_ref().map_or(0, |bytes| bytes.len() as u64))
    }
}

/// Authenticated Neo4j Query API HTTP/1.1 transport for a fixed endpoint.
///
/// Connections are reused on the caller's Tokio runtime. TLS uses only the
/// configured roots. Cleartext is available for a literal loopback address.
pub struct QueryApi {
    client: Client<HttpsConnector<HttpConnector>, RequestBody>,
    uri: Uri,
    authorization: HeaderValue,
    timeout: Duration,
}

impl QueryApi {
    /// Connect to the default Neo4j database on a fixed TLS authority
    /// (`host[:port]`) using the operator-provisioned trusted roots.
    pub fn tls(
        authority: &str,
        roots: rustls::RootCertStore,
        user: &str,
        password: &str,
        timeout: Duration,
    ) -> Result<Self, GraphError> {
        if roots.is_empty() {
            return Err(GraphError::Contract);
        }
        let authority = authority
            .parse::<hyper::http::uri::Authority>()
            .map_err(|_| GraphError::Contract)?;
        if authority.as_str().contains('@') {
            return Err(GraphError::Contract);
        }
        let uri = Uri::builder()
            .scheme("https")
            .authority(authority)
            .path_and_query("/db/neo4j/query/v2")
            .build()
            .map_err(|_| GraphError::Contract)?;
        let config = tls_config(roots)?;
        let connector = HttpsConnectorBuilder::new()
            .with_tls_config(config)
            .https_only()
            .enable_http1()
            .build();
        Self::build(connector, uri, user, password, timeout)
    }

    /// Connect to an isolated Neo4j instance with disposable loopback credentials.
    pub fn loopback(
        address: SocketAddr,
        user: &str,
        password: &str,
        timeout: Duration,
    ) -> Result<Self, GraphError> {
        if !address.ip().is_loopback() || address.port() == 0 {
            return Err(GraphError::Contract);
        }
        let uri = format!("http://{address}/db/neo4j/query/v2")
            .parse()
            .map_err(|_| GraphError::Contract)?;
        let config = tls_config(rustls::RootCertStore::empty())?;
        let connector = HttpsConnectorBuilder::new()
            .with_tls_config(config)
            .https_or_http()
            .enable_http1()
            .build();
        Self::build(connector, uri, user, password, timeout)
    }

    fn build(
        connector: HttpsConnector<HttpConnector>,
        uri: Uri,
        user: &str,
        password: &str,
        timeout: Duration,
    ) -> Result<Self, GraphError> {
        if user.is_empty()
            || user.contains(':')
            || password.is_empty()
            || user.chars().chain(password.chars()).any(char::is_control)
            || user.len().saturating_add(password.len()) > 4096
            || timeout.is_zero()
            || timeout > Duration::from_secs(300)
        {
            return Err(GraphError::Contract);
        }
        let mut authorization = HeaderValue::from_str(&format!(
            "Basic {}",
            STANDARD.encode(format!("{user}:{password}"))
        ))
        .map_err(|_| GraphError::Contract)?;
        authorization.set_sensitive(true);
        let client = Client::builder(TokioExecutor::new())
            .pool_timer(TokioTimer::new())
            .pool_idle_timeout(Duration::from_secs(30))
            .pool_max_idle_per_host(4)
            .retry_canceled_requests(false)
            .build(connector);
        Ok(Self {
            client,
            uri,
            authorization,
            timeout,
        })
    }

    pub(crate) async fn statement<T: DeserializeOwned>(
        &self,
        statement: &str,
        parameters: impl Serialize,
    ) -> Result<Vec<T>, GraphError> {
        tokio::time::timeout(self.timeout, self.exchange(statement, parameters))
            .await
            .map_err(|_| GraphError::Unavailable)?
    }

    async fn exchange<T: DeserializeOwned>(
        &self,
        statement: &str,
        parameters: impl Serialize,
    ) -> Result<Vec<T>, GraphError> {
        #[derive(Serialize)]
        struct Statement<'a, P> {
            statement: &'a str,
            parameters: P,
        }
        let mut encoded = RequestBuffer(Vec::with_capacity(256));
        serde_json::to_writer(
            &mut encoded,
            &Statement {
                statement,
                parameters,
            },
        )
        .map_err(|_| GraphError::Contract)?;
        let request = Request::post(self.uri.clone())
            .header(AUTHORIZATION, self.authorization.clone())
            .header(CONTENT_TYPE, "application/json")
            .header(ACCEPT, "application/json")
            .body(RequestBody(Some(Bytes::from(encoded.0))))
            .map_err(|_| GraphError::Contract)?;
        let response = self
            .client
            .request(request)
            .await
            .map_err(|_| GraphError::Unavailable)?;
        if response.status() != StatusCode::ACCEPTED {
            return Err(GraphError::Unavailable);
        }
        let mut body = response.into_body();
        if body
            .size_hint()
            .upper()
            .is_some_and(|upper| upper > MAX_WIRE_BYTES as u64)
        {
            return Err(GraphError::Unavailable);
        }
        let mut encoded = Vec::new();
        while let Some(frame) = std::future::poll_fn(|cx| Pin::new(&mut body).poll_frame(cx)).await
        {
            let frame = frame.map_err(|_| GraphError::Unavailable)?;
            if let Ok(bytes) = frame.into_data() {
                if bytes.len() > MAX_WIRE_BYTES - encoded.len() {
                    return Err(GraphError::Unavailable);
                }
                encoded.extend_from_slice(&bytes);
            }
        }
        #[derive(Deserialize)]
        struct Response<T> {
            data: Option<Data<T>>,
            #[serde(default)]
            errors: Vec<Value>,
        }
        #[derive(Deserialize)]
        struct Data<T> {
            values: Vec<T>,
        }
        let response: Response<T> =
            serde_json::from_slice(&encoded).map_err(|_| GraphError::Contract)?;
        if !response.errors.is_empty() {
            return Err(GraphError::Unavailable);
        }
        Ok(response.data.ok_or(GraphError::Contract)?.values)
    }
}

#[allow(
    deprecated,
    reason = "D-063 reviewed acquisition uses the ring-only TLS closure"
)]
fn tls_config(roots: rustls::RootCertStore) -> Result<rustls::ClientConfig, GraphError> {
    Ok(
        rustls::ClientConfig::builder_with_provider(
            rustls::crypto::ring::default_provider().into(),
        )
        .with_safe_default_protocol_versions()
        .map_err(|_| GraphError::Contract)?
        .with_root_certificates(roots)
        .with_no_client_auth(),
    )
}

#[cfg(test)]
mod tests {
    #![allow(clippy::expect_used)]

    use std::io::{BufRead, BufReader, Write};
    use std::net::TcpListener;
    use std::thread;

    use serde_json::json;

    use super::*;

    fn response(
        reply: &'static str,
        stall: Duration,
        deadline: Duration,
    ) -> Result<Vec<Vec<Value>>, GraphError> {
        let listener = TcpListener::bind(("127.0.0.1", 0)).expect("test listener");
        let query = QueryApi::loopback(
            listener.local_addr().expect("listener address"),
            "synthetic",
            "disposable",
            deadline,
        )
        .expect("Query API");
        let server = thread::spawn(move || {
            let (mut socket, _) = listener.accept().expect("client connection");
            socket
                .set_read_timeout(Some(Duration::from_secs(2)))
                .expect("server timeout");
            let mut reader = BufReader::new(&mut socket);
            let mut line = String::new();
            reader.read_line(&mut line).expect("request line");
            assert_eq!(line, "POST /db/neo4j/query/v2 HTTP/1.1\r\n");
            loop {
                line.clear();
                let count = reader.read_line(&mut line).expect("request header");
                assert_ne!(count, 0);
                if line == "\r\n" {
                    break;
                }
            }
            socket.write_all(reply.as_bytes()).expect("test response");
            thread::sleep(stall);
        });
        let runtime = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .expect("runtime");
        let result = runtime.block_on(query.statement("RETURN 1", json!({})));
        server.join().expect("test server");
        result
    }

    #[test]
    fn permits_exact_request_limit_and_rejects_overflow_before_appending() {
        let mut buffer = RequestBuffer(vec![0; MAX_WIRE_BYTES - 1]);
        assert!(buffer.write_all(&[1, 2]).is_err());
        assert_eq!(buffer.0.len(), MAX_WIRE_BYTES - 1);
        buffer.write_all(&[3]).expect("last byte");
        assert_eq!(buffer.0.last(), Some(&3));
        assert!(buffer.write_all(&[4]).is_err());
        assert_eq!(buffer.0.len(), MAX_WIRE_BYTES);
    }

    #[test]
    fn rejects_remote_cleartext_and_empty_tls_trust() {
        assert!(matches!(
            QueryApi::loopback(
                "192.0.2.1:7474".parse().expect("test address"),
                "synthetic",
                "disposable",
                Duration::from_secs(1)
            ),
            Err(GraphError::Contract)
        ));
        assert!(matches!(
            QueryApi::tls(
                "localhost:7473",
                rustls::RootCertStore::empty(),
                "synthetic",
                "disposable",
                Duration::from_secs(1)
            ),
            Err(GraphError::Contract)
        ));
    }

    #[test]
    fn refuses_redirect_and_oversized_reply() {
        for reply in [
            "HTTP/1.1 307 Temporary Redirect\r\nlocation: http://127.0.0.1:1/\r\ncontent-length: 0\r\n\r\n",
            "HTTP/1.1 202 Accepted\r\ncontent-length: 16777217\r\n\r\n",
        ] {
            assert_eq!(
                response(reply, Duration::ZERO, Duration::from_secs(2)),
                Err(GraphError::Unavailable)
            );
        }
    }

    #[test]
    fn rejects_invalid_rows_and_database_errors() {
        assert_eq!(
            response(
                "HTTP/1.1 202 Accepted\r\ncontent-length: 2\r\n\r\n{}",
                Duration::ZERO,
                Duration::from_secs(2)
            ),
            Err(GraphError::Contract)
        );
        assert_eq!(
            response(
                "HTTP/1.1 202 Accepted\r\ncontent-length: 15\r\n\r\n{\"errors\":[{}]}",
                Duration::ZERO,
                Duration::from_secs(2)
            ),
            Err(GraphError::Unavailable)
        );
    }

    #[test]
    fn deadline_covers_blocked_body() {
        assert_eq!(
            response(
                "HTTP/1.1 202 Accepted\r\ncontent-length: 25\r\n\r\n",
                Duration::from_millis(300),
                Duration::from_millis(100)
            ),
            Err(GraphError::Unavailable)
        );
    }
}
