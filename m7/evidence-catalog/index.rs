use super::{
    lexical_tokens, terms, AdvisoryMatch, Catalog, CatalogError, Evidence, GenerationError, Scope,
    MAX_QUERY_BYTES,
};
use std::cmp::Reverse;
use std::collections::{BTreeMap, BTreeSet, BinaryHeap};

/// Source references and inclusive observation times selected by the trusted
/// retrieval launcher. An empty selection excludes every observation.
#[derive(Debug, Default)]
pub struct SourceWindows(BTreeMap<String, SourceWindow>);

#[derive(Debug)]
struct SourceWindow {
    first: u64,
    last: u64,
    authority_rank: u8,
}

impl SourceWindows {
    pub fn insert(&mut self, source: &str, first: u64, last: u64) -> Result<(), CatalogError> {
        self.insert_ranked(source, first, last, 0)
    }

    /// Relative rank explicitly assigned by the trusted source-policy publisher.
    pub fn insert_ranked(
        &mut self,
        source: &str,
        first: u64,
        last: u64,
        authority_rank: u8,
    ) -> Result<(), CatalogError> {
        if source.trim().is_empty()
            || source.len() > super::MAX_SOURCE_REF_BYTES
            || first > last
            || self.0.contains_key(source)
        {
            return Err(CatalogError::InvalidObservation);
        }
        self.0.insert(
            source.to_owned(),
            SourceWindow {
                first,
                last,
                authority_rank,
            },
        );
        Ok(())
    }

    pub fn entries(&self) -> impl Iterator<Item = (&str, u64, u64)> {
        self.0
            .iter()
            .map(|(source, window)| (source.as_str(), window.first, window.last))
    }

    /// Whether the authenticated source/time selection admits this particular observation.
    pub fn admits(&self, observation: &super::Observation) -> bool {
        self.preference(observation).is_some()
    }

    fn preference(&self, obs: &super::Observation) -> Option<(u8, u64)> {
        let window = self.0.get(&obs.source_ref)?;
        (window.first..=window.last)
            .contains(&obs.observed_at_unix_secs)
            .then_some((window.authority_rank, obs.observed_at_unix_secs))
    }

    /// Return the admitted observation used for ranking and inspection.
    pub fn preferred_observation<'a>(
        &self,
        evidence: &'a Evidence,
    ) -> Option<&'a super::Observation> {
        evidence
            .observations()
            .iter()
            .filter_map(|obs| Some((self.preference(obs)?, obs)))
            .max_by_key(|(preference, _)| *preference)
            .map(|(_, obs)| obs)
    }
}

/// Reusable advisory index over the verified active evidence in one scope.
/// It borrows the catalog so its results cannot outlive the pinned snapshot.
#[derive(Debug)]
pub struct ActiveLexicalIndex<'a> {
    revision: u64,
    documents: Vec<&'a Evidence>,
    postings: BTreeMap<String, Vec<u32>>,
    preferences: Vec<(u8, u64)>,
}

/// Ranked hits and the selection decisions made by the scoped lexical index.
#[derive(Debug)]
pub struct RetrievalInspection<'a> {
    /// Total weight of distinct query content terms, including unknown terms.
    pub query_weight: Option<usize>,
    pub matches: Vec<AdvisoryMatch<'a>>,
    /// Candidates meeting weighted query coverage whose payload fits the context cap.
    /// No candidates are evaluated when either output budget is zero.
    pub eligible_candidates: Option<usize>,
    /// Requested portion of the eligible candidates in digest order.
    pub candidates: Vec<AdvisoryMatch<'a>>,
    pub next_candidate_after: Option<&'a writ_kernel::json::Digest>,
    pub abstention: Option<&'static str>,
}

impl Catalog {
    /// Verify and index the exact active generation. The posting limit counts
    /// distinct term-document pairs across the index.
    pub fn index_active(
        &self,
        scope: Scope<'_>,
        max_postings: usize,
    ) -> Result<ActiveLexicalIndex<'_>, GenerationError> {
        self.index_selected(scope, max_postings, None)
    }

    pub(super) fn index_selected(
        &self,
        scope: Scope<'_>,
        max_postings: usize,
        windows: Option<&SourceWindows>,
    ) -> Result<ActiveLexicalIndex<'_>, GenerationError> {
        let (revision, mut documents) = self.active_evidence(scope)?;
        if let Some(windows) = windows {
            documents.retain(|evidence| {
                evidence
                    .observations()
                    .iter()
                    .any(|obs| windows.admits(obs))
            });
        }
        let mut index = ActiveLexicalIndex::build(revision, documents, max_postings, None)?;
        if let Some(windows) = windows {
            index.preferences = index
                .documents
                .iter()
                .map(|evidence| {
                    evidence
                        .observations()
                        .iter()
                        .filter_map(|obs| windows.preference(obs))
                        .max()
                        .ok_or(CatalogError::Unavailable)
                })
                .collect::<Result<_, _>>()?;
        }
        Ok(index)
    }
}

