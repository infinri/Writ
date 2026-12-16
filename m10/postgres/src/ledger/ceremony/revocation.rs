//! Source-bound I-4 withdrawal under the same M4 process and fence as issuance.
use super::*;
use writ_broker::approval::{ChallengeBinding, OwnUnusedGrant, Revocation, RevocationTarget};
use writ_broker::approval_store::{revocation_binding, GLOBAL_SCOPE};
use writ_broker::writ_kernel::json;

const REFUSE: &str = "SELECT writ_ledger.m4_revoke_refuse($1,$2,$3,$4,$5,$6,$7,$8)";

fn target_key(target: &RevocationTarget) -> Checked<(&str, &str, &str)> {
    Ok(match target {
        RevocationTarget::Signoff(id) => ("signoff", id, ""),
        RevocationTarget::Grant(id) => ("grant", id, ""),
        RevocationTarget::Credential(id) => ("credential", id, ""),
        RevocationTarget::Role(id) => ("role", id, ""),
        RevocationTarget::Subject(id) => ("subject", &id.subject, &id.issuer),
        _ => return Err(ChallengeRefusal::TargetMismatch.into()),
    })
}

struct Target {
    binding: ChallengeBinding,
    owner: Option<SubjectId>,
    withdrawn: bool,
    new_id: String,
}

impl<C: EffectiveClock> M4PostgresAuthority<C> {
    fn revoke_target(
        &self,
        locked: &mut Locked<'_, '_>,
        target: &RevocationTarget,
        reason: &str,
    ) -> Checked<Target> {
        let (kind, id, issuer) = target_key(target)?;
        let row = locked
            .rows(
                "SELECT * FROM writ_ledger.m4_revoke_target($1,$2,$3,$4,$5,$6,$7,$8)",
                &[&kind, &id, &issuer],
            )?
            .pop()
            .ok_or(ChallengeRefusal::TargetMismatch)?;
        if row.try_get::<_, &str>("rp_id")? != self.channel.relying_party().rp_id
            || row.try_get::<_, &str>("origin")? != self.channel.relying_party().origin
            || row.try_get::<_, &str>("channel")? != self.channel.channel()
        {
            return Err(ChallengeRefusal::ChannelMismatch.into());
        }
        let ns: i32 = row.try_get("now_ns")?;
        locked.now = locked.now.max(
            timestamp_from_parts(
                row.try_get("now_s")?,
                ns.try_into().map_err(|_| integrity())?,
            )
            .ok_or_else(integrity)?,
        );
        let record = row.try_get::<_, &str>("record")?;
        let (tenant, project) = if matches!(kind, "grant" | "signoff") {
            (self.ledger.binding.tenant(), self.ledger.binding.project())
        } else {
            (GLOBAL_SCOPE, GLOBAL_SCOPE)
        };
        let binding = revocation_binding(
            target,
            reason,
            tenant,
            project,
            json::parse(record.as_bytes()).map_err(|_| integrity())?,
        )
        .map_err(|_| integrity())?;
        let owner = if kind == "grant" && row.try_get::<_, &str>("use_state")? == "unused" {
            Some(SubjectId::new(
                row.try_get("owner_issuer")?,
                row.try_get("owner_subject")?,
            ))
        } else {
            None
        };
        Ok(Target {
            binding,
            owner,
            withdrawn: row.try_get("withdrawn")?,
            new_id: row.try_get("new_id")?,
        })
    }

