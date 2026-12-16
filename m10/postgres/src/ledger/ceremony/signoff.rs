//! Human criterion signoff. The broker supplies sealed source contexts.
//! The M4 verifier owns the ceremony and the broker rechecks the signer at use.
use super::*;
use crate::ledger::delegation::{
    signoff::{add_lineage, source_documents, witnesses},
    SessionSource, SignoffWitness,
};
use writ_broker::{
    acceptance::SignoffUse,
    approval::{
        signoff_expiry, NewSignoff, Signoff, SignoffExclusions, SignoffFields, PROVENANCE_VERSION_2,
    },
    approval_store::{
        signoff_binding, CeremonyContext, CeremonyOp, CeremonyOutcome, CeremonyResult, RecordView,
    },
    human::{same_subject, signoff_separation},
    refusal::Refusal,
    writ_kernel::json::{self, Value},
};

const CONTEXT: &str = "SELECT * FROM writ_ledger.signoff_context($1,$2,$3,$4,$5,$6)";
const REFUSE: &str = "SELECT writ_ledger.signoff_refuse($1,$2,$3,$4,$5,$6,$7,$8)";

fn parse(row: &Row, name: &str) -> Checked<Value> {
    json::parse(row.try_get::<_, &str>(name)?.as_bytes()).map_err(|_| integrity())
}
fn field<'a>(doc: &'a Value, key: &str) -> Checked<&'a str> {
    doc.get(key).and_then(Value::as_str).ok_or_else(integrity)
}
fn array(doc: &Value) -> Checked<&[Value]> {
    doc.as_arr().ok_or_else(integrity)
}
fn element(list: &[Value], index: usize) -> Checked<&str> {
    list.get(index)
        .and_then(Value::as_str)
        .ok_or_else(integrity)
}
fn parties(doc: &Value) -> Checked<Vec<SubjectId>> {
    array(doc)?
        .iter()
        .map(|item| {
            let pair = array(item)?;
            Ok(SubjectId::new(element(pair, 0)?, element(pair, 1)?))
        })
        .collect()
}

fn source_failure(error: StoreError) -> Failure {
    if error.code() == "POSTGRES_SESSION_AUTHORITY" {
        ApprovalCode::SeparationViolated.into()
    } else {
        Failure::Storage(error)
    }
}

