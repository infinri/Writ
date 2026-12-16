//! A login authenticates a page session. Every read rechecks current scoped authority.
use super::*;
use writ_broker::approval::CHALLENGE_TTL_SECONDS;
use writ_broker::approval_store::{
    permission_text, read_session_binding, request_from_context, CeremonyContext, CeremonyOp,
    CeremonyOutcome, CeremonyResult, ReadRefused, ReadSession, ReadTarget, RecordView,
};
use writ_broker::writ_kernel::json;

const ROW: &str = "SELECT * FROM writ_ledger.m4_login_row($1,$2,$3,$4,$5,$6)";
const REFUSE: &str = "SELECT writ_ledger.m4_login_refuse($1,$2,$3,$4,$5,$6,$7,$8)";

impl<C: EffectiveClock> M4PostgresAuthority<C> {
    /// Aggregate credential ID lengths for the listener's indistinguishable login decoys.
    pub fn m4_credential_id_lengths(&self) -> Result<Vec<usize>, TxFailure> {
        let mut client = self.ledger.client.begin_session(CATEGORY)?;
        let epoch = Some(self.ledger.epoch);
        let [tenant, project, source, stage, epoch] = self.ledger.binding.params(&epoch);
        let rp = self.channel.relying_party();
        write_transaction(&mut client, CATEGORY, |tx| {
            let rows = tx
                .query(
                    "SELECT bytes FROM writ_ledger.m4_credential_lengths($1,$2,$3,$4,$5,$6,$7,$8)",
                    &[
                        tenant,
                        project,
                        source,
                        stage,
                        epoch,
                        &rp.rp_id,
                        &rp.origin,
                        &self.channel.channel(),
                    ],
                )
                .map_err(|e| driver_error(CATEGORY, &e))?;
            let sizes = rows
                .into_iter()
                .map(|r| {
                    let value: i32 = r.try_get(0).map_err(|e| driver_error(CATEGORY, &e))?;
                    usize::try_from(value).map_err(|_| unavailable(CATEGORY, "POSTGRES_INTEGRITY"))
                })
                .collect::<Result<Vec<_>, _>>()?;
            Ok(Finish::Rollback(sizes))
        })
    }

    fn login_credentials(
        &self,
        locked: &mut Locked<'_, '_>,
        subject: &SubjectId,
    ) -> Checked<ActiveCredentials> {
        let rows = locked.rows(
            "SELECT * FROM writ_ledger.m4_read_actor($1,$2,$3,$4,$5,$6,$7)",
            &[&subject.issuer, &subject.subject],
        )?;
        let first = rows.first().ok_or(ApprovalCode::PermissionMissing)?;
        if first.try_get::<_, &str>("rp_id")? != self.channel.relying_party().rp_id
            || first.try_get::<_, &str>("origin")? != self.channel.relying_party().origin
            || first.try_get::<_, &str>("channel")? != self.channel.channel()
        {
            return Err(ChallengeRefusal::ChannelMismatch.into());
        }
        let ns: i32 = first.try_get("now_ns")?;
        locked.now = locked.now.max(
            timestamp_from_parts(
                first.try_get("now_s")?,
                ns.try_into().map_err(|_| integrity())?,
            )
            .ok_or_else(integrity)?,
        );
        let enrolled_at = timestamp(first.try_get("enrolled_at")?)?;
        if enrolled_at > locked.now {
            return Err(integrity());
        }
        let enrolled_by = SubjectId::new(
            first.try_get("enrolled_by_issuer")?,
            first.try_get("enrolled_by_subject")?,
        );
        let stored = rows
            .iter()
            .map(|row| {
                Ok(StoredCredential {
                    credential_id: row.try_get("credential")?,
                    subject: subject.clone(),
                    public_material: row.try_get("material")?,
                    status: CredentialStatus::Active,
                    enrolled_at,
                    enrolled_by: enrolled_by.clone(),
                })
            })
            .collect::<Checked<Vec<_>>>()?;
        Ok(ActiveCredentials::select_for_read_session(
            &SubjectRecord {
                subject: subject.clone(),
                kind: PrincipalKind::Human,
                status: SubjectStatus::Active,
            },
            stored,
            locked.now,
        )?)
    }

