use std::{collections::HashSet, io::Read, path::Path};

use writ_agent_runner_stub::{eligible_routes, Route, RoutingFailure};
use writ_kernel::json::{self, Map, Value};
use writ_model_contract::{Capability, Egress, Residency, RoutingPolicy, Scope};

const MAX_CONFIG_BYTES: usize = 64 * 1024;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ConfigError {
    Read,
    Size,
    Schema,
    UnknownProvider,
    InputReferences,
}

pub struct Config {
    providers: Vec<LocalProvider>,
    policies: Vec<Policy>,
    pub(crate) meter: LocalPeer,
    meter_namespace: Option<String>,
}

pub struct LocalProvider {
    pub(crate) id: String,
    pub(crate) model: String,
    pub(crate) peer: LocalPeer,
    capabilities: Vec<Capability>,
}

pub(crate) struct LocalPeer {
    pub(crate) socket: String,
    pub(crate) uid: u32,
}

struct Policy {
    tenant: String,
    project: String,
    providers: Vec<String>,
}

impl Config {
    /// Read from an installation-owned source supplied by the launcher.
    /// This method accepts no request-supplied provider options or credentials.
    pub fn load(source: impl Read) -> Result<Self, ConfigError> {
        let document = read_document(source)?;
        let version = document
            .as_obj()
            .and_then(|config| config.get("version"))
            .and_then(Value::as_int);
        let config = object(&document, &["version", "providers", "policies", "meter"])?;
        let meter_value = config.get("meter").ok_or(ConfigError::Schema)?;
        let (meter, meter_namespace) = match version {
            Some(1) => (
                parse_peer(object(meter_value, &["socket", "peer_uid"])?)?,
                None,
            ),
            Some(2) => {
                let fields = object(meter_value, &["socket", "peer_uid", "namespace"])?;
                (
                    parse_peer(fields)?,
                    Some(identifier(fields.get("namespace"))?),
                )
            }
            _ => return Err(ConfigError::Schema),
        };
        let providers = array(config, "providers")?
            .iter()
            .map(parse_provider)
            .collect::<Result<Vec<_>, _>>()?;
        let policies = array(config, "policies")?
            .iter()
            .map(parse_policy)
            .collect::<Result<Vec<_>, _>>()?;
        let mut provider_ids = HashSet::new();
        if providers.iter().any(|provider| {
            !provider_ids.insert(provider.id.as_str())
                || provider.peer.socket == meter.socket
                || provider.peer.uid == meter.uid
        }) {
            return Err(ConfigError::Schema);
        }
        let mut scopes = HashSet::new();
        for policy in &policies {
            if !scopes.insert((policy.tenant.as_str(), policy.project.as_str())) {
                return Err(ConfigError::Schema);
            }
            if policy
                .providers
                .iter()
                .any(|provider| !provider_ids.contains(provider.as_str()))
            {
                return Err(ConfigError::UnknownProvider);
            }
        }
        Ok(Self {
            providers,
            policies,
            meter,
            meter_namespace,
        })
    }

    /// Installation-assigned identity of the durable meter ledger.
    pub fn meter_namespace(&self) -> Option<&str> {
        self.meter_namespace.as_deref()
    }

    pub fn eligible(
        &self,
        scope: Scope<'_>,
        capability: Capability,
    ) -> Result<Vec<&LocalProvider>, RoutingFailure> {
        let policy = self
            .policies
            .iter()
            .find(|policy| policy.tenant == scope.tenant && policy.project == scope.project)
            .ok_or(RoutingFailure::PolicyUnavailable)?;
        let provider_ids: Vec<_> = policy.providers.iter().map(String::as_str).collect();
        let policies = [RoutingPolicy {
            scope,
            allowed_providers: &provider_ids,
            allowed_residencies: &[Residency::Local],
            approved_endpoints: &[],
        }];
        eligible_routes(&policies, &self.providers, scope, capability, |provider| {
            Route {
                id: &provider.id,
                residency: Residency::Local,
                egress: Egress::None,
                capabilities: &provider.capabilities,
            }
        })
        .map(Iterator::collect)
    }
}

