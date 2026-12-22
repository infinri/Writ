//! Existing scoped registry for local draft authoring; signed lifecycle commits stay with the admitted publisher.
use std::{
    env,
    path::PathBuf,
    time::{SystemTime, UNIX_EPOCH},
};
use writ_kernel::{
    json::{Map, Value},
    time::Timestamp,
};
use writ_policy_management_lab::{
    contract_registry::ContractRegistry,
    contracts::{
        ContractAuthority, ContractBoundary, ContractCall, ContractOperation, ContractValidator,
        CurrentContractApproval, ReleaseContracts,
    },
    Error, Result,
};

struct AuthoringClock;
impl ContractAuthority for AuthoringClock {
    fn now(&self) -> Result<Timestamp> {
        let elapsed = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_err(|_| Error::Unavailable)?;
        Ok(Timestamp::parse_strict("1970-01-01T00:00:00Z")
            .ok_or(Error::Unavailable)?
            .plus_seconds(
                elapsed
                    .as_secs()
                    .try_into()
                    .map_err(|_| Error::Unavailable)?,
            ))
    }
    fn verify(
        &self,
        _intent: &Value,
        _presentation: &str,
    ) -> Result<Box<dyn CurrentContractApproval + '_>> {
        Err(Error::Unavailable)
    }
}

pub struct LocalContracts;
impl ContractBoundary for LocalContracts {
    fn execute(
        &self,
        call: &ContractCall<'_>,
        operation: ContractOperation,
        fields: Map,
    ) -> Result<Value> {
        let validator = || {
            env::var_os("WRIT_CONTRACT_PYTHON")
                .map(PathBuf::from)
                .map(ContractValidator::new)
                .transpose()
        };
        let Some(configured) = env::var_os("WRIT_CUSTOM_CONTRACT_DB") else {
            return match operation {
                ContractOperation::Browse
                | ContractOperation::Inspect
                | ContractOperation::ValidateSchema
                | ContractOperation::ValidateExample => ReleaseContracts {
                    validator: validator()?,
                }
                .execute(call, operation, fields),
                _ => Err(Error::Unavailable),
            };
        };
        let path = PathBuf::from(configured);
        if !path.is_absolute() {
            return Err(Error::Unavailable);
        }
        let owner = match ContractRegistry::open(
            &path,
            call.scope.clone(),
            &AuthoringClock,
            false,
            validator()?.ok_or(Error::Unavailable)?,
        ) {
            Ok(owner) => owner,
            Err(Error::NotFound) => {
                return ReleaseContracts {
                    validator: validator()?,
                }
                .execute(call, operation, fields)
            }
            Err(error) => return Err(error),
        };
        let result = match operation {
            ContractOperation::Browse
            | ContractOperation::Inspect
            | ContractOperation::ValidateSchema
            | ContractOperation::ValidateExample
            | ContractOperation::Create
            | ContractOperation::Preview
            | ContractOperation::Recover => owner.execute(call, operation, fields),
            _ => Err(Error::Unavailable),
        }?;
        (call.reauthorize)()?;
        Ok(result)
    }
}