    /// Begin a login bound to the listener's server-held page session.
    pub fn begin_read_session(
        &self,
        subject: &SubjectId,
        page: &str,
        key: &str,
    ) -> Result<Result<IssuedChallenge, ApprovalCode>, TxFailure> {
        const ISSUE: &str =
            "SELECT writ_ledger.m4_login_issue($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14)";
        self.ceremony_with_refusal(None, REFUSE, |locked| {
            if !subject.is_well_formed() || page.is_empty() || key.is_empty() {
                return Err(ChallengeRefusal::Malformed.into());
            }
            let credentials = self.login_credentials(locked, subject)?;
            let start = self
                .channel
                .begin(subject, &credentials)
                .map_err(ApprovalCode::AssertionInvalid)?;
            let digest = Digest::of_bytes(start.state.as_bytes());
            if digest != start.challenge_digest {
                return Err(integrity());
            }
            let expires = locked.now.plus_seconds(CHALLENGE_TTL_SECONDS);
            let allowed = credentials.ids();
            let id: String = locked
                .one(
                    ISSUE,
                    &[
                        &subject.issuer,
                        &subject.subject,
                        &page,
                        &key,
                        &allowed,
                        &start.state.as_bytes(),
                        &digest.as_str(),
                        &locked.now.to_string(),
                        &expires.to_string(),
                    ],
                )?
                .try_get(0)?;
            let challenge = Challenge::issue(NewChallenge {
                challenge_id: id.clone(),
                challenge_digest: digest,
                ceremony_state: start.state,
                subject: subject.clone(),
                allowed_credentials: allowed,
                binding: read_session_binding(subject, page, self.channel.relying_party())
                    .map_err(|_| integrity())?,
                issued_at: locked.now,
                target_expiry: expires,
                idempotency_key: key.into(),
            })
            .map_err(|_| integrity())?;
            Ok(Finish::Commit(IssuedChallenge {
                challenge_id: id,
                client_options: start.client_options,
                expires_at: challenge.expires_at(),
            }))
        })
    }

    /// Authenticate or recover the identical login. No mutation accepts the resulting session.
    pub fn finish_read_session(
        &self,
        subject: &SubjectId,
        page: &str,
        ch: &str,
        key: &str,
        response: &[u8],
    ) -> Result<Result<CeremonyOutcome, ApprovalCode>, TxFailure> {
        self.ceremony_with_refusal(Some(ch), REFUSE, |locked| {
            let row = locked
                .rows(ROW, &[&ch])?
                .pop()
                .ok_or(ChallengeRefusal::Unknown)?;
            let status: &str = row.try_get("status")?;
            if status == "refused" {
                return Err(ChallengeRefusal::Consumed.into());
            }
            if row.try_get::<_, &str>("issuer")? != subject.issuer
                || row.try_get::<_, &str>("subject")? != subject.subject
                || row.try_get::<_, &str>("page")? != page
                || row.try_get::<_, &str>("idem")? != key
            {
                return Err(ChallengeRefusal::BindingMismatch.into());
            }
            let creds = self.login_credentials(locked, subject)?;
            let state = CeremonyState::from_bytes(row.try_get("state")?);
            let digest = Digest::of_bytes(state.as_bytes());
            if digest.as_str() != row.try_get::<_, &str>("digest")? {
                return Err(integrity());
            }
            let binding = read_session_binding(subject, page, self.channel.relying_party())
                .map_err(|_| integrity())?;
            let issued_at = timestamp(row.try_get("issued")?)?;
            let challenge = Challenge::issue(NewChallenge {
                challenge_id: ch.into(),
                challenge_digest: digest,
                ceremony_state: state,
                subject: subject.clone(),
                allowed_credentials: row.try_get("allowed")?,
                binding: binding.clone(),
                issued_at,
                target_expiry: issued_at.plus_seconds(CHALLENGE_TTL_SECONDS),
                idempotency_key: key.into(),
            })?;
            if challenge.expires_at() != timestamp(row.try_get("expires")?)? {
                return Err(integrity());
            }
            let replayed = status == "consumed";
            let assertion = challenge.finish(&self.channel, response, &creds)?;
            let at = if replayed {
                timestamp(row.try_get("accepted")?)?
            } else {
                self.final_ceremony_time(locked)?
            };
            let accepted = assertion.check(&challenge, &binding, key, at)?;
            let credential = accepted.credential_id();
            let hash = Digest::of_bytes(response);
            let ledger_seq = if replayed {
                if row.try_get::<_, &str>("credential")? != credential
                    || row.try_get::<_, &str>("response_digest")? != hash.as_str()
                {
                    return Err(ChallengeRefusal::BindingMismatch.into());
                }
                row.try_get("audit_seq")?
            } else {
                let material = accepted
                    .credential_update()
                    .map(|c| c.public_material.as_slice());
                locked
                    .one(
                        "SELECT writ_ledger.m4_login_commit($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)",
                        &[&ch, &credential, &at.to_string(), &hash.as_str(), &material],
                    )?
                    .try_get(0)?
            };
            let session = ReadSession::from_ledger(
                &LedgerCapability::for_ledger_implementation(),
                ch,
                subject.clone(),
                credential,
                page,
                at,
            );
            let result = CeremonyOutcome {
                result: CeremonyResult::ReadSessionOpened { session },
                ledger_seq,
                replayed,
            };
            Ok(if replayed {
                Finish::Rollback(result)
            } else {
                Finish::Commit(result)
            })
        })
    }

