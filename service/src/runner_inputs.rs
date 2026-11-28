//! Purpose-separated runner keys and an operator-owned command registry.

use std::collections::BTreeMap;
use std::fs;
use std::io::Read as _;
use std::os::unix::fs::MetadataExt as _;
use std::path::Path;

use writ_broker::keys::{
    key_at_use, KeyId, KeyPurpose, KeyStatus, KeysUnavailable, RunnerAttestationKey, RunnerKeyRing,
};
use writ_broker::runner::{CommandRegistry, RegisteredCommand};
use writ_broker::workflow::SourceUnavailable;
use writ_broker::writ_kernel::ids::{is_id, is_name};
use writ_broker::writ_kernel::json;

use crate::Service;

pub(super) struct RunnerKeys<'a>(pub(super) &'a Service);

impl RunnerKeyRing for RunnerKeys<'_> {
    fn runner_key(
        &self,
        text: &str,
    ) -> Result<KeyStatus<'_, RunnerAttestationKey>, KeysUnavailable> {
        // Attestations and evaluator entries use the legacy Kind::Id field.
        // The local key store uses a purpose-prefixed ID for the same label.
        let Some(id) = is_id(text)
            .then(|| format!("runner-attestation/{text}"))
            .and_then(|id| KeyId::parse(&id))
        else {
            return Ok(KeyStatus::Unknown);
        };
        let now = self.0.now().ok_or(KeysUnavailable)?;
        let status = key_at_use(
            &self.0.keys,
            self.0.ledger.as_ref(),
            KeyPurpose::RunnerAttestation,
            &id,
            now,
        )?;
        match status {
            KeyStatus::Active(material) => material
                .runner_attestation()
                .map(KeyStatus::Active)
                .ok_or(KeysUnavailable),
            KeyStatus::Unknown => Ok(KeyStatus::Unknown),
            KeyStatus::Revoked => Ok(KeyStatus::Revoked),
            KeyStatus::Expired => Ok(KeyStatus::Expired),
            KeyStatus::NotYetValid => Ok(KeyStatus::NotYetValid),
        }
    }
}

const REGISTRY: &str = "/etc/writ/runner-commands.json";
const MAX_BYTES: u64 = 1024 * 1024;
type Scope = (String, String, String);

pub(super) fn read_operator_file(path: &Path, max_bytes: u64) -> Option<Vec<u8>> {
    if !path.is_absolute() {
        return None;
    }
    for parent in path.ancestors().skip(1) {
        let meta = fs::symlink_metadata(parent).ok()?;
        if !meta.is_dir() || meta.uid() != 0 || meta.mode() & 0o022 != 0 {
            return None;
        }
    }
    let before = fs::symlink_metadata(path).ok()?;
    if !before.is_file()
        || before.uid() != 0
        || before.mode() & 0o022 != 0
        || before.nlink() != 1
        || before.len() > max_bytes
    {
        return None;
    }
    let mut bytes = Vec::new();
    let file = fs::File::open(path).ok()?;
    let opened = file.metadata().ok()?;
    if (opened.dev(), opened.ino()) != (before.dev(), before.ino()) {
        return None;
    }
    file.take(max_bytes + 1).read_to_end(&mut bytes).ok()?;
    if bytes.len() as u64 != before.len() {
        return None;
    }
    Some(bytes)
}

pub(super) struct OperatorCommands(BTreeMap<Scope, RegisteredCommand>);

impl OperatorCommands {
    pub(super) fn load() -> Option<Self> {
        Self::parse(&read_operator_file(Path::new(REGISTRY), MAX_BYTES)?)
    }

    fn parse(bytes: &[u8]) -> Option<Self> {
        let document = json::parse(bytes).ok()?;
        if document.as_obj()?.len() != 2
            || document.get("contract")?.as_str()? != "writ-runner-commands/1"
        {
            return None;
        }
        let mut commands = BTreeMap::new();
        for row in document.get("commands")?.as_arr()? {
            if row.as_obj()?.len() != 6 || commands.len() == 128 {
                return None;
            }
            let text = |key| row.get(key)?.as_str();
            let (tenant, project, command) =
                (text("tenant_id")?, text("project_id")?, text("command_id")?);
            if !is_id(tenant) || !is_id(project) || !is_name(command) {
                return None;
            }
            let program = text("program")?;
            if program.is_empty() || program.len() > 65536 || program.contains('\0') {
                return None;
            }
            let args = row.get("args")?.as_arr()?;
            let env = row.get("env")?.as_arr()?;
            if args.len() > 32 || env.len() > 32 {
                return None;
            }
            let args = args
                .iter()
                .map(|value| {
                    let arg = value.as_str()?;
                    (arg.len() <= 1024 && !arg.contains('\0')).then(|| arg.to_owned())
                })
                .collect::<Option<Vec<_>>>()?;
            let env = env
                .iter()
                .map(|value| {
                    let [name, text] = value.as_arr()? else {
                        return None;
                    };
                    let (name, text) = (name.as_str()?, text.as_str()?);
                    (name.len() <= 128 && text.len() <= 1024 && !text.contains('\0'))
                        .then(|| (name.to_owned(), text.to_owned()))
                })
                .collect::<Option<Vec<_>>>()?;
            let registered = RegisteredCommand {
                command_id: command.to_owned(),
                program: program.as_bytes().to_vec(),
                args,
                env,
            };
            registered.digest()?;
            if commands
                .insert(
                    (tenant.to_owned(), project.to_owned(), command.to_owned()),
                    registered,
                )
                .is_some()
            {
                return None;
            }
        }
        Some(Self(commands))
    }
}

impl CommandRegistry for OperatorCommands {
    fn command(
        &self,
        tenant_id: &str,
        project_id: &str,
        command_id: &str,
    ) -> Result<Option<RegisteredCommand>, SourceUnavailable> {
        Ok(self
            .0
            .get(&(
                tenant_id.to_owned(),
                project_id.to_owned(),
                command_id.to_owned(),
            ))
            .cloned())
    }
}

#[cfg(test)]
#[allow(clippy::expect_used)]
mod tests {
    use super::{CommandRegistry, OperatorCommands};

    #[test]
    fn rejects_untrusted_members_and_duplicate_scope() {
        let malformed = br#"{"contract":"writ-runner-commands/1","commands":[],"fallback":true}"#;
        assert!(OperatorCommands::parse(malformed).is_none());
        let row = r#"{"tenant_id":"acme","project_id":"web","command_id":"canary","program":"exit 0","args":[],"env":[]}"#;
        let single = format!(r#"{{"contract":"writ-runner-commands/1","commands":[{row}]}}"#);
        let registry = OperatorCommands::parse(single.as_bytes()).expect("operator record");
        assert!(registry
            .command("acme", "web", "canary")
            .expect("lookup")
            .is_some());
        assert!(registry
            .command("other", "web", "canary")
            .expect("lookup")
            .is_none());
        let duplicate =
            format!(r#"{{"contract":"writ-runner-commands/1","commands":[{row},{row}]}}"#);
        assert!(OperatorCommands::parse(duplicate.as_bytes()).is_none());
    }
}
