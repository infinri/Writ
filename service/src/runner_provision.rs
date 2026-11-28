//! Offline provisioning for a new runner-enabled service installation.

use std::collections::BTreeSet;
use std::path::Path;

use writ_broker::contracts::RegistryEntry;
use writ_broker::execute::{Broker, PermitKeys};
use writ_broker::keys::{KeyStatus, RunnerKeyRing};
use writ_broker::runner::CommandRegistry;
use writ_broker::workflow::{
    AdminOperation, AdminPresentation, AdminRefusal, AdminRequest, AuthorizedOperator,
    WorkflowAuthority, WorkflowKey,
};
use writ_broker::writ_kernel::contracts::AcceptanceRequirements;
use writ_broker::writ_kernel::ids::{is_id, is_name};
use writ_broker::writ_kernel::json::{self, Value};
use writ_hostsys::deployment::VerifiedDeployment;

use crate::config::ServiceConfig;
use crate::runner_daemon::{RunnerOnly, Settings};
use crate::runner_inputs::{read_operator_file, OperatorCommands, RunnerKeys};
use crate::{Service, StartError};

struct Provision {
    workflow: WorkflowKey,
    task_id: String,
    state: String,
    files: Vec<(String, String)>,
    requirements: Value,
    evaluators: Vec<Value>,
    manifest_digest: String,
}

impl Provision {
    fn load(config: &ServiceConfig, path: &Path) -> Option<Self> {
        let bytes = read_operator_file(path, 1024 * 1024)?;
        Self::parse(config, &json::parse(&bytes).ok()?)
    }

    fn parse(config: &ServiceConfig, manifest: &Value) -> Option<Self> {
        if manifest.as_obj()?.len() != 8
            || manifest.get("contract")?.as_str()? != "writ-runner-provision/1"
        {
            return None;
        }
        let text = |field| manifest.get(field)?.as_str();
        let (tenant, project) = (text("tenant_id")?, text("project_id")?);
        if !config
            .host_bindings
            .iter()
            .any(|b| b.tenant_id == tenant && b.project_id == project)
        {
            return None;
        }
        let target = manifest.get("workflow")?;
        let workflow_id = target.get("id")?.as_str()?;
        let task_id = target.get("task_id")?.as_str()?;
        let state = target.get("initial_state")?.as_str()?;
        if target.as_obj()?.len() != 3
            || !is_name(workflow_id)
            || !is_id(task_id)
            || !is_name(state)
        {
            return None;
        }
        let requirements = manifest.get("requirements")?;
        AcceptanceRequirements::from_value(requirements).ok()?;
        let evaluators = manifest.get("evaluators")?.as_arr()?;
        if evaluators.is_empty() || evaluators.len() > 16 {
            return None;
        }
        let mut evaluator_ids = BTreeSet::new();
        for entry in evaluators {
            RegistryEntry::validate(entry).ok()?;
            let scope = entry.get("scope")?;
            if scope.get("tenant_id")?.as_str()? != tenant
                || scope.get("project_id")?.as_str()? != project
                || entry.get("status")?.as_str()? != "active"
                || entry.get("class")?.as_str()? != "mechanical"
                || !evaluator_ids.insert(entry.get("evaluator_id")?.as_str()?)
            {
                return None;
            }
        }
        let files = manifest.get("snapshot")?.as_obj()?;
        if files.is_empty() || files.len() > 32 || manifest.get("initial_revision")?.as_int()? != 0
        {
            return None;
        }
        Some(Self {
            workflow: WorkflowKey {
                tenant_id: tenant.into(),
                project_id: project.into(),
                workflow_id: workflow_id.into(),
            },
            task_id: task_id.into(),
            state: state.into(),
            files: files
                .iter()
                .map(|(path, content)| Some((path.clone(), content.as_str()?.into())))
                .collect::<Option<_>>()?,
            requirements: requirements.clone(),
            evaluators: evaluators.to_vec(),
            manifest_digest: json::digest(manifest).ok()?.to_string(),
        })
    }
}

const CHANNEL: &str = "protected-runner-provision";
const OPERATOR: &str = "uid:0";

struct RootManifest<'a> {
    scope: &'a WorkflowKey,
    digest: &'a str,
}

