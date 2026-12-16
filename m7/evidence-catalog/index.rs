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
    postings: BTreeMap<String, Vec<Posting>>,
    length_norms: Vec<f64>,
    preferences: Vec<(u8, u64)>,
}

#[derive(Debug)]
struct Posting {
    document: u32,
    frequency: u32,
}

#[derive(Clone, Copy, Default)]
struct Score {
    coverage: usize,
    terms: usize,
    bm25: f64,
}

impl Score {
    fn add(&mut self, posting: &Posting, weight: usize, idf: f64, norm: f64) {
        let tf = f64::from(posting.frequency);
        self.bm25 += idf * 2.2 * tf / (tf + norm);
        self.coverage += weight;
        self.terms += 1;
    }
}

// BM25 breaks relevance ties at a millionth before using admitted source
// authority, observation time and digest. Later fields do not break document ties.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
struct Candidate {
    score_micros: u64,
    preference: (u8, u64),
    document: Reverse<usize>,
    coverage: usize,
    terms: usize,
}

impl Candidate {
    fn hit<'a>(self, documents: &[&'a Evidence]) -> AdvisoryMatch<'a> {
        AdvisoryMatch {
            evidence: documents[self.document.0],
            matched_terms: self.terms,
            matched_weight: self.coverage,
            score_micros: self.score_micros,
        }
    }
}

// Reconsider only the leading BM25 results that already fit together. This
// fixed shortlist makes the first hit independent of the caller's count cap.
const PHRASE_SHORTLIST: usize = 5;
const PHRASE_BYTES: usize = 8192;

// ASCII first and last bytes retain their identity under case folding.
// Zero for non-ASCII edges always falls through to exact Unicode matching.
// Collisions in the query mask only cause extra exact lookups.
fn word_edge_bit(word: &str) -> u64 {
    let bytes = word.as_bytes();
    let first = bytes[0];
    let last = bytes[bytes.len() - 1];
    if !first.is_ascii() || !last.is_ascii() {
        return 0;
    }
    let pair = first.to_ascii_lowercase().wrapping_mul(31) ^ last.to_ascii_lowercase();
    1 << (pair % 64)
}

// Reverse query positions keep repeated words from extending a phrase
// twice at a single payload position. Both axes count whole words,
// including stop words, so quotations retain their natural word order.
fn phrase_links(
    bytes: &[u8],
    positions: &BTreeMap<String, Vec<usize>>,
    count: usize,
    max_links: usize,
    ascii_edges: u64,
) -> usize {
    if max_links == 0 {
        return 0;
    }
    let words = |ch: char| !ch.is_alphanumeric();
    let end = bytes.len().min(PHRASE_BYTES);
    let prefix = &bytes[..end];
    let text = match std::str::from_utf8(prefix) {
        Ok(text) => text,
        Err(e) => std::str::from_utf8(&prefix[..e.valid_up_to()]).unwrap(),
    };
    // Ignore a possibly split final word at the scan bound.
    let text = if end < bytes.len() {
        text.rsplit_once(words).map_or("", |(whole, _)| whole)
    } else {
        text
    };
    let mut previous = vec![(0usize, 0usize); count];
    let mut longest = 0;
    for (offset, word) in text.split(words).filter(|w| !w.is_empty()).enumerate() {
        if word_edge_bit(word) & !ascii_edges != 0 {
            continue;
        }
        let lowercase;
        let key = if word
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit())
        {
            word
        } else {
            lowercase = word.to_lowercase();
            &lowercase
        };
        if let Some(indices) = positions.get(key) {
            for &i in indices.iter().rev() {
                let length = if i > 0 && previous[i - 1].0 == offset {
                    previous[i - 1].1 + 1
                } else {
                    1
                };
                previous[i] = (offset + 1, length);
                longest = longest.max(length);
                if length == max_links + 1 {
                    return max_links;
                }
            }
        }
    }
    longest.saturating_sub(1)
}