impl LocalProvider {
    pub fn id(&self) -> &str {
        &self.id
    }

    pub fn model(&self) -> &str {
        &self.model
    }

    pub fn socket(&self) -> &Path {
        Path::new(&self.peer.socket)
    }

    pub fn peer_uid(&self) -> u32 {
        self.peer.uid
    }
}

fn parse_provider(value: &Value) -> Result<LocalProvider, ConfigError> {
    let provider = object(
        value,
        &["id", "model", "socket", "peer_uid", "capabilities"],
    )?;
    Ok(LocalProvider {
        id: identifier(provider.get("id"))?,
        model: identifier(provider.get("model"))?,
        peer: parse_peer(provider)?,
        capabilities: parse_capabilities(array(provider, "capabilities")?)?,
    })
}

pub(crate) fn read_document(source: impl Read) -> Result<Value, ConfigError> {
    let mut bytes = Vec::new();
    source
        .take((MAX_CONFIG_BYTES + 1) as u64)
        .read_to_end(&mut bytes)
        .map_err(|_| ConfigError::Read)?;
    if bytes.len() > MAX_CONFIG_BYTES {
        return Err(ConfigError::Size);
    }
    json::parse(&bytes).map_err(|_| ConfigError::Schema)
}

pub(crate) fn parse_capability(value: &Value) -> Result<Capability, ConfigError> {
    match value.as_str() {
        Some("text") => Ok(Capability::Text),
        Some("structured_tools") => Ok(Capability::StructuredTools),
        _ => Err(ConfigError::Schema),
    }
}

pub(crate) fn parse_capabilities(values: &[Value]) -> Result<Vec<Capability>, ConfigError> {
    let mut capabilities = Vec::new();
    for value in values {
        let capability = parse_capability(value)?;
        if capabilities.contains(&capability) {
            return Err(ConfigError::Schema);
        }
        capabilities.push(capability);
    }
    if capabilities.is_empty() {
        return Err(ConfigError::Schema);
    }
    Ok(capabilities)
}

fn parse_peer(value: &Map) -> Result<LocalPeer, ConfigError> {
    let socket = value
        .get("socket")
        .and_then(Value::as_str)
        .filter(|socket| {
            socket.len() < 108
                && socket.is_ascii()
                && socket.strip_prefix('/').is_some_and(|path| {
                    path.split('/').all(|segment| {
                        !matches!(segment, "" | "." | "..")
                            && segment
                                .bytes()
                                .all(|byte| byte.is_ascii_alphanumeric() || b"-_.".contains(&byte))
                    })
                })
        })
        .ok_or(ConfigError::Schema)?;
    let peer_uid = value
        .get("peer_uid")
        .and_then(Value::as_int)
        .and_then(|value| u32::try_from(value).ok())
        .filter(|uid| *uid != u32::MAX)
        .ok_or(ConfigError::Schema)?;
    Ok(LocalPeer {
        socket: socket.to_owned(),
        uid: peer_uid,
    })
}

fn parse_policy(value: &Value) -> Result<Policy, ConfigError> {
    let policy = object(value, &["tenant", "project", "providers"])?;
    let providers = array(policy, "providers")?
        .iter()
        .map(|provider| identifier(Some(provider)))
        .collect::<Result<Vec<_>, _>>()?;
    if providers.iter().collect::<HashSet<_>>().len() != providers.len() {
        return Err(ConfigError::Schema);
    }
    Ok(Policy {
        tenant: identifier(policy.get("tenant"))?,
        project: identifier(policy.get("project"))?,
        providers,
    })
}

pub(crate) fn identifier(value: Option<&Value>) -> Result<String, ConfigError> {
    value
        .and_then(Value::as_str)
        .filter(|value| valid_identifier(value))
        .map(str::to_owned)
        .ok_or(ConfigError::Schema)
}