    fn revoking_actor(
        &self,
        locked: &mut Locked<'_, '_>,
        subject: &SubjectId,
        facts: &Target,
    ) -> Checked<AdmittedHuman> {
        let sql = "SELECT * FROM writ_ledger.m4_permission_actor($1,$2,$3,$4,$5,$6,$7,$8)";
        let global_target = facts.binding.tenant_id == GLOBAL_SCOPE;
        let select = |locked: &mut Locked<'_, '_>, permission: &str| {
            locked.rows(sql, &[&subject.issuer, &subject.subject, &permission])
        };
        if !global_target {
            let rows = select(locked, "revoker")?;
            if !rows.is_empty() {
                return locked.admitted_actor(
                    &rows,
                    subject,
                    self.ledger.binding.tenant(),
                    self.ledger.binding.project(),
                    Permission::Revoker,
                );
            }
        }
        let rows = select(locked, "global_revoker")?;
        if !rows.is_empty() {
            return locked.admitted_actor(
                &rows,
                subject,
                GLOBAL_SCOPE,
                GLOBAL_SCOPE,
                Permission::Revoker,
            );
        }
        if !global_target && facts.owner.as_ref() == Some(subject) {
            let rows = select(locked, "approver")?;
            return locked.admitted_actor(
                &rows,
                subject,
                self.ledger.binding.tenant(),
                self.ledger.binding.project(),
                Permission::Approver,
            );
        }
        Err(ApprovalCode::PermissionMissing.into())
    }