struct Context {
    binding: NewSignoff,
    exclusions: SignoffExclusions,
    deadline: Timestamp,
}
impl Context {
    fn signed(displayed: &Value) -> Checked<Self> {
        let transition = displayed.get("transition").ok_or_else(integrity)?;
        Ok(Self {
            binding: NewSignoff {
                signoff_id: field(displayed, "signoff_id")?.into(),
                tenant_id: field(displayed, "tenant_id")?.into(),
                project_id: field(displayed, "project_id")?.into(),
                task_id: field(displayed, "task_id")?.into(),
                workflow_id: field(displayed, "workflow_id")?.into(),
                from_state: field(transition, "from_state")?.into(),
                to_state: field(transition, "to_state")?.into(),
                acceptance_record_id: field(displayed, "acceptance_record_id")?.into(),
                criterion_id: field(displayed, "criterion_id")?.into(),
                artifact_snapshot_id: field(displayed, "artifact_snapshot_id")?.into(),
                artifact_digest: field(displayed, "artifact_digest")?.into(),
                acceptance_policy_id: field(displayed, "acceptance_policy_id")?.into(),
                acceptance_policy_version: field(displayed, "acceptance_policy_version")?.into(),
                acceptance_policy_bundle_sha: field(displayed, "acceptance_policy_bundle_sha")?
                    .into(),
                state_revision: displayed
                    .get("state_revision")
                    .and_then(Value::as_int)
                    .ok_or_else(integrity)?,
            },
            deadline: timestamp(field(displayed, "expires_at")?)?,
            exclusions: displayed
                .get("excluded")
                .and_then(SignoffExclusions::from_context)
                .ok_or_else(integrity)?,
        })
    }
    fn read(row: &Row) -> Checked<Self> {
        let sources = parse(row, "sources")?;
        let items = array(&sources)?;
        let first = items.first().ok_or_else(integrity)?;
        let workflow = parse(row, "workflow")?;
        let policy = parse(row, "policy")?;
        let revision = first
            .get("revision")
            .and_then(Value::as_int)
            .ok_or_else(integrity)?;
        if workflow.get("revision").and_then(Value::as_int) != Some(revision)
            || field(&workflow, "state")? != field(first, "from_state")?
        {
            return Err(ApprovalCode::SignoffMismatch.into());
        }
        let binding = NewSignoff {
            tenant_id: field(first, "tenant")?.into(),
            project_id: field(first, "project")?.into(),
            signoff_id: field(first, "signoff")?.into(),
            workflow_id: field(first, "workflow")?.into(),
            acceptance_record_id: field(first, "record_id")?.into(),
            criterion_id: field(first, "criterion")?.into(),
            from_state: field(first, "from_state")?.into(),
            to_state: field(first, "to_state")?.into(),
            state_revision: revision,
            task_id: field(&workflow, "task")?.into(),
            artifact_snapshot_id: field(&workflow, "snapshot")?.into(),
            artifact_digest: field(&workflow, "digest")?.into(),
            acceptance_policy_id: field(&policy, "acceptance_policy_id")?.into(),
            acceptance_policy_version: field(&policy, "acceptance_policy_version")?.into(),
            acceptance_policy_bundle_sha: field(&policy, "acceptance_policy_bundle_sha")?.into(),
        };
        let mut deadline = timestamp(field(first, "deadline")?)?;
        let mut exclusions = SignoffExclusions {
            artifact_changers: parties(&parse(row, "artifacts")?)?,
            policy_changers: parties(&parse(row, "policies")?)?,
            ..Default::default()
        };
        for item in items {
            if [
                "workflow",
                "record_id",
                "criterion",
                "from_state",
                "to_state",
                "revision",
            ]
            .iter()
            .any(|k| first.get(k) != item.get(k))
            {
                return Err(ApprovalCode::SignoffMismatch.into());
            }
            let source = item.get("source_doc").ok_or_else(integrity)?;
            if source != &Value::Null {
                let doc = source;
                if field(doc, "contract")? != "writ-signoff-source/1" {
                    return Err(integrity());
                }

                let lineage = doc.get("lineage").ok_or_else(integrity)?;
                add_lineage(&mut exclusions, lineage).map_err(Failure::Storage)?;
                if exclusions
                    .delegations
                    .insert(field(item, "fingerprint")?.into(), doc.clone())
                    .is_some()
                {
                    return Err(integrity());
                }
            }
            let issuer = field(item, "issuer")?;
            exclusions
                .requesters
                .push(SubjectId::new(issuer, field(item, "requester")?));
            if let Some(agent) = item.get("agent").and_then(Value::as_str) {
                exclusions.agents.push(SubjectId::new(issuer, agent));
            }
            deadline = deadline.min(timestamp(field(item, "deadline")?)?);
        }
        for link in array(&parse(row, "links")?)? {
            let cols = array(link)?;
            let human = SubjectId::new(element(cols, 0)?, element(cols, 1)?);
            let issuers = array(cols.get(2).ok_or_else(integrity)?)?;
            let subjects = array(cols.get(3).ok_or_else(integrity)?)?;
            if issuers.len() != subjects.len() {
                return Err(integrity());
            }
            for (i, h) in issuers.iter().zip(subjects) {
                let alias = SubjectId::new(
                    i.as_str().ok_or_else(integrity)?,
                    h.as_str().ok_or_else(integrity)?,
                );
                if exclusions
                    .requesters
                    .iter()
                    .chain(&exclusions.agents)
                    .any(|r| same_subject(r, &alias))
                {
                    exclusions.linked_subjects.push(human.clone());
                    break;
                }
            }
        }
        Ok(Self {
            binding,
            exclusions: exclusions.normalized(),
            deadline,
        })
    }
}