pub(crate) fn valid_identifier(value: &str) -> bool {
    (1..=128).contains(&value.len())
        && value
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || b"_-.:".contains(&byte))
}

pub(crate) fn object<'a>(value: &'a Value, fields: &[&str]) -> Result<&'a Map, ConfigError> {
    value
        .as_obj()
        .filter(|map| {
            map.len() == fields.len() && fields.iter().all(|field| map.contains_key(*field))
        })
        .ok_or(ConfigError::Schema)
}

pub(crate) fn array<'a>(map: &'a Map, key: &str) -> Result<&'a [Value], ConfigError> {
    map.get(key)
        .and_then(Value::as_arr)
        .ok_or(ConfigError::Schema)
}

#[cfg(test)]
mod tests {
    use super::*;

    const CONFIG: &str = r#"{
        "version": 1,
        "providers": [
            {"id":"first","model":"vendor:model","socket":"/run/writ/first.sock",
             "peer_uid":1001,"capabilities":["text"]},
            {"id":"second","model":"model-2","socket":"/run/writ/second.sock",
             "peer_uid":1002,"capabilities":["text","structured_tools"]}
        ],
        "policies": [
            {"tenant":"org","project":"project","providers":["second","first"]},
            {"tenant":"other","project":"project","providers":[]}
        ],
        "meter":{"socket":"/run/writ/meter.sock","peer_uid":1003}
    }"#;

    #[test]
    fn selects_capable_providers_in_installation_order_for_exact_scope() {
        let config = Config::load(CONFIG.as_bytes()).unwrap();
        let scope = Scope {
            tenant: "org",
            project: "project",
        };
        let ids = |scope, capability| {
            config.eligible(scope, capability).map(|providers| {
                providers
                    .into_iter()
                    .map(LocalProvider::id)
                    .collect::<Vec<_>>()
            })
        };
        assert_eq!(ids(scope, Capability::Text), Ok(vec!["first", "second"]));
        assert_eq!(ids(scope, Capability::StructuredTools), Ok(vec!["second"]));
        assert_eq!(
            ids(
                Scope {
                    tenant: "other",
                    ..scope
                },
                Capability::Text
            ),
            Ok(vec![])
        );
        assert_eq!(
            ids(
                Scope {
                    project: "unknown",
                    ..scope
                },
                Capability::Text
            ),
            Err(RoutingFailure::PolicyUnavailable)
        );
    }

    #[test]
    fn refuses_settings_that_could_ambiguously_select_a_peer_or_scope() {
        for (old, new, error) in [
            (
                "\"version\": 1",
                "\"version\": 1, \"version\": 1",
                ConfigError::Schema,
            ),
            ("\"version\": 1", "\"version\": 2", ConfigError::Schema),
            (
                "/run/writ/first.sock",
                "https://provider.example",
                ConfigError::Schema,
            ),
            (
                "/run/writ/first.sock",
                "/run/../first.sock",
                ConfigError::Schema,
            ),
            (
                "\"peer_uid\":1003",
                "\"peer_uid\":1002",
                ConfigError::Schema,
            ),
            (
                "/run/writ/meter.sock",
                "/run/writ/first.sock",
                ConfigError::Schema,
            ),
            ("\"id\":\"second\"", "\"id\":\"first\"", ConfigError::Schema),
            (
                "\"tenant\":\"other\"",
                "\"tenant\":\"org\"",
                ConfigError::Schema,
            ),
            (
                "[\"second\",\"first\"]",
                "[\"first\",\"first\"]",
                ConfigError::Schema,
            ),
            (
                "[\"second\",\"first\"]",
                "[\"missing\"]",
                ConfigError::UnknownProvider,
            ),
        ] {
            let modified = CONFIG.replace(old, new);
            assert_eq!(
                Config::load(modified.as_bytes()).err(),
                Some(error),
                "{new}"
            );
        }
        let oversized = vec![b' '; MAX_CONFIG_BYTES + 1];
        assert_eq!(
            Config::load(oversized.as_slice()).err(),
            Some(ConfigError::Size)
        );
    }
}