    /// Begin an M4 Revoke challenge bound to the stored target and displayed reason.
    pub fn begin_revocation(
        &self,
        subject: &SubjectId,
        target: &RevocationTarget,
        reason: &str,
        key: &str,
    ) -> Result<Result<IssuedChallenge, ApprovalCode>, TxFailure> {
        const ISSUE: &str = "SELECT writ_ledger.m4_revoke_issue(
            $1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20)";
        self.ceremony_with_refusal(None, REFUSE, |locked| {
            let (kind, target_id, target_issuer) = target_key(target)?;
            let facts = self.revoke_target(locked, target, reason)?;
            if facts.withdrawn {
                return Err(ChallengeRefusal::Consumed.into());
            }
            let actor = self.revoking_actor(locked, subject, &facts)?;
            let start = self
                .channel
                .begin(subject, &actor.credentials)
                .map_err(ApprovalCode::AssertionInvalid)?;
            let digest = Digest::of_bytes(start.state.as_bytes());
            if digest != start.challenge_digest {
                return Err(integrity());
            }
            let challenge = Challenge::issue(NewChallenge {
                challenge_id: facts.new_id.clone(),
                challenge_digest: digest.clone(),
                ceremony_state: start.state.clone(),
                subject: subject.clone(),
                allowed_credentials: actor.credentials.ids(),
                binding: facts.binding.clone(),
                issued_at: locked.now,
                target_expiry: locked.now.plus_seconds(120),
                idempotency_key: key.into(),
            })?;
            locked.one(
                ISSUE,
                &[
                    &facts.new_id,
                    &subject.issuer,
                    &subject.subject,
                    &actor.assignment.assignment_id,
                    &kind,
                    &target_id,
                    &target_issuer,
                    &reason,
                    &facts.binding.context_fingerprint.as_str(),
                    &key,
                    &actor.credentials.ids(),
                    &start.state.as_bytes(),
                    &digest.as_str(),
                    &locked.now.to_string(),
                    &challenge.expires_at().to_string(),
                ],
            )?;
            Ok(Finish::Commit(IssuedChallenge {
                challenge_id: facts.new_id,
                client_options: start.client_options,
                expires_at: challenge.expires_at(),
            }))
        })
    }

    /// Verify the configured M4 human assertion, commit the permanent withdrawal
    /// and audit its ordering. Recovery authenticates the exact committed response
    /// under the signer's current credential and role.
    pub fn finish_revocation(
        &self,
        target: &RevocationTarget,
        reason: &str,
        ch: &str,
        key: &str,
        response: &[u8],
    ) -> Result<Result<(), ApprovalCode>, TxFailure> {
        self.ceremony_with_refusal(Some(ch), REFUSE, |locked| {
            let stored = locked
                .rows(
                    "SELECT * FROM writ_ledger.m4_revoke_read($1,$2,$3,$4,$5,$6)",
                    &[&ch],
                )?
                .pop()
                .ok_or(ChallengeRefusal::Unknown)?;
            let status: &str = stored.try_get("status")?;
            if status == "refused" {
                return Err(ChallengeRefusal::Consumed.into());
            }
            let (k, id, ti) = target_key(target)?;
            let facts = self.revoke_target(locked, target, reason)?;
            if stored.try_get::<_, &str>("kind")? != k
                || stored.try_get::<_, &str>("target")? != id
                || stored.try_get::<_, &str>("target_issuer")? != ti
                || stored.try_get::<_, &str>("reason")? != reason
                || stored.try_get::<_, &str>("context_digest")?
                    != facts.binding.context_fingerprint.as_str()
                || stored.try_get::<_, &str>("key")? != key
            {
                return Err(ChallengeRefusal::BindingMismatch.into());
            }
            if stored.try_get::<_, &str>("rp_id")? != self.channel.relying_party().rp_id
                || stored.try_get::<_, &str>("origin")? != self.channel.relying_party().origin
                || stored.try_get::<_, &str>("channel")? != self.channel.channel()
            {
                return Err(ChallengeRefusal::ChannelMismatch.into());
            }
            let response_digest = Digest::of_bytes(response);
            let replay = status == "consumed";
            if replay {
                if !facts.withdrawn
                    || stored.try_get::<_, &str>("response_digest")? != response_digest.as_str()
                {
                    return Err(ChallengeRefusal::BindingMismatch.into());
                }
            } else if status != "issued"
                || stored.try_get::<_, i64>("issued_epoch")? != self.ledger.epoch
                || facts.withdrawn
            {
                return Err(ChallengeRefusal::Consumed.into());
            }
            let subject = SubjectId::new(stored.try_get("issuer")?, stored.try_get("subject")?);
            let actor = self.revoking_actor(locked, &subject, &facts)?;
            if actor.assignment.assignment_id != stored.try_get::<_, &str>("assignment")? {
                return Err(ApprovalCode::PermissionMissing.into());
            }
            let state = CeremonyState::from_bytes(stored.try_get("state")?);
            let digest = Digest::of_bytes(state.as_bytes());
            if digest.as_str() != stored.try_get::<_, &str>("state_digest")? {
                return Err(integrity());
            }
            let issued = timestamp(stored.try_get("issued_at")?)?;
            let challenge = Challenge::issue(NewChallenge {
                challenge_id: ch.into(),
                subject: subject.clone(),
                ceremony_state: state,
                challenge_digest: digest,
                binding: facts.binding.clone(),
                allowed_credentials: stored.try_get("allowed")?,
                issued_at: issued,
                target_expiry: issued.plus_seconds(120),
                idempotency_key: key.into(),
            })?;
            if challenge.expires_at() != timestamp(stored.try_get("expires_at")?)? {
                return Err(integrity());
            }
            let verification_time = if replay {
                timestamp(stored.try_get("decided_at")?)?
            } else {
                locked.now
            };
            let accepted = challenge
                .finish(&self.channel, response, &actor.credentials)?
                .check(&challenge, &facts.binding, key, verification_time)?;
            let own = match (target, facts.owner.as_ref()) {
                (RevocationTarget::Grant(label), Some(owner)) => Some(OwnUnusedGrant {
                    grant_label: label,
                    approved_by: owner,
                }),
                _ => None,
            };
            let revocation = Revocation::record(
                target.clone(),
                reason,
                &accepted,
                &Actor {
                    record: &actor.record,
                    enrollment: Some(&actor.enrollment),
                    assignments: std::slice::from_ref(&actor.assignment),
                },
                own,
            )?;
            if replay {
                if accepted.credential_id() != stored.try_get::<_, &str>("credential")? {
                    return Err(ChallengeRefusal::BindingMismatch.into());
                }
                return Ok(Finish::Rollback(()));
            }
            let material = accepted
                .credential_update()
                .map(|v| v.public_material.as_slice());
            locked.one(
                "SELECT writ_ledger.m4_revoke_commit($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)",
                &[
                    &ch,
                    &accepted.credential_id(),
                    &revocation.fields().at.to_string(),
                    &response_digest.as_str(),
                    &material,
                ],
            )?;
            Ok(Finish::Commit(()))
        })
    }
}
