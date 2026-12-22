//! One request on an admitted owner's Unix socket. The owner retains its broker, policy
//! fences and human verifier and chooses the identity catalog and management store.
use std::{
    fs,
    io::{Read, Write},
    os::unix::{fs::MetadataExt, net::UnixStream},
    time::Duration,
};
use writ_policy_management_lab::{
    comparison::RecordedTransitions, error_response, identity::CatalogAuthority, preflight_v1,
    Error, PublicationBoundary, Result, Service, Store, WaiverBoundary, MAX_CREDENTIAL,
    MAX_REQUEST,
};

/// Configure each socket for exactly one owning service.
pub enum Owner<'a> {
    Packs(&'a writ_policy_management_lab::pack_registry::PackRegistry<'a>),
    Contracts(&'a writ_policy_management_lab::contract_registry::ContractRegistry<'a>),
    Evaluators(&'a dyn writ_policy_management_lab::EvaluatorBoundary),
    Waivers(&'a dyn WaiverBoundary),
    Publication {
        registry: &'a dyn PublicationBoundary,
        captures: Option<&'a RecordedTransitions>,
    },
}

impl Owner<'_> {
    /// Handle one accepted peer. The live kernel credential is checked before reading the
    /// request. The same bounded framing is used by writ-manage-local.
    pub fn serve_connection(
        &self,
        peer: tokio::net::UnixStream,
        management_uid: u32,
        identity: &CatalogAuthority,
        drafts: &Store,
    ) -> Result<()> {
        if peer.peer_cred().map_err(|_| Error::Unavailable)?.uid() != management_uid {
            return Err(Error::Unauthorized);
        }
        let mut peer = peer.into_std().map_err(|_| Error::Unavailable)?;
        peer.set_nonblocking(false)
            .map_err(|_| Error::Unavailable)?;
        let timeout = Some(Duration::from_secs(4));
        peer.set_read_timeout(timeout)
            .map_err(|_| Error::Unavailable)?;
        peer.set_write_timeout(timeout)
            .map_err(|_| Error::Unavailable)?;
        let response = self
            .handle(&mut peer, identity, drafts)
            .unwrap_or_else(error_response);
        let response = if response.len() > 65536 {
            error_response(Error::LimitExceeded)
        } else {
            response
        };
        peer.write_all(&response).map_err(|_| Error::Unavailable)
    }

    fn handle(
        &self,
        peer: &mut UnixStream,
        identity: &CatalogAuthority,
        drafts: &Store,
    ) -> Result<Vec<u8>> {
        let catalog = fs::symlink_metadata(&identity.0).map_err(|_| Error::Unavailable)?;
        let mut ino = [0; 16];
        peer.read_exact(&mut ino)
            .map_err(|_| Error::InvalidRequest)?;
        if !catalog.is_file()
            || ino[..8] != catalog.dev().to_be_bytes()
            || ino[8..] != catalog.ino().to_be_bytes()
        {
            return Err(Error::Unavailable);
        }
        let token = read_field(peer, MAX_CREDENTIAL)?;
        let raw = read_field(peer, MAX_REQUEST)?;
        if peer.read(&mut [0; 1]).map_err(|_| Error::InvalidRequest)? != 0 {
            return Err(Error::InvalidRequest);
        }
        let request = match preflight_v1(identity, &token, &raw, false, false) {
            Ok(req) => req,
            Err(report) => return Ok(report),
        };
        let service = Service::new(drafts, Some(identity));
        let service = match self {
            Self::Packs(owner) if request.manages_packs() && owner.uses_service_evaluators() => {
                service.with_packs(*owner)
            }
            Self::Contracts(owner) if request.manages_contracts() => service.with_contracts(*owner),
            Self::Evaluators(boundary) if request.evaluator_operation().is_some() => {
                service.with_evaluator(*boundary)
            }
            Self::Waivers(boundary) if request.waiver_operation().is_some() => {
                service.with_waiver(*boundary)
            }
            Self::Publication { registry, captures } if request.uses_publication_owner() => {
                let service = service.with_publication(*registry);
                match captures {
                    Some(captures) => service.with_recorded_transitions(captures),
                    None => service,
                }
            }
            _ => return Err(Error::InvalidRequest),
        };
        Ok(service.execute(&token, request)?.encode())
    }
}

fn read_field(peer: &mut UnixStream, limit: usize) -> Result<Vec<u8>> {
    let mut length = [0; 4];
    peer.read_exact(&mut length)
        .map_err(|_| Error::InvalidRequest)?;
    let length = u32::from_be_bytes(length) as usize;
    if !(1..=limit).contains(&length) {
        return Err(Error::InvalidRequest);
    }
    let mut field = vec![0; length];
    peer.read_exact(&mut field)
        .map_err(|_| Error::InvalidRequest)?;
    Ok(field)
}

/// Components held by a serving waiver owner. The broker is composed with its pinned
/// signed selection, immutable snapshot verifier, keyed source and current human channel.
pub struct WaiverOwner<'a, A: writ_broker::effects::EffectAdapter + ?Sized> {
    pub ledger: &'a writ_ledger_sqlite::SqliteLedger,
    pub broker: &'a writ_broker::execute::Broker<'a, writ_ledger_sqlite::SqliteLedger, A>,
    pub ingress: writ_policy_management_lab::managed_waiver::KeyedWaiverTransitions<'a>,
}
impl<A: writ_broker::effects::EffectAdapter + ?Sized> WaiverOwner<'_, A> {
    pub fn serve_connection(
        &self,
        peer: tokio::net::UnixStream,
        management_uid: u32,
        identity: &CatalogAuthority,
        drafts: &Store,
    ) -> Result<()> {
        use writ_broker::waiver_lifecycle::WaiverLedger;
        use writ_policy_management_lab::managed_waiver::ManagedWaiver;
        if self.ledger.allows_disposable_waiver_fixture_ingress() {
            return Err(Error::Unavailable);
        }
        let owner = ManagedWaiver::new(self.ledger, self.broker, &self.ingress)?;
        Owner::Waivers(&owner).serve_connection(peer, management_uid, identity, drafts)
    }
}