fn rerank_shortlist(
    query: &str,
    hits: &mut [AdvisoryMatch<'_>],
    query_weight: usize,
    distinct_content_words: usize,
) {
    if hits.len() < 2
        || hits[1..]
            .iter()
            .all(|h| 4 * h.matched_weight < query_weight)
    {
        return;
    }
    let words = |ch: char| !ch.is_alphanumeric();
    let mut positions = BTreeMap::<String, Vec<usize>>::new();
    let mut ascii_edges = 0;
    let mut count = 0;
    for word in query.split(words).filter(|w| !w.is_empty()) {
        let lowercase = word.to_lowercase();
        ascii_edges |= word_edge_bit(&lowercase);
        positions.entry(lowercase).or_default().push(count);
        count += 1;
    }
    if count < 2 {
        return;
    }
    let base_score =
        |hit: &AdvisoryMatch<'_>| hit.score_micros + hit.matched_weight as u64 * 1_000_000;
    // Each missing distinct content term consumes at least one query position
    // outside any exact phrase. Repeated words and stop words remain in count.
    let max_links = |hit: &AdvisoryMatch<'_>| {
        (count - (distinct_content_words - hit.matched_terms)).saturating_sub(1)
    };
    let could_displace = |hit: &AdvisoryMatch<'_>, threshold| {
        hit.matched_weight * 4 >= query_weight
            && (base_score(hit) + 4_000_000 * max_links(hit) as u64) * 5 >= threshold * 6
    };
    if !hits[1..]
        .iter()
        .any(|hit| could_displace(hit, base_score(&hits[0])))
    {
        return;
    }
    let mut scores = [None; PHRASE_SHORTLIST];
    let mut exact_score = |i: usize| {
        *scores[i].get_or_insert_with(|| {
            let hit = &hits[i];
            base_score(hit)
                + 4_000_000
                    * phrase_links(
                        hit.evidence.payload(),
                        &positions,
                        count,
                        max_links(hit),
                        ascii_edges,
                    ) as u64
        })
    };
    let initial = exact_score(0);
    // Defer secondary scans until a qualifying challenger clears the margin.
    if !(1..hits.len())
        .any(|i| could_displace(&hits[i], initial) && exact_score(i) * 5 >= initial * 6)
    {
        return;
    }
    let mut ranked: Vec<_> = hits
        .iter()
        .enumerate()
        .map(|(i, &hit)| (exact_score(i), i, hit))
        .collect();
    ranked.sort_by_key(|&(score, i, _)| (Reverse(score), i));
    // Stronger phrase/coverage evidence must clear a 20% margin before
    // displacing the established BM25 order. Only a full primary may lead.
    let Some(primary) = ranked.iter().position(|&(score, _, hit)| {
        hit.matched_weight * 4 >= query_weight && score * 5 >= initial * 6
    }) else {
        return;
    };
    ranked[..=primary].rotate_right(1);
    for (destination, (_, _, hit)) in hits.iter_mut().zip(ranked) {
        *destination = hit;
    }
}