impl WorkflowAuthority for RootManifest<'_> {
    fn authorize(
        &self,
        presentation: &AdminPresentation<'_>,
        operation: AdminOperation,
        tenant_id: &str,
        project_id: &str,
    ) -> Result<AuthorizedOperator, AdminRefusal> {
        if presentation.operator != OPERATOR || presentation.channel != CHANNEL {
            return Err(AdminRefusal::Unauthenticated);
        }
        if tenant_id != self.scope.tenant_id
            || project_id != self.scope.project_id
            || !matches!(
                operation,
                AdminOperation::CreateWorkflow
                    | AdminOperation::ActivateAcceptancePolicy
                    | AdminOperation::RegisterEvaluator
            )
        {
            return Err(AdminRefusal::Unauthorized);
        }
        Ok(AuthorizedOperator {
            id: OPERATOR.into(),
            issuer: "local-filesystem-owner".into(),
            channel: CHANNEL.into(),
            evidence_ref: self.digest.into(),
        })
    }
}

pub(super) fn initialize(config: ServiceConfig, path: &Path) -> Result<(), StartError> {
    let settings = config
        .runner
        .as_ref()
        .and_then(|path| Settings::load(&config, path))
        .ok_or(StartError::RunnerConfig)?;
    let provision = Provision::load(&config, path).ok_or(StartError::RunnerProvision)?;
    let commands = OperatorCommands::load().ok_or(StartError::RunnerConfig)?;
    let key = &provision.workflow;
    for entry in &provision.evaluators {
        let valid_command = (|| {
            let command = entry.get("command")?;
            let id = command.get("command_id")?.as_str()?;
            let digest = command.get("command_digest")?.as_str()?;
            let registered = commands
                .command(&key.tenant_id, &key.project_id, id)
                .ok()??;
            Some(registered.digest().as_deref() == Some(digest))
        })();
        if valid_command != Some(true) {
            return Err(StartError::RunnerProvision);
        }
    }
    let proof = config
        .deployment
        .as_ref()
        .ok_or(StartError::RunnerReadiness)?;
    VerifiedDeployment::issue(proof.clone()).map_err(StartError::Deployment)?;

    Service::initialize(&config)?;
    let service = Service::open(config)?;
    let keys = RunnerKeys(&service);
    for entry in &provision.evaluators {
        let id = entry
            .get("attestation")
            .and_then(|attestation| attestation.get("key_id"))
            .and_then(Value::as_str)
            .ok_or(StartError::RunnerProvision)?;
        if !matches!(keys.runner_key(id), Ok(KeyStatus::Active(_))) {
            return Err(StartError::RunnerProvision);
        }
    }

    let snapshot_error = |_| StartError::RunnerProvision;
    let mut snapshot = service
        .snapshots
        .begin(&key.tenant_id, &key.project_id)
        .map_err(snapshot_error)?;
    for (path, content) in &provision.files {
        snapshot
            .file(path, content.len() as u64)
            .map_err(snapshot_error)?;
        if !content.is_empty() {
            snapshot.data(content.as_bytes()).map_err(snapshot_error)?;
        }
    }
    let artifact = snapshot.commit(None).map_err(snapshot_error)?;

    let broker = Broker::with_permit_keys(
        &settings.policy,
        service.clock.as_ref(),
        service.ledger.as_ref(),
        &RunnerOnly,
        PermitKeys::Keyed {
            source: &service.keys,
            revocations: service.ledger.as_ref(),
        },
    );
    let authority = RootManifest {
        scope: key,
        digest: &provision.manifest_digest,
    };
    let presentation = AdminPresentation {
        channel: CHANNEL,
        operator: OPERATOR,
        credential: &[],
    };
    let install = |request| {
        broker
            .administer(
                &authority,
                &presentation,
                service.snapshots.as_ref(),
                request,
            )
            .map_err(StartError::RunnerProvisionRefused)
    };
    install(AdminRequest::ActivateAcceptancePolicy {
        tenant_id: key.tenant_id.clone(),
        project_id: key.project_id.clone(),
        requirements: provision.requirements,
        effect_prerequisites: vec![(
            writ_broker::runner::RUNNER_EFFECT_KIND.into(),
            vec![provision.state.clone()],
        )],
    })?;
    for entry in provision.evaluators {
        install(AdminRequest::RegisterEvaluator { entry })?;
    }
    install(AdminRequest::CreateWorkflow {
        key: key.clone(),
        task_id: provision.task_id,
        initial_state: provision.state,
        artifact_snapshot_id: artifact.snapshot_id,
        artifact_digest: artifact.manifest_digest,
    })
}

