//! Non-secret installation settings for HTTPS inference.

use std::{
    collections::HashSet,
    io::Read,
    net::SocketAddr,
    path::{Path, PathBuf},
};

use writ_kernel::json::{Map, Value};
use writ_model_contract::{Capability, Residency};

use super::{valid_address, valid_hostname, Endpoint, InputCounter, Provider};
use crate::{
    config::{array, identifier, object, parse_capabilities, read_document},
    ConfigError,
};

/// Credentials and the model-specific counter supplied by the trusted launcher.
pub struct ProviderBindings<'a> {
    pub bearer: &'a str,
    pub input_counter: &'a dyn InputCounter,
}

/// Settings opened by the trusted launcher. The caller supplies the routing
/// policy separately. A configured provider is only a candidate route.
pub struct Installation {
    curl: PathBuf,
    providers: Vec<ProviderSettings>,
}

struct ProviderSettings {
    id: String,
    model: String,
    capabilities: Vec<Capability>,
    residency: Residency,
    hostname: String,
    address: SocketAddr,
    ca_bundle: Option<PathBuf>,
}

impl Installation {
    pub fn load(source: impl Read) -> Result<Self, ConfigError> {
        let document = read_document(source)?;
        let settings = object(&document, &["version", "curl", "providers"])?;
        if settings.get("version").and_then(Value::as_int) != Some(1) {
            return Err(ConfigError::Schema);
        }
        let curl = path(settings.get("curl"))?;
        let mut ids = HashSet::new();
        let providers = array(settings, "providers")?
            .iter()
            .map(|entry| {
                let entry = object(
                    entry,
                    &[
                        "id",
                        "model",
                        "capabilities",
                        "residency",
                        "hostname",
                        "address",
                        "ca_bundle",
                    ],
                )?;
                let provider = parse_provider(entry)?;
                if !ids.insert(provider.id.clone()) {
                    return Err(ConfigError::Schema);
                }
                Ok(provider)
            })
            .collect::<Result<_, _>>()?;
        Ok(Self { curl, providers })
    }

    pub fn curl(&self) -> &Path {
        &self.curl
    }

    /// Resolve each exact provider and model binding before exposing runtime
    /// routes. The settings cannot embed bearer credentials or counters.
    pub fn bind<'a>(
        &'a self,
        mut binding: impl FnMut(&str, &str) -> Option<ProviderBindings<'a>>,
    ) -> Result<Vec<Provider<'a>>, ConfigError> {
        self.providers
            .iter()
            .map(|settings| {
                let bindings =
                    binding(&settings.id, &settings.model).ok_or(ConfigError::UnknownProvider)?;
                let provider = Provider {
                    id: &settings.id,
                    model: &settings.model,
                    capabilities: &settings.capabilities,
                    residency: settings.residency,
                    endpoint: Endpoint {
                        hostname: &settings.hostname,
                        address: settings.address,
                        ca_bundle: settings.ca_bundle.as_deref(),
                    },
                    bearer: bindings.bearer,
                    input_counter: bindings.input_counter,
                };
                provider.url().ok_or(ConfigError::Schema)?;
                Ok(provider)
            })
            .collect()
    }
}

fn parse_provider(entry: &Map) -> Result<ProviderSettings, ConfigError> {
    let residency = match entry.get("residency").and_then(Value::as_str) {
        Some("hosted_eu") => Residency::HostedEu,
        _ => return Err(ConfigError::Schema),
    };
    let hostname = entry
        .get("hostname")
        .and_then(Value::as_str)
        .filter(|hostname| valid_hostname(hostname))
        .ok_or(ConfigError::Schema)?;
    let address = entry
        .get("address")
        .and_then(Value::as_str)
        .and_then(|address| address.parse::<SocketAddr>().ok())
        .filter(|address| valid_address(*address))
        .ok_or(ConfigError::Schema)?;
    let ca_bundle = match entry.get("ca_bundle") {
        Some(Value::Null) => None,
        value => Some(path(value)?),
    };
    Ok(ProviderSettings {
        id: identifier(entry.get("id"))?,
        model: identifier(entry.get("model"))?,
        capabilities: parse_capabilities(array(entry, "capabilities")?)?,
        residency,
        hostname: hostname.into(),
        address,
        ca_bundle,
    })
}

fn path(value: Option<&Value>) -> Result<PathBuf, ConfigError> {
    value
        .and_then(Value::as_str)
        .filter(|value| {
            value.strip_prefix('/').is_some_and(|path| {
                path.split('/').all(|part| {
                    !matches!(part, "" | "." | "..") && !part.chars().any(char::is_control)
                })
            })
        })
        .map(PathBuf::from)
        .ok_or(ConfigError::Schema)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_ambiguous_or_non_installation_settings() {
        let settings = r#"{"version":1,"curl":"/opt/writ/curl","providers":[
            {"id":"one","model":"fixture","capabilities":["text"],"residency":"hosted_eu",
             "hostname":"model.example","address":"127.0.0.1:443","ca_bundle":null},
            {"id":"two","model":"fixture","capabilities":["text"],"residency":"hosted_eu",
             "hostname":"other.example","address":"[::1]:8443","ca_bundle":"/opt/writ/ca.pem"}]}"#;
        assert!(Installation::load(settings.as_bytes()).is_ok());
        for (old, new) in [
            ("\"version\":1", "\"version\":1,\"version\":1"),
            ("\"version\":1", "\"version\":2"),
            ("\"id\":\"two\"", "\"id\":\"one\""),
            (
                "\"model\":\"fixture\"",
                "\"model\":\"fixture\",\"bearer\":\"ignored\"",
            ),
            ("\"text\"", "\"text\",\"text\""),
            ("hosted_eu", "local"),
            ("model.example", "https://model.example"),
            ("[::1]:8443", "[::1]:0"),
            ("[::1]:8443", "[fe80::1%1]:8443"),
            ("/opt/writ/curl", "curl"),
            ("/opt/writ/ca.pem", "/opt/writ/../ca.pem"),
        ] {
            let invalid = settings.replace(old, new);
            assert_eq!(
                Installation::load(invalid.as_bytes()).err(),
                Some(ConfigError::Schema),
                "{new}",
            );
        }
    }
}