    pub(super) fn stored_request(
        &self,
        locked: &mut Locked<'_, '_>,
        id: &str,
    ) -> Checked<(ApprovalRequest, ApprovalStatus)> {
        let mut ordinary = locked.rows(
            "SELECT * FROM writ_ledger.m4_context($1,$2,$3,$4,$5,$6)",
            &[&id],
        )?;
        let row = match ordinary.pop() {
            Some(row) => row,
            None if id.starts_with("delegated-") => locked
                .rows(
                    "SELECT * FROM writ_ledger.session_approval_display($1,$2,$3,$4,$5,$6)",
                    &[&id],
                )?
                .pop()
                .ok_or(ApprovalCode::RequestUnknown)?,
            None => return Err(ApprovalCode::RequestUnknown.into()),
        };
        let raw: &str = row.try_get("context")?;
        let value = json::parse(raw.as_bytes()).map_err(|_| integrity())?;
        let mut fields = request_from_context(&value).ok_or_else(integrity)?;
        let request = if let Some(lineage) = value
            .get("delegation_chain")
            .filter(|v| v.as_obj().is_some())
        {
            fields.request_id = value
                .get("kernel_reference")
                .and_then(json::Value::as_str)
                .ok_or_else(integrity)?
                .to_owned();
            ApprovalRequest::new(fields).and_then(|r| r.with_session_lineage(lineage))
        } else {
            ApprovalRequest::new(fields)
        }
        .map_err(|_| integrity())?;
        if request.request_id() != id
            || request.fields().tenant_id != self.ledger.binding.tenant()
            || request.fields().project_id != self.ledger.binding.project()
            || canonical(request.context()).map_err(|_| integrity())? != raw
        {
            return Err(integrity());
        }
        Ok((
            request,
            ApprovalStatus::parse(row.try_get("status")?).ok_or_else(integrity)?,
        ))
    }