impl<'a> ActiveLexicalIndex<'a> {
    pub(super) fn build(
        revision: u64,
        mut documents: Vec<&'a Evidence>,
        max_postings: usize,
        query_terms: Option<&BTreeSet<String>>,
    ) -> Result<Self, CatalogError> {
        // Lower document IDs win score ties, in the same digest order as the scan.
        documents.sort_unstable_by(|first, second| first.digest.cmp(&second.digest));
        let mut postings = BTreeMap::<String, Vec<u32>>::new();
        let mut remaining = max_postings;
        for (index, evidence) in documents.iter().enumerate() {
            let Ok(text) = std::str::from_utf8(evidence.payload()) else {
                continue;
            };
            let document = u32::try_from(index).map_err(|_| CatalogError::SizeLimit)?;
            let mut needs_verification = query_terms.is_some();
            for term in lexical_tokens(text) {
                if query_terms.is_some_and(|terms| !terms.contains(&term)) {
                    continue;
                }
                if needs_verification {
                    if !evidence.has_valid_payload() {
                        return Err(CatalogError::Integrity);
                    }
                    needs_verification = false;
                }
                let list = postings.entry(term).or_default();
                // Documents arrive in ID order, so repeat occurrences already
                // have this ID at the tail. Charge each term-document pair once.
                if list.last() != Some(&document) {
                    remaining = remaining.checked_sub(1).ok_or(CatalogError::SizeLimit)?;
                    list.push(document);
                }
            }
        }
        Ok(ActiveLexicalIndex {
            revision,
            documents,
            postings,
            preferences: Vec::new(),
        })
    }

    pub fn size(&self) -> (usize, usize) {
        (
            self.documents.len(),
            self.postings.values().map(Vec::len).sum(),
        )
    }

    pub fn revision(&self) -> u64 {
        self.revision
    }