#[cfg(test)]
#[allow(clippy::expect_used)]
mod tests {
    use super::*;

    #[test]
    fn revision_zero_manifest_requires_all_eight_fields() {
        let config = ServiceConfig::parse(
            br#"{
                "contract":"writ-service-config/1",
                "service":{"uid":990,"gid":990},
                "identities":{"agent_uids":[1001],"desktop_uids":[1000],"job_uid":992},
                "ledger":"/var/lib/writ/ledger/ledger.db",
                "snapshots":"/var/lib/writ/stores/snapshots.db",
                "keys":{"dir":"/var/lib/writ/keys"},
                "sockets":{"host":"/run/writ/host.sock","admin":"/run/writ/admin.sock"},
                "host_bindings":[{"uid":1001,"tenant_id":"t1","project_id":"p1",
                  "principal_id":"agent:writ-agent","roles":["agent"],
                  "adapter_id":"writ-host-adapter:cli","ingress_key_id":"ingress/k1"}]
            }"#,
        )
        .expect("valid host binding");
        let entry = include_str!(
            "../../docs/contracts/proposed/examples/evaluator-registry-entry.valid.json"
        );
        let text = format!(
            r#"{{
              "contract":"writ-runner-provision/1",
              "tenant_id":"t1","project_id":"p1",
              "workflow":{{"id":"wf","task_id":"task-1","initial_state":"verifying"}},
              "requirements":{{
                "acceptance_policy_id":"accept-code-review",
                "acceptance_policy_version":"3",
                "acceptance_policy_bundle_sha":"sha256:{}",
                "criteria":[{{"criterion_id":"build","required_class":"mechanical"}}]
              }},
              "evaluators":[{entry}],
              "snapshot":{{"README":"qualification"}},
              "initial_revision":0
            }}"#,
            "a".repeat(64)
        );
        let manifest = json::parse(text.as_bytes()).expect("valid manifest JSON");
        let provision = Provision::parse(&config, &manifest).expect("valid revision-zero manifest");
        assert_eq!(provision.workflow.project_id, "p1");
        assert_eq!(provision.files, [("README".into(), "qualification".into())]);

        let mut fields = manifest.as_obj().expect("manifest object").clone();
        fields.remove("initial_revision");
        assert!(Provision::parse(&config, &Value::Obj(fields.clone())).is_none());
        fields.insert("initial_revision".into(), Value::Int(1));
        assert!(Provision::parse(&config, &Value::Obj(fields.clone())).is_none());
        fields.insert("initial_revision".into(), Value::Int(0));
        fields.insert("other".into(), Value::Int(1));
        assert!(Provision::parse(&config, &Value::Obj(fields)).is_none());
    }

    #[test]
    fn provisioning_authority_is_bound_to_the_manifest_scope_and_operations() {
        let scope = WorkflowKey {
            tenant_id: "tenant".into(),
            project_id: "project".into(),
            workflow_id: "workflow".into(),
        };
        let authority = RootManifest {
            scope: &scope,
            digest: "manifest-digest",
        };
        let mut presentation = AdminPresentation {
            operator: OPERATOR,
            channel: CHANNEL,
            credential: &[],
        };
        let authorize =
            |p: &_, operation, project| authority.authorize(p, operation, "tenant", project);
        let success = authorize(&presentation, AdminOperation::CreateWorkflow, "project");
        assert_eq!(
            success.map(|operator| operator.evidence_ref).as_deref(),
            Ok("manifest-digest")
        );
        assert_eq!(
            authorize(&presentation, AdminOperation::CreateWorkflow, "other"),
            Err(AdminRefusal::Unauthorized),
        );
        assert_eq!(
            authorize(&presentation, AdminOperation::RevokeEvaluator, "project"),
            Err(AdminRefusal::Unauthorized),
        );
        presentation.channel = "host.sock";
        assert_eq!(
            authorize(&presentation, AdminOperation::CreateWorkflow, "project"),
            Err(AdminRefusal::Unauthenticated),
        );
    }
}
