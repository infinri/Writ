//! Experimental lexical candidate for the frozen offline workload.

use evidence_catalog::{AdvisoryMatch, CatalogError, Evidence};
use std::collections::{BTreeMap, BTreeSet};

pub struct WeightedIndex<'a> {
    entries: Vec<&'a Evidence>,
    postings: BTreeMap<String, Vec<usize>>,
}

impl<'a> WeightedIndex<'a> {
    pub fn new(entries: Vec<&'a Evidence>) -> Self {
        let mut postings = BTreeMap::<_, Vec<_>>::new();
        for (index, evidence) in entries.iter().enumerate() {
            if let Ok(text) = std::str::from_utf8(evidence.payload()) {
                for term in terms(text) {
                    postings.entry(term).or_default().push(index);
                }
            }
        }
        Self { entries, postings }
    }

    pub fn retrieve(
        &self,
        query: &str,
        max_matches: usize,
        context_bytes: usize,
        enforce_cutoff: bool,
    ) -> Result<Vec<AdvisoryMatch<'a>>, CatalogError> {
        if query.len() > 256 {
            return Err(CatalogError::InvalidQuery);
        }
        if max_matches == 0 || context_bytes == 0 {
            return Ok(Vec::new());
        }
        let mut total_weight = 0;
        let mut matches = BTreeMap::<usize, (usize, usize)>::new();
        for term in terms(query) {
            let postings = self.postings.get(&term).map_or(&[][..], Vec::as_slice);
            // Integer log weighting favors rare vocabulary and makes every
            // ranking and cutoff deterministic. Unknown terms still contribute
            // to the total weight used to measure query coverage.
            let weight = 1 + (1 + self.entries.len() / (1 + postings.len())).ilog2() as usize;
            total_weight += weight;
            for &index in postings {
                let (score, count) = matches.entry(index).or_default();
                *score += weight;
                *count += 1;
            }
        }

        // Demand at least one quarter of the weighted query vocabulary from
        // each result. This is an experimental candidate parameter.
        let mut ranked: Vec<_> = matches
            .into_iter()
            .filter_map(|(index, (score, matched_terms))| {
                (!enforce_cutoff || score * 4 >= total_weight).then_some((
                    score,
                    AdvisoryMatch {
                        evidence: self.entries[index],
                        matched_terms,
                    },
                ))
            })
            .collect();
        ranked.sort_by(|(score_a, a), (score_b, b)| {
            score_b
                .cmp(score_a)
                .then_with(|| a.evidence.digest().cmp(b.evidence.digest()))
        });

        let mut remaining = context_bytes;
        Ok(ranked
            .into_iter()
            .filter_map(|(_, hit)| {
                remaining = remaining.checked_sub(hit.evidence.payload().len())?;
                Some(hit)
            })
            .take(max_matches)
            .collect())
    }
}

fn terms(text: &str) -> BTreeSet<String> {
    text.split(|ch: char| !ch.is_alphanumeric())
        .filter(|part| !part.is_empty())
        .map(str::to_lowercase)
        .filter(|term| {
            !matches!(
                term.as_str(),
                "a" | "an"
                    | "and"
                    | "are"
                    | "as"
                    | "at"
                    | "be"
                    | "by"
                    | "can"
                    | "could"
                    | "did"
                    | "do"
                    | "does"
                    | "for"
                    | "from"
                    | "had"
                    | "has"
                    | "have"
                    | "how"
                    | "i"
                    | "in"
                    | "into"
                    | "is"
                    | "it"
                    | "its"
                    | "may"
                    | "of"
                    | "on"
                    | "or"
                    | "our"
                    | "should"
                    | "so"
                    | "than"
                    | "that"
                    | "the"
                    | "their"
                    | "them"
                    | "then"
                    | "there"
                    | "these"
                    | "they"
                    | "this"
                    | "to"
                    | "too"
                    | "use"
                    | "was"
                    | "we"
                    | "were"
                    | "what"
                    | "when"
                    | "where"
                    | "which"
                    | "who"
                    | "will"
                    | "with"
                    | "would"
                    | "you"
                    | "your"
            )
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use evidence_catalog::{Catalog, Observation, Scope};

    const SCOPE: Scope<'_> = Scope {
        tenant: "test",
        project: "test",
    };

    #[test]
    fn retrieval_abstains_on_weak_overlap_and_preserves_byte_budget() {
        let mut catalog = Catalog::new(1024);
        let payloads = [
            "the scheduler locks the transaction ledger",
            "the ledger entry",
            "zipper fastener repair",
        ];
        let digests: Vec<_> = payloads
            .iter()
            .map(|payload| {
                catalog
                    .record(
                        SCOPE,
                        payload.as_bytes().to_vec(),
                        Observation {
                            source_ref: "fixture".to_owned(),
                            observed_at_unix_secs: 0,
                        },
                    )
                    .unwrap()
            })
            .collect();
        let pins: Vec<_> = digests.iter().map(|digest| digest.as_str()).collect();
        let index = WeightedIndex::new(catalog.resolve_all(SCOPE, &pins).unwrap());
        for query in ["what is it", "ledger breakfast calories avocado recipe"] {
            assert!(index.retrieve(query, 3, 1024, true).unwrap().is_empty());
        }

        let no_cutoff = index
            .retrieve("ledger breakfast calories avocado recipe", 3, 1024, false)
            .unwrap();
        assert_eq!(no_cutoff.len(), 2);

        let query = "ledger transaction scheduler";
        let result = index.retrieve(query, 3, 1024, true).unwrap();
        assert_eq!(result[0].evidence.digest(), &digests[0]);
        assert_eq!(result[0].matched_terms, 3);
        let result = index.retrieve(query, 3, payloads[1].len(), true).unwrap();
        assert_eq!(result.len(), 1);
        assert_eq!(result[0].evidence.digest(), &digests[1]);
        assert_eq!(
            index.retrieve(&"é".repeat(129), 3, 1024, true),
            Err(CatalogError::InvalidQuery)
        );
    }
}