impl<C: EffectiveClock> M4PostgresAuthority<C> {
    /// Bind the independent service connection and source-signature owner at startup.
    pub fn with_signoff_sources(
        mut self,
        source: std::sync::Arc<dyn SessionSource + Send>,
    ) -> Self {
        self.signoff_sources = Some(source);
        self
    }

    pub(super) fn signoff_witnesses(
        &self,
        ids: &[&str],
    ) -> Result<Vec<SignoffWitness<'_>>, Refusal> {
        witnesses(
            self.signoff_sources
                .as_deref()
                .map(|s| s as &dyn SessionSource),
            ids,
        )
    }

    fn signoff_context(
        &self,
        locked: &mut Locked<'_, '_>,
        id: &str,
        committed: Option<&Value>,
        witnesses: &[SignoffWitness<'_>],
    ) -> Checked<(Context, String)> {
        let row = locked
            .rows(CONTEXT, &[&id])?
            .pop()
            .ok_or(ApprovalCode::SignoffUnknown)?;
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
        let ctx = match committed {
            Some(displayed) if row.try_get::<_, bool>("signed")? => Context::signed(displayed)?,
            None if !row.try_get::<_, bool>("signed")? => Context::read(&row)?,
            _ => return Err(ApprovalCode::SignoffConsumed.into()),
        };
        let current = source_documents(
            &self.ledger,
            locked.tx,
            id,
            witnesses,
            locked.now,
            committed.is_some(),
        )
        .map_err(source_failure)?;
        if ctx.exclusions.delegations != current {
            return Err(ApprovalCode::SeparationViolated.into());
        }
        Ok((ctx, row.try_get("new_id")?))
    }
    fn final_signoff_time(
        &self,
        locked: &mut Locked<'_, '_>,
        id: &str,
        ctx: &Context,
        group: &[SignoffWitness<'_>],
    ) -> Checked<Timestamp> {
        let now = self
            .clock
            .read()
            .map_err(|_| Failure::Storage(unavailable(CATEGORY, "TIME_UNAVAILABLE")))?
            .effective;
        if now < locked.now {
            return Err(Failure::Storage(unavailable(CATEGORY, "TIME_UNAVAILABLE")));
        }
        let current = source_documents(&self.ledger, locked.tx, id, group, now, false)
            .map_err(source_failure)?;
        if current != ctx.exclusions.delegations {
            return Err(ApprovalCode::SeparationViolated.into());
        }
        let ns = now.subsec_nanos() as i32;
        let raised = locked.one(
            "SELECT epoch,floor_s,floor_ns FROM writ_ledger.raise_floor($1,$2,$3,$4,$5,$6,$7)",
            &[&now.unix_seconds(), &ns],
        )?;
        self.ledger
            .verify_epoch(raised.try_get("epoch")?)
            .map_err(Failure::Storage)?;
        if (
            raised.try_get::<_, i64>("floor_s")?,
            raised.try_get::<_, i32>("floor_ns")?,
        ) != (now.unix_seconds(), ns)
        {
            return Err(integrity());
        }
        Ok(now)
    }
    fn signoff_actor(
        &self,
        locked: &mut Locked<'_, '_>,
        subject: &SubjectId,
        ctx: &Context,
    ) -> Checked<AdmittedHuman> {
        let sql = "SELECT * FROM writ_ledger.m4_permission_actor($1,$2,$3,$4,$5,$6,$7,'signoff_authority')";
        let rows = locked.rows(sql, &[&subject.issuer, &subject.subject])?;
        let actor = locked.admitted_actor(
            &rows,
            subject,
            &ctx.binding.tenant_id,
            &ctx.binding.project_id,
            Permission::SignoffAuthority,
        )?;
        signoff_separation(subject, Some(&actor.enrollment), &ctx.exclusions.all())?;
        Ok(actor)
    }

    /// Resolve the exact operation covered by an authenticated read session.
    pub(super) fn signoff_view(
        &self,
        locked: &mut Locked<'_, '_>,
        subject: &SubjectId,
        id: &str,
        op: Option<&CeremonyOp>,
        witnesses: &[SignoffWitness<'_>],
    ) -> Checked<RecordView> {
        let (mut ctx, _) = self.signoff_context(locked, id, None, witnesses)?;
        let requested = match op {
            None => None,
            Some(CeremonyOp::Signoff {
                binding,
                parties,
                requested_expires_at,
            }) if **binding == ctx.binding => {
                ctx.exclusions.added = parties.added.clone();
                *requested_expires_at
            }
            _ => return Err(ChallengeRefusal::BindingMismatch.into()),
        };
        self.signoff_actor(locked, subject, &ctx)?;
        let expires = signoff_expiry(locked.now, Some(ctx.deadline), requested)?;
        let binding =
            signoff_binding(&ctx.binding, &ctx.exclusions, expires).map_err(|_| integrity())?;
        let context = ctx.binding.context_with(&ctx.exclusions, expires);
        let op = CeremonyOp::Signoff {
            binding: Box::new(ctx.binding),
            parties: writ_broker::approval_store::SignoffParties {
                added: ctx.exclusions.added,
            },
            requested_expires_at: Some(expires),
        };
        Ok(RecordView::Ceremony {
            op: Box::new(op),
            context: CeremonyContext { context, binding },
        })
    }

    /// Begin a fresh passkey ceremony bound to the exact previously displayed context.
    pub fn begin_signoff(
        &self,
        op: &CeremonyOp,
        subject: &SubjectId,
        key: &str,
        displayed_fingerprint: &str,
    ) -> Result<Result<IssuedChallenge, ApprovalCode>, TxFailure> {
        const ISSUE: &str = "SELECT writ_ledger.signoff_issue(
            $1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16)";
        let CeremonyOp::Signoff { binding, .. } = op else {
            return Ok(Err(ApprovalCode::ChallengeInvalid(
                ChallengeRefusal::OperationMismatch,
            )));
        };
        let witnesses = self.signoff_witnesses(&[&binding.signoff_id]);
        self.ceremony_with_refusal(None, REFUSE, |locked| {
            let witnesses = witnesses.map_err(|_| ApprovalCode::SeparationViolated)?;
            let CeremonyOp::Signoff {
                binding: expected,
                parties,
                requested_expires_at,
            } = op
            else {
                return Err(ChallengeRefusal::OperationMismatch.into());
            };
            let id = expected.signoff_id.as_str();
            let (mut ctx, ch) = self.signoff_context(locked, id, None, &witnesses)?;
            if ctx.binding != **expected {
                return Err(ChallengeRefusal::BindingMismatch.into());
            }
            ctx.exclusions.added = parties.added.clone();
            let actor = self.signoff_actor(locked, subject, &ctx)?;
            let expires = signoff_expiry(locked.now, Some(ctx.deadline), *requested_expires_at)?;
            let binding =
                signoff_binding(&ctx.binding, &ctx.exclusions, expires).map_err(|_| integrity())?;
            if binding.context_fingerprint.as_str() != displayed_fingerprint {
                return Err(ChallengeRefusal::ContextMismatch.into());
            }
            let displayed = canonical(&ctx.binding.context_with(&ctx.exclusions, expires))
                .map_err(|_| integrity())?;
            let start = self
                .channel
                .begin(subject, &actor.credentials)
                .map_err(ApprovalCode::AssertionInvalid)?;
            if start.challenge_digest != Digest::of_bytes(start.state.as_bytes()) {
                return Err(integrity());
            }
            locked.now = self.final_signoff_time(locked, id, &ctx, &witnesses)?;
            if expires <= locked.now {
                return Err(ApprovalCode::SignoffExpired.into());
            }
            let challenge = Challenge::issue(NewChallenge {
                challenge_id: ch.clone(),
                subject: subject.clone(),
                ceremony_state: start.state.clone(),
                challenge_digest: start.challenge_digest,
                binding,
                allowed_credentials: actor.credentials.ids(),
                issued_at: locked.now,
                target_expiry: expires,
                idempotency_key: key.into(),
            })?;
            locked.one(
                ISSUE,
                &[
                    &ch,
                    &id,
                    &subject.issuer,
                    &subject.subject,
                    &actor.assignment.assignment_id,
                    &displayed,
                    &key,
                    &actor.credentials.ids(),
                    &start.state.as_bytes(),
                    &locked.now.to_string(),
                    &challenge.expires_at().to_string(),
                ],
            )?;
            Ok(Finish::Commit(IssuedChallenge {
                challenge_id: ch,
                client_options: start.client_options,
                expires_at: challenge.expires_at(),
            }))
        })
    }

    /// Verify and consume the exact challenge. An identical authenticated retry recovers the signing outcome.
    pub fn finish_signoff(
        &self,
        id: &str,
        ch: &str,
        key: &str,
        response: &[u8],
    ) -> Result<Result<CeremonyOutcome, ApprovalCode>, TxFailure> {
        let witnesses = self.signoff_witnesses(&[id]);
        self.ceremony_with_refusal(Some(ch), REFUSE, |locked| {
            let witnesses = witnesses.map_err(|_| ApprovalCode::SeparationViolated)?;
            let row = locked
                .rows(
                    "SELECT * FROM writ_ledger.signoff_read($1,$2,$3,$4,$5,$6)",
                    &[&ch],
                )?
                .pop()
                .ok_or(ChallengeRefusal::Unknown)?;
            let status: &str = row.try_get("status")?;
            let replay = status == "consumed";
            if !replay
                && (status != "issued" || row.try_get::<_, i64>("epoch")? != self.ledger.epoch)
            {
                return Err(ChallengeRefusal::Consumed.into());
            }
            if row.try_get::<_, &str>("signoff")? != id || row.try_get::<_, &str>("key")? != key {
                return Err(ChallengeRefusal::BindingMismatch.into());
            }
            let rd = Digest::of_bytes(response);
            if replay && rd.as_str() != row.try_get::<_, &str>("response_digest")? {
                return Err(ChallengeRefusal::BindingMismatch.into());
            }
            if row.try_get::<_, &str>("rp_id")? != self.channel.relying_party().rp_id
                || row.try_get::<_, &str>("origin")? != self.channel.relying_party().origin
                || row.try_get::<_, &str>("channel")? != self.channel.channel()
            {
                return Err(ChallengeRefusal::ChannelMismatch.into());
            }
            let displayed = parse(&row, "displayed")?;
            let (mut ctx, _) =
                self.signoff_context(locked, id, replay.then_some(&displayed), &witnesses)?;
            ctx.exclusions.added = displayed
                .get("excluded")
                .and_then(SignoffExclusions::from_context)
                .ok_or_else(integrity)?
                .added;
            let expires = timestamp(field(&displayed, "expires_at")?)?;
            if ctx.binding.signoff_id != id
                || (
                    ctx.binding.tenant_id.as_str(),
                    ctx.binding.project_id.as_str(),
                ) != (self.ledger.binding.tenant(), self.ledger.binding.project())
                || ctx.deadline < expires
                || ctx.binding.context_with(&ctx.exclusions, expires) != displayed
            {
                return Err(ChallengeRefusal::ContextMismatch.into());
            }
            let subject = SubjectId::new(row.try_get("issuer")?, row.try_get("subject")?);
            let actor = self.signoff_actor(locked, &subject, &ctx)?;
            if actor.assignment.assignment_id != row.try_get::<_, &str>("assignment")? {
                return Err(ApprovalCode::PermissionMissing.into());
            }
            let binding =
                signoff_binding(&ctx.binding, &ctx.exclusions, expires).map_err(|_| integrity())?;
            let state = CeremonyState::from_bytes(row.try_get("state")?);
            if Digest::of_bytes(state.as_bytes()).as_str()
                != row.try_get::<_, &str>("state_digest")?
            {
                return Err(integrity());
            }
            let challenge = Challenge::issue(NewChallenge {
                challenge_id: ch.into(),
                subject,
                challenge_digest: Digest::of_bytes(state.as_bytes()),
                ceremony_state: state,
                binding: binding.clone(),
                allowed_credentials: row.try_get("allowed")?,
                issued_at: timestamp(row.try_get("issued_at")?)?,
                target_expiry: expires,
                idempotency_key: key.into(),
            })?;
            if challenge.expires_at() != timestamp(row.try_get("expires_at")?)? {
                return Err(integrity());
            }
            let verified = challenge.finish(&self.channel, response, &actor.credentials)?;
            let now = if replay {
                timestamp(row.try_get("decided_at")?)?
            } else {
                self.final_signoff_time(locked, id, &ctx, &witnesses)?
            };
            let accepted = verified.check(&challenge, &binding, key, now)?;
            let signer = Actor {
                record: &actor.record,
                enrollment: Some(&actor.enrollment),
                assignments: std::slice::from_ref(&actor.assignment),
            };
            Signoff::sign(ctx.binding, expires, &accepted, &signer, &ctx.exclusions)?;
            if replay {
                if accepted.credential_id() != row.try_get::<_, &str>("credential")? {
                    return Err(ChallengeRefusal::BindingMismatch.into());
                }
                return Ok(Finish::Rollback(CeremonyOutcome {
                    result: CeremonyResult::SignedOff {
                        signoff_id: id.into(),
                    },
                    ledger_seq: row.try_get("audit_seq")?,
                    replayed: true,
                }));
            }
            let update = accepted
                .credential_update()
                .map(|u| u.public_material.as_slice());
            let result = locked.one(
                "SELECT writ_ledger.signoff_commit($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)",
                &[
                    &ch,
                    &accepted.credential_id(),
                    &rd.as_str(),
                    &now.to_string(),
                    &update,
                ],
            )?;
            Ok(Finish::Commit(CeremonyOutcome {
                result: CeremonyResult::SignedOff {
                    signoff_id: id.into(),
                },
                ledger_seq: result.try_get(0)?,
                replayed: false,
            }))
        })
    }
}

fn read_for_promotion(
    ledger: &PostgresLedger,
    locked: &mut Locked<'_, '_>,
    id: &str,
    witnesses: &[SignoffWitness<'_>],
    presenter: Option<&crate::ledger::delegation::SessionPresenter<'_>>,
) -> Checked<Option<SignoffUse>> {
    let Some(row) = locked
        .rows(
            "SELECT * FROM writ_ledger.promotion_signoff($1,$2,$3,$4,$5,$6)",
            &[&id],
        )?
        .pop()
    else {
        return Ok(None);
    };
    let context = locked
        .rows(CONTEXT, &[&id])?
        .pop()
        .ok_or(ApprovalCode::SignoffMismatch)?;
    let mut ctx = Context::read(&context)?;
    let docs = source_documents(ledger, locked.tx, id, witnesses, locked.now, false)
        .map_err(Failure::Storage)?;
    if docs != ctx.exclusions.delegations {
        return Err(ApprovalCode::SeparationViolated.into());
    }
    if let Some(proof) = presenter {
        add_lineage(
            &mut ctx.exclusions,
            &proof.lineage().map_err(Failure::Storage)?,
        )
        .map_err(Failure::Storage)?;
    }
    let displayed = parse(&row, "displayed")?;
    let expires = timestamp(field(&displayed, "expires_at")?)?;
    let original = displayed
        .get("excluded")
        .and_then(SignoffExclusions::from_context)
        .ok_or_else(integrity)?;
    if original.delegations != docs || ctx.binding.context_with(&original, expires) != displayed {
        return Err(ApprovalCode::SignoffMismatch.into());
    }
    // Later sealed contexts can shorten the deadline for the current use.
    if locked.now >= ctx.deadline {
        return Err(ApprovalCode::SignoffExpired.into());
    }
    let subject = SubjectId::new(row.try_get("issuer")?, row.try_get("subject")?);
    let cap = LedgerCapability::for_ledger_implementation();
    let signoff = Signoff::from_stored(
        &cap,
        SignoffFields {
            binding: ctx.binding,
            expires_at: expires,
            exclusions: original,
            issued_at: timestamp(row.try_get("decided_at")?)?,
            subject: subject.clone(),
            credential_id: row.try_get("credential")?,
            challenge_id: row.try_get("challenge")?,
            provenance_version: PROVENANCE_VERSION_2.into(),
        },
    )
    .map_err(|_| integrity())?;
    let issuers: Vec<String> = row.try_get("linked_issuers")?;
    let subjects: Vec<String> = row.try_get("linked_subjects")?;
    if issuers.len() != subjects.len() {
        return Err(integrity());
    }
    let links = issuers
        .into_iter()
        .zip(subjects)
        .map(|(issuer, subject)| SubjectId { issuer, subject })
        .collect();
    let enrollment = EnrollmentRecord::new(
        &cap,
        subject.clone(),
        links,
        timestamp(row.try_get("enrolled_at")?)?,
        SubjectId::new(
            row.try_get("enrolled_by_issuer")?,
            row.try_get("enrolled_by_subject")?,
        ),
    )
    .map_err(|_| integrity())?;
    let role = RoleAssignment {
        assignment_id: row.try_get("assignment")?,
        subject: subject.clone(),
        kind: PrincipalKind::Human,
        permission: Permission::SignoffAuthority,
        tenant_id: signoff.fields().binding.tenant_id.clone(),
        project_id: signoff.fields().binding.project_id.clone(),
        granted_at: timestamp(row.try_get("granted_at")?)?,
        revoked_at: None,
    };
    Ok(Some(SignoffUse {
        signoff,
        provenance_intact: true,
        signoff_revoked: row.try_get("withdrawn")?,
        credential_revoked: false,
        signer: Some(SubjectRecord {
            subject,
            kind: PrincipalKind::Human,
            status: SubjectStatus::Active,
        }),
        enrollment: Some(enrollment),
        assignments: vec![role],
        exclusions: ctx.exclusions,
        consumed: row.try_get("consumed")?,
    }))
}

impl PostgresLedger {
    pub(in crate::ledger) fn promotion_signoffs(
        &self,
        tx: &mut Transaction<'_>,
        ids: &[&str],
        now: Timestamp,
        witnesses: &[SignoffWitness<'_>],
        presenter: Option<&crate::ledger::delegation::SessionPresenter<'_>>,
    ) -> Result<Result<Vec<SignoffUse>, Refusal>, StoreError> {
        let epoch = Some(self.epoch);
        let mut locked = Locked {
            tx,
            scope: self.binding.params(&epoch),
            now,
        };
        let mut uses = Vec::new();
        for id in ids {
            match read_for_promotion(self, &mut locked, id, witnesses, presenter) {
                Ok(Some(u)) => uses.push(u),
                Ok(None) => (),
                Err(Failure::Storage(e)) => return Err(e),
                Err(Failure::Refused(c)) => return Ok(Err(Refusal::Approval(c))),
            }
        }
        Ok(Ok(uses))
    }
}