    /// Read a displayed request under the login, identity and project fences.
    pub fn read_record(
        &self,
        session: &ReadSession,
        target: &ReadTarget,
    ) -> Result<Result<RecordView, ReadRefused>, TxFailure> {
        let signoff = match target {
            ReadTarget::Signoff { signoff_id } => Some(signoff_id),
            ReadTarget::Ceremony(op) => match op.as_ref() {
                CeremonyOp::Signoff { binding, .. } => Some(&binding.signoff_id),
                _ => None,
            },
            _ => None,
        };
        let witnesses = if let Some(id) = signoff {
            match self.signoff_witnesses(&[id]) {
                Ok(group) => group,
                Err(_) => return Ok(Err(ReadRefused)),
            }
        } else {
            Vec::new()
        };
        self.authority_transaction(None, |locked| {
            let row = locked
                .rows(ROW, &[&session.session_id()])?
                .pop()
                .ok_or(ChallengeRefusal::Unknown)?;
            let subject = session.subject();
            let creds = self.login_credentials(locked, subject)?;
            if row.try_get::<_, &str>("status")? != "consumed"
                || row.try_get::<_, &str>("issuer")? != subject.issuer
                || row.try_get::<_, &str>("subject")? != subject.subject
                || row.try_get::<_, &str>("page")? != session.page_session()
                || row.try_get::<_, &str>("credential")? != session.credential_id()
                || timestamp(row.try_get("accepted")?)? != session.issued_at()
                || locked.now < session.issued_at()
                || locked.now >= session.expires_at()
                || !creds.ids().iter().any(|id| id == session.credential_id())
            {
                return Err(ApprovalCode::PermissionMissing.into());
            }
            match target {
                ReadTarget::Signoff { signoff_id } => {
                    return self
                        .signoff_view(locked, subject, signoff_id, None, &witnesses)
                        .map(Finish::Rollback);
                }
                ReadTarget::Ceremony(op) => match op.as_ref() {
                    CeremonyOp::Signoff { binding, .. } => {
                        return self
                            .signoff_view(
                                locked,
                                subject,
                                &binding.signoff_id,
                                Some(op),
                                &witnesses,
                            )
                            .map(Finish::Rollback);
                    }
                    CeremonyOp::Revoke { target, reason } => {
                        let context =
                            self.read_revocation_target(locked, subject, target, reason)?;
                        return Ok(Finish::Rollback(RecordView::Ceremony {
                            op: op.clone(),
                            context,
                        }));
                    }
                    _ => {}
                },
                _ => {}
            }
            let permission = match target {
                ReadTarget::Form { permission } => *permission,
                _ => Permission::Approver,
            };
            let roles = locked.rows(
                "SELECT * FROM writ_ledger.m4_permission_actor($1,$2,$3,$4,$5,$6,$7,$8)",
                &[
                    &subject.issuer,
                    &subject.subject,
                    &permission_text(permission),
                ],
            )?;
            let (roles, tenant, project) = if permission == Permission::Revoker && roles.is_empty()
            {
                let global = locked.rows(
                    "SELECT * FROM writ_ledger.m4_permission_actor($1,$2,$3,$4,$5,$6,$7,$8)",
                    &[&subject.issuer, &subject.subject, &"global_revoker"],
                )?;
                (global, "*", "*")
            } else {
                (
                    roles,
                    self.ledger.binding.tenant(),
                    self.ledger.binding.project(),
                )
            };
            locked.admitted_actor(&roles, subject, tenant, project, permission)?;
            let view = match target {
                ReadTarget::Form { .. } => RecordView::Permitted,
                ReadTarget::ApprovalRequest { request_id } => {
                    let (request, status) = self.stored_request(locked, request_id)?;
                    RecordView::ApprovalRequest {
                        request: Box::new(request),
                        status,
                    }
                }
                ReadTarget::ApprovalInbox { after } => {
                    let mut ids = locked
                        .rows(
                            "SELECT request_id FROM writ_ledger.m4_inbox_ids($1,$2,$3,$4,$5,$6)",
                            &[&after],
                        )?
                        .into_iter()
                        .map(|r| r.try_get::<_, String>(0))
                        .collect::<Result<Vec<_>, _>>()?;
                    let next = if ids.len() == 51 {
                        ids.pop();
                        ids.last().cloned()
                    } else {
                        None
                    };
                    let mut requests = Vec::new();
                    for id in ids {
                        let (request, status) = self.stored_request(locked, &id)?;
                        if status != ApprovalStatus::Pending {
                            return Err(integrity());
                        }
                        if request.fields().created_at <= locked.now
                            && locked.now < request.expires_at()
                        {
                            requests.push(request);
                        }
                    }
                    RecordView::ApprovalInbox { requests, next }
                }
                ReadTarget::Ceremony(op) => {
                    let (id, operation) = match &**op {
                        CeremonyOp::Approve { request_id } => {
                            (request_id, ChallengeOperation::Approve)
                        }
                        CeremonyOp::Deny { request_id } => (request_id, ChallengeOperation::Deny),
                        _ => return Err(ApprovalCode::PermissionMissing.into()),
                    };
                    let (request, _) = self.stored_request(locked, id)?;
                    RecordView::Ceremony {
                        op: op.clone(),
                        context: CeremonyContext {
                            binding: approval_binding(&request, operation),
                            context: request.context().clone(),
                        },
                    }
                }
                _ => return Err(ApprovalCode::PermissionMissing.into()),
            };
            Ok(Finish::Rollback(view))
        })
        .map(|r| r.map_err(|_| ReadRefused))
    }
}