/// Ranked hits and the selection decisions made by the scoped lexical index.
#[derive(Debug)]
pub struct RetrievalInspection<'a> {
    /// Total weight of distinct query content terms, including unknown terms.
    pub query_weight: Option<usize>,
    /// Weight of the distinct query terms actually present in this selection.
    pub indexed_query_weight: Option<usize>,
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
        let mut postings = BTreeMap::<String, Vec<Posting>>::new();
        let mut lengths = vec![0usize; documents.len()];
        let mut remaining = max_postings;
        for (index, evidence) in documents.iter().enumerate() {
            // A one-shot scan uses all document lengths, even for records with
            // no matching terms. Active generation builds are already verified.
            if query_terms.is_some() && !evidence.has_valid_payload() {
                return Err(CatalogError::Integrity);
            }
            let Ok(text) = std::str::from_utf8(evidence.payload()) else {
                continue;
            };
            let document = u32::try_from(index).map_err(|_| CatalogError::SizeLimit)?;
            for term in lexical_tokens(text) {
                lengths[index] += 1;
                if query_terms.is_some_and(|terms| !terms.contains(&term)) {
                    continue;
                }
                let list = postings.entry(term).or_default();
                // Documents arrive in ID order, so repeat occurrences already
                // have this ID at the tail. Charge each term-document pair once.
                if let Some(last) = list.last_mut().filter(|last| last.document == document) {
                    last.frequency = last
                        .frequency
                        .checked_add(1)
                        .ok_or(CatalogError::SizeLimit)?;
                } else {
                    remaining = remaining.checked_sub(1).ok_or(CatalogError::SizeLimit)?;
                    list.push(Posting {
                        document,
                        frequency: 1,
                    });
                }
            }
        }
        // BM25 with k1=1.2, b=0.75, scoped to precisely these documents.
        let total: usize = lengths.iter().sum();
        let length_norms = lengths
            .into_iter()
            .map(|len| {
                1.2 * (0.25 + 0.75 * len as f64 * documents.len() as f64 / total.max(1) as f64)
            })
            .collect();
        Ok(ActiveLexicalIndex {
            length_norms,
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
                indexed_query_weight: None,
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
        let mut indexed_weight = 0;
        let mut visits = 0usize;
        let mut lists = Vec::with_capacity(query_terms.len());
        for term in &query_terms {
            let postings = self.postings.get(term).map_or(&[][..], Vec::as_slice);
            let weight = 1 + (1 + self.documents.len() / (1 + postings.len())).ilog2() as usize;
            total_weight += weight;
            if !postings.is_empty() {
                indexed_weight += weight;
                visits = visits.saturating_add(postings.len());
                let idf =
                    ((self.documents.len() as f64 + 1.0) / (postings.len() as f64 + 0.5)).ln();
                lists.push((postings, weight, idf));
            }
        }
        let mut sufficient_evidence = false;
        let mut primary: Option<Candidate> = None;
        let collect = |(document, score): (usize, Score)| {
            if score.terms == 0 {
                return None;
            }
            let full_coverage = 4 * score.coverage >= total_weight;
            sufficient_evidence |= full_coverage;
            if self.documents[document].payload().len() > context_bytes
                || !(full_coverage || (score.terms >= 2 && 4 * score.coverage >= indexed_weight))
            {
                return None;
            }
            let candidate = Candidate {
                score_micros: (score.bm25 * 1_000_000.0).round() as u64,
                preference: self.preferences.get(document).copied().unwrap_or_default(),
                document: Reverse(document),
                coverage: score.coverage,
                terms: score.terms,
            };
            if full_coverage {
                primary = Some(primary.map_or(candidate, |best| best.max(candidate)));
            }
            Some(candidate)
        };
        let mut matches = if visits >= self.documents.len() && visits != 0 {
            // Dense queries already traverse at least this many posting IDs.
            let mut scores = vec![Score::default(); self.documents.len()];
            for (postings, weight, idf) in lists {
                for posting in postings {
                    let id = posting.document as usize;
                    scores[id].add(posting, weight, idf, self.length_norms[id]);
                }
            }
            scores
                .into_iter()
                .enumerate()
                .filter_map(collect)
                .collect::<Vec<_>>()
        } else {
            let mut scores = BTreeMap::<_, Score>::new();
            for (postings, weight, idf) in lists {
                for posting in postings {
                    let id = posting.document as usize;
                    scores
                        .entry(id)
                        .or_default()
                        .add(posting, weight, idf, self.length_norms[id]);
                }
            }
            scores.into_iter().filter_map(collect).collect()
        };
        // Additional results can never turn an abstention into an answer.
        if primary.is_none() {
            matches.clear();
        }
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
                        .binary_search_by(|candidate| {
                            self.documents[candidate.document.0]
                                .digest()
                                .as_str()
                                .cmp(id)
                        })
                        .map_err(|_| CatalogError::InvalidQuery)?
                        + 1
                }
            };
            let end = start.saturating_add(limit).min(matches.len());
            candidates.extend(matches[start..end].iter().map(|c| c.hit(&self.documents)));
            if end < matches.len() {
                next_candidate_after = candidates.last().map(|hit| hit.evidence.digest());
            }
        }
        let mut ranked = BinaryHeap::from(matches);
        let mut remaining = context_bytes;
        let mut results = Vec::with_capacity(max_matches.min(ranked.len()));
        if let Some(first) = primary {
            let hit = first.hit(&self.documents);
            remaining -= hit.evidence.payload().len();
            results.push(hit);
            while remaining > 0 && results.len() < max_matches.max(PHRASE_SHORTLIST) {
                let Some(candidate) = ranked.pop() else { break };
                if candidate.document == first.document {
                    continue;
                }
                let hit = candidate.hit(&self.documents);
                if let Some(after) = remaining.checked_sub(hit.evidence.payload().len()) {
                    remaining = after;
                    results.push(hit);
                }
            }
        }
        let shortlist = results.len().min(PHRASE_SHORTLIST);
        rerank_shortlist(
            query,
            &mut results[..shortlist],
            total_weight,
            query_terms.len(),
        );
        results.truncate(max_matches);
        Ok(RetrievalInspection {
            query_weight: Some(total_weight),
            indexed_query_weight: Some(indexed_weight),
            matches: results,
            eligible_candidates: Some(eligible_candidates),
            candidates,
            next_candidate_after,
            abstention,
        })
    }
}

#[cfg(test)]
mod phrase_tests {
    use super::*;

    #[test]
    fn phrase_scan_preserves_word_boundaries_case_folding_and_the_prefix_cap() {
        let mut positions = BTreeMap::<String, Vec<usize>>::new();
        let words = ["alpha", "k", "k", "to", "é"];
        let mut edges = 0;
        for (i, word) in words.iter().enumerate() {
            edges |= word_edge_bit(word);
            positions.entry((*word).to_owned()).or_default().push(i);
        }

        // The Kelvin sign folds to ASCII k. Repeated k still requires two
        // payload words, and a skipped unrelated word interrupts the run.
        for (text, upper_bound, expected) in [
            ("ALPHA K K to É", 4, 4),
            ("ALPHA K K to É", 6, 4),
            ("alpha K to é", 4, 2),
            ("alpha unrelated K to É", 3, 2),
            ("alpha!", 0, 0),
        ] {
            assert_eq!(
                phrase_links(text.as_bytes(), &positions, words.len(), upper_bound, edges),
                expected,
                "{text}",
            );
        }
        let partial = format!("{} k K", " ".repeat(PHRASE_BYTES - 4));
        assert_eq!(
            phrase_links(partial.as_bytes(), &positions, words.len(), 4, edges),
            0
        );
    }
}
