use super::{
    rank_within_budget, terms, AdvisoryMatch, Catalog, CatalogError, Evidence, GenerationError,
    Scope, MAX_QUERY_BYTES,
};
use std::collections::BTreeMap;

/// Reusable advisory index over the verified active evidence in one scope.
/// It borrows the catalog so its results cannot outlive the pinned snapshot.
#[derive(Debug)]
pub struct ActiveLexicalIndex<'a> {
    revision: u64,
    documents: Vec<&'a Evidence>,
    postings: BTreeMap<String, Vec<u32>>,
}

impl Catalog {
    /// Verify and index the exact active generation. The posting limit counts
    /// distinct term-document pairs across the index.
    pub fn index_active(
        &self,
        scope: Scope<'_>,
        max_postings: usize,
    ) -> Result<ActiveLexicalIndex<'_>, GenerationError> {
        let (revision, documents) = self.active_evidence(scope)?;
        let mut postings = BTreeMap::<String, Vec<u32>>::new();
        let mut remaining = max_postings;
        for (index, evidence) in documents.iter().enumerate() {
            let Ok(text) = std::str::from_utf8(evidence.payload()) else {
                continue;
            };
            let document = u32::try_from(index).map_err(|_| CatalogError::SizeLimit)?;
            let vocabulary = terms(text);
            remaining = remaining
                .checked_sub(vocabulary.len())
                .ok_or(CatalogError::SizeLimit)?;
            for term in vocabulary {
                postings.entry(term).or_default().push(document);
            }
        }
        Ok(ActiveLexicalIndex {
            revision,
            documents,
            postings,
        })
    }
}

impl<'a> ActiveLexicalIndex<'a> {
    pub fn revision(&self) -> u64 {
        self.revision
    }

    /// Rank candidates in the pinned generation using the baseline lexical
    /// score and apply the same count and original-payload byte budgets.
    pub fn retrieve(
        &self,
        query: &str,
        max_matches: usize,
        context_bytes: usize,
    ) -> Result<Vec<AdvisoryMatch<'a>>, CatalogError> {
        if query.len() > MAX_QUERY_BYTES {
            return Err(CatalogError::InvalidQuery);
        }
        if max_matches == 0 || context_bytes == 0 {
            return Ok(Vec::new());
        }

        let query_terms = terms(query);
        let lists = || {
            query_terms
                .iter()
                .filter_map(|term| self.postings.get(term))
        };
        let visits = lists().fold(0_usize, |visits, list| visits.saturating_add(list.len()));
        let collect = |document, matched_terms| {
            let evidence: &Evidence = self.documents[document];
            (matched_terms != 0 && evidence.payload().len() <= context_bytes).then_some(
                AdvisoryMatch {
                    evidence,
                    matched_terms,
                },
            )
        };
        let matches = if visits >= self.documents.len() && visits != 0 {
            // Dense queries already traverse at least this many posting IDs.
            // An indexed counter avoids a tree lookup for each visit.
            let mut scores = vec![0_usize; self.documents.len()];
            for &document in lists().flatten() {
                scores[document as usize] += 1;
            }
            scores
                .into_iter()
                .enumerate()
                .filter_map(|(document, count)| collect(document, count))
                .collect()
        } else {
            let mut scores = BTreeMap::new();
            for &document in lists().flatten() {
                if self.documents[document as usize].payload().len() <= context_bytes {
                    *scores.entry(document as usize).or_default() += 1;
                }
            }
            scores
                .into_iter()
                .filter_map(|(document, count)| collect(document, count))
                .collect()
        };
        Ok(rank_within_budget(matches, max_matches, context_bytes))
    }
}