    pub(super) fn selected_document(&self, digest: &str) -> Result<&'a Evidence, CatalogError> {
        let index = self
            .documents
            .binary_search_by(|record| record.digest.as_str().cmp(digest))
            .map_err(|_| CatalogError::Unavailable)?;
        Ok(self.documents[index])
    }

    /// Browse the exact selected generation and source windows in digest order.
    /// Continuations start after a document in this same selection.
    pub(super) fn page(
        &self,
        after: Option<&str>,
        limit: usize,
    ) -> Result<(&[&'a Evidence], bool), CatalogError> {
        if limit == 0 {
            return Err(CatalogError::InvalidQuery);
        }
        let start = match after {
            None => 0,
            Some(after) => {
                self.documents
                    .binary_search_by(|record| record.digest.as_str().cmp(after))
                    .map_err(|_| CatalogError::InvalidQuery)?
                    + 1
            }
        };
        let end = start.saturating_add(limit).min(self.documents.len());
        Ok((&self.documents[start..end], end < self.documents.len()))
    }

    /// Rank candidates in the pinned generation using weighted vocabulary coverage
    /// and apply the count and original-payload byte budgets.
    pub fn retrieve(
        &self,
        query: &str,
        max_matches: usize,
        context_bytes: usize,
    ) -> Result<Vec<AdvisoryMatch<'a>>, CatalogError> {
        Ok(self.inspect(query, max_matches, context_bytes)?.matches)
    }

    /// Inspect the same scoring and selection used by advisory retrieval.
    pub fn inspect(
        &self,
        query: &str,
        max_matches: usize,
        context_bytes: usize,
    ) -> Result<RetrievalInspection<'a>, CatalogError> {
        self.inspect_page(query, max_matches, context_bytes, None)
    }

    pub(super) fn inspect_page(
        &self,
        query: &str,
        max_matches: usize,
        context_bytes: usize,
        page: Option<(Option<&str>, usize)>,
    ) -> Result<RetrievalInspection<'a>, CatalogError> {
        if page.is_some_and(|(_, limit)| limit == 0 || limit > max_matches) {
            return Err(CatalogError::InvalidQuery);
        }
        if query.len() > MAX_QUERY_BYTES {
            return Err(CatalogError::InvalidQuery);
        }
        if max_matches == 0 || context_bytes == 0 {
            return Ok(RetrievalInspection {
                query_weight: None,
                matches: Vec::new(),
                eligible_candidates: None,
                candidates: Vec::new(),
                next_candidate_after: None,
                abstention: Some(if max_matches == 0 {
                    "match_limit_zero"
                } else {
                    "context_budget_zero"
                }),
            });
        }

        let query_terms = terms(query);
        // Unknown terms count against confidence. Weights use only documents in
        // the pinned, source-filtered selection and never a global vocabulary.
        let mut total_weight = 0;
        let mut visits = 0usize;
        let mut lists = Vec::with_capacity(query_terms.len());
        for term in &query_terms {
            let postings = self.postings.get(term).map_or(&[][..], Vec::as_slice);
            let weight = 1 + (1 + self.documents.len() / (1 + postings.len())).ilog2() as usize;
            total_weight += weight;
            visits = visits.saturating_add(postings.len());
            lists.push((postings, weight));
        }
        let mut sufficient_evidence = false;
        let collect = |(document, (weight, count)): (usize, (usize, usize))| {
            // Both products are bounded by MAX_QUERY_BYTES and the u32 document limit.
            if count == 0 || 4 * weight < total_weight {
                return None;
            }
            sufficient_evidence = true;
            (self.documents[document].payload().len() <= context_bytes).then_some((
                weight,
                self.preferences.get(document).copied().unwrap_or_default(),
                Reverse(document),
                count,
            ))
        };
        let matches = if visits >= self.documents.len() && visits != 0 {
            // Dense queries already traverse at least this many posting IDs.
            let mut scores = vec![(0, 0); self.documents.len()];
            for (postings, weight) in lists {
                for &document in postings {
                    let score = &mut scores[document as usize];
                    score.0 += weight;
                    score.1 += 1;
                }
            }
            scores
                .into_iter()
                .enumerate()
                .filter_map(collect)
                .collect::<Vec<_>>()
        } else {
            let mut scores = BTreeMap::<_, (usize, usize)>::new();
            for (postings, weight) in lists {
                for &document in postings {
                    let score = scores.entry(document as usize).or_default();
                    score.0 += weight;
                    score.1 += 1;
                }
            }
            scores.into_iter().filter_map(collect).collect()
        };
        let eligible_candidates = matches.len();
        let abstention = if visits == 0 {
            Some("no_matching_terms")
        } else if !sufficient_evidence {
            Some("insufficient_evidence")
        } else if matches.is_empty() {
            Some("no_payload_fits")
        } else {
            None
        };
        // Both score collectors iterate in document ID (digest) order.
        // Copy only the requested page before the heap consumes the scores.
        let mut candidates = Vec::new();
        let mut next_candidate_after = None;
        if let Some((after, limit)) = page {
            let start = match after {
                None => 0,
                Some(id) => {
                    matches
                        .binary_search_by(|(_, _, Reverse(doc), _)| {
                            self.documents[*doc].digest().as_str().cmp(id)
                        })
                        .map_err(|_| CatalogError::InvalidQuery)?
                        + 1
                }
            };
            let end = start.saturating_add(limit).min(matches.len());
            candidates.extend(matches[start..end].iter().map(
                |&(matched_weight, _, Reverse(id), matched_terms)| AdvisoryMatch {
                    evidence: self.documents[id],
                    matched_terms,
                    matched_weight,
                },
            ));
            if end < matches.len() {
                next_candidate_after = candidates.last().map(|hit| hit.evidence.digest());
            }
        }
        let mut ranked = BinaryHeap::from(matches);
        let mut remaining = context_bytes;
        let mut results = Vec::with_capacity(max_matches.min(ranked.len()));
        while remaining > 0 && results.len() < max_matches {
            let Some((matched_weight, _, Reverse(document), matched_terms)) = ranked.pop() else {
                break;
            };
            let evidence = self.documents[document];
            if let Some(after) = remaining.checked_sub(evidence.payload().len()) {
                remaining = after;
                results.push(AdvisoryMatch {
                    evidence,
                    matched_terms,
                    matched_weight,
                });
            }
        }
        Ok(RetrievalInspection {
            query_weight: Some(total_weight),
            matches: results,
            eligible_candidates: Some(eligible_candidates),
            candidates,
            next_candidate_after,
            abstention,
        })
    }
}
