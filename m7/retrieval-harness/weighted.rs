//! Experimental lexical candidate for the frozen offline workload.

use evidence_catalog::{AdvisoryMatch, CatalogError, Evidence};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Clone, Copy)]
pub enum Mode {
    Coverage,
    NoCutoff,
    Bm25,
    Frequency,
    CoverageFrequency,
    FrequencyInflection,
    FrequencyInflectionFallback,
    FrequencyOrderedPairs,
    FrequencyDocumentTitle,
    FrequencyAdmittedDocumentTitle,
}

impl Mode {
    fn uses_document_titles(self) -> bool {
        matches!(
            self,
            Self::FrequencyDocumentTitle | Self::FrequencyAdmittedDocumentTitle
        )
    }

    fn uses_ordered_pairs(self) -> bool {
        matches!(self, Self::FrequencyOrderedPairs) || self.uses_document_titles()
    }
}

#[derive(Clone, Copy)]
#[cfg_attr(test, derive(Debug, PartialEq, Eq))]
struct Posting {
    index: usize,
    count: usize,
}

struct OrderedPairIndex {
    term_ids: BTreeMap<String, usize>,
    postings: BTreeMap<(usize, usize), Vec<usize>>,
}

impl OrderedPairIndex {
    fn pairs<'a>(&'a self, text: &'a str, mode: Mode) -> impl Iterator<Item = (usize, usize)> + 'a {
        let mut previous = None;
        terms(text, mode).filter_map(move |term| {
            let next = self.term_ids.get(&term).copied();
            let pair = previous.zip(next);
            previous = next;
            pair
        })
    }
}

pub struct WeightedIndex<'a> {
    entries: Vec<&'a Evidence>,
    postings: BTreeMap<String, Vec<Posting>>,
    inflection_fallback: Option<BTreeMap<String, Vec<Posting>>>,
    ordered_pairs: Option<OrderedPairIndex>,
    bm25_lengths: Option<Vec<f64>>,
    document_titles: Option<BTreeMap<String, Vec<usize>>>,
    mode: Mode,
}

impl<'a> WeightedIndex<'a> {
    pub fn new(entries: Vec<&'a Evidence>, mode: Mode) -> Self {
        let postings = Self::build_postings(&entries, mode);
        let bm25_lengths = matches!(mode, Mode::Bm25).then(|| {
            let mut lengths = vec![0usize; entries.len()];
            for term in postings.values() {
                for posting in term {
                    lengths[posting.index] += posting.count;
                }
            }
            let total: usize = lengths.iter().sum();
            lengths
                .into_iter()
                .map(|length| {
                    // k1 * (1 - b + b * document_length / average_length),
                    // with k1=1.2 and b=0.75 fixed for every cohort.
                    1.2 * (0.25 + 0.75 * length as f64 * entries.len() as f64 / total.max(1) as f64)
                })
                .collect()
        });
        let inflection_fallback = matches!(
            mode,
            Mode::FrequencyInflectionFallback
                | Mode::FrequencyOrderedPairs
                | Mode::FrequencyDocumentTitle
                | Mode::FrequencyAdmittedDocumentTitle
        )
        .then(|| Self::folded_overrides(&postings));
        let ordered_pairs = mode
            .uses_ordered_pairs()
            .then(|| Self::build_ordered_pairs(&entries, mode, &postings));
        let document_titles = mode
            .uses_document_titles()
            .then(|| Self::build_document_titles(&entries, mode));
        Self {
            entries,
            postings,
            inflection_fallback,
            ordered_pairs,
            document_titles,
            bm25_lengths,
            mode,
        }
    }

    fn build_document_titles(entries: &[&Evidence], mode: Mode) -> BTreeMap<String, Vec<usize>> {
        let mut titles = BTreeMap::<_, Vec<usize>>::new();
        for (document, entry) in entries.iter().enumerate() {
            let Ok(text) = std::str::from_utf8(entry.payload()) else {
                continue;
            };
            // A bounded scan for an initial ATX level-one heading.
            let Some(title) = text
                .lines()
                .skip(1)
                .take(40)
                .find_map(|line| line.strip_prefix("# "))
            else {
                continue;
            };
            for term in terms(title, mode).collect::<BTreeSet<_>>() {
                titles.entry(term).or_default().push(document);
            }
        }
        titles
    }

    fn build_ordered_pairs(
        entries: &[&Evidence],
        mode: Mode,
        postings: &BTreeMap<String, Vec<Posting>>,
    ) -> OrderedPairIndex {
        let mut index = OrderedPairIndex {
            term_ids: postings.keys().cloned().zip(0..).collect(),
            postings: BTreeMap::new(),
        };
        let mut pairs = BTreeMap::<_, Vec<usize>>::new();
        for (document, entry) in entries.iter().enumerate() {
            let Ok(text) = std::str::from_utf8(entry.payload()) else {
                continue;
            };
            for pair in index.pairs(text, mode) {
                let documents = pairs.entry(pair).or_default();
                if documents.last() != Some(&document) {
                    documents.push(document);
                }
            }
        }
        index.postings = pairs;
        index
    }

    fn build_postings(entries: &[&Evidence], mode: Mode) -> BTreeMap<String, Vec<Posting>> {
        let mut postings = BTreeMap::<_, Vec<Posting>>::new();
        for (index, evidence) in entries.iter().enumerate() {
            if let Ok(text) = std::str::from_utf8(evidence.payload()) {
                for term in terms(text, mode) {
                    let term_postings = postings.entry(term).or_default();
                    if let Some(previous) =
                        term_postings.last_mut().filter(|item| item.index == index)
                    {
                        previous.count += 1;
                        if !matches!(mode, Mode::Bm25) {
                            previous.count = previous.count.min(4);
                        }
                    } else {
                        term_postings.push(Posting { index, count: 1 });
                    }
                }
            }
        }
        postings
    }

    fn folded_overrides(
        primary: &BTreeMap<String, Vec<Posting>>,
    ) -> BTreeMap<String, Vec<Posting>> {
        // The primary index has already folded plurals. Verb folding can
        // merge terms, so combine their capped counts once per document.
        let mut folded = BTreeMap::<_, Vec<Posting>>::new();
        for (term, postings) in primary {
            let stem = verb_stem(term);
            if stem != term {
                // Suppress the original term unless another term folds into it.
                folded.entry(term.clone()).or_default();
                folded
                    .entry(stem.to_owned())
                    .or_default()
                    .extend_from_slice(postings);
            }
        }
        for (term, postings) in &mut folded {
            if verb_stem(term) == term {
                if let Some(primary_postings) = primary.get(term) {
                    postings.extend_from_slice(primary_postings);
                }
            }
            postings.sort_unstable_by_key(|posting| posting.index);
            postings.dedup_by(|duplicate, previous| {
                if duplicate.index != previous.index {
                    return false;
                }
                previous.count = (previous.count + duplicate.count).min(4);
                true
            });
        }
        folded
    }

    pub fn retrieve(
        &self,
        query: &str,
        max_matches: usize,
        context_bytes: usize,
    ) -> Result<Vec<AdvisoryMatch<'a>>, CatalogError> {
        if query.len() > 256 {
            return Err(CatalogError::InvalidQuery);
        }
        if max_matches == 0 || context_bytes == 0 {
            return Ok(Vec::new());
        }
        let primary = self.rank(None, self.mode, query, max_matches, context_bytes);
        if let Some(postings) = self
            .inflection_fallback
            .as_ref()
            .filter(|_| primary.is_empty())
        {
            return Ok(self.rank(
                Some(postings),
                Mode::FrequencyInflection,
                query,
                max_matches,
                context_bytes,
            ));
        }
        Ok(primary)
    }

    fn rank(
        &self,
        overrides: Option<&BTreeMap<String, Vec<Posting>>>,
        mode: Mode,
        query: &str,
        max_matches: usize,
        context_bytes: usize,
    ) -> Vec<AdvisoryMatch<'a>> {
        let mut total_weight = 0;
        let mut matches = BTreeMap::<usize, (usize, usize, f64)>::new();
        let mut deferred_title_scores = BTreeMap::<usize, usize>::new();
        let use_frequency = matches!(
            mode,
            Mode::Frequency
                | Mode::CoverageFrequency
                | Mode::FrequencyInflection
                | Mode::FrequencyInflectionFallback
                | Mode::FrequencyOrderedPairs
                | Mode::FrequencyDocumentTitle
                | Mode::FrequencyAdmittedDocumentTitle
        );
        let vocabulary: BTreeSet<_> = terms(query, mode).collect();
        for term in vocabulary {
            let postings = overrides
                .and_then(|overrides| overrides.get(&term))
                .or_else(|| self.postings.get(&term))
                .map_or(&[][..], Vec::as_slice);
            // Integer log weighting favors rare vocabulary and makes every
            // ranking and cutoff deterministic. Unknown terms still contribute
            // to the total weight used to measure query coverage.
            let weight = 1 + (1 + self.entries.len() / (1 + postings.len())).ilog2() as usize;
            total_weight += weight;
            let bm25 = self.bm25_lengths.as_ref().map(|lengths| {
                let idf = ((self.entries.len() as f64 + 1.0) / (postings.len() as f64 + 0.5)).ln();
                (lengths, idf)
            });
            for posting in postings {
                let (coverage, count, score) = matches.entry(posting.index).or_default();
                *coverage += weight;
                *count += 1;
                if let Some((lengths, idf)) = bm25 {
                    let tf = posting.count as f64;
                    *score += idf * 2.2 * tf / (tf + lengths[posting.index]);
                    continue;
                }
                // Repetition gives a bounded ranking boost and no extra coverage.
                let boost = if use_frequency {
                    8 - 8 / posting.count
                } else {
                    0
                };
                *score += (weight * (16 + boost)) as f64;
            }
            if let Some(documents) = self
                .document_titles
                .as_ref()
                .filter(|_| mode.uses_document_titles())
                .and_then(|titles| titles.get(&term))
            {
                for document in documents {
                    if let Some((_, _, score)) = matches.get_mut(document) {
                        match mode {
                            Mode::FrequencyDocumentTitle => *score += (weight * 16) as f64,
                            _ => {
                                *deferred_title_scores.entry(*document).or_default() += weight * 16
                            }
                        }
                    }
                }
            }
        }
        if let Some(index) = self
            .ordered_pairs
            .as_ref()
            .filter(|_| mode.uses_ordered_pairs())
        {
            let pairs: BTreeSet<_> = index.pairs(query, mode).collect();
            for documents in pairs.iter().filter_map(|pair| index.postings.get(pair)) {
                for document in documents {
                    if let Some((_, _, score)) = matches.get_mut(document) {
                        *score += 16.0;
                    }
                }
            }
        }

        // Demand at least one quarter of the weighted query vocabulary from
        // each result. This is an experimental candidate parameter.
        let mut ranked: Vec<_> = matches
            .into_iter()
            .filter_map(|(index, (coverage, matched_terms, score))| {
                let admitted = match mode {
                    Mode::NoCutoff => true,
                    Mode::Coverage | Mode::CoverageFrequency => coverage * 4 >= total_weight,
                    Mode::Frequency
                    | Mode::Bm25
                    | Mode::FrequencyInflection
                    | Mode::FrequencyInflectionFallback
                    | Mode::FrequencyOrderedPairs
                    | Mode::FrequencyDocumentTitle
                    | Mode::FrequencyAdmittedDocumentTitle => {
                        coverage * 4 >= total_weight || matched_terms >= 3
                    }
                };
                admitted.then_some((
                    score,
                    deferred_title_scores.get(&index).copied().unwrap_or(0),
                    AdvisoryMatch {
                        evidence: self.entries[index],
                        matched_terms,
                    },
                ))
            })
            .collect();
        ranked.sort_by(|(score_a, _, a), (score_b, _, b)| {
            score_b
                .total_cmp(score_a)
                .then_with(|| a.evidence.digest().cmp(b.evidence.digest()))
        });

        let mut remaining = context_bytes;
        let mut selected: Vec<_> = ranked
            .into_iter()
            .filter(|(_, _, hit)| {
                let Some(after) = remaining.checked_sub(hit.evidence.payload().len()) else {
                    return false;
                };
                remaining = after;
                true
            })
            .take(max_matches)
            .collect();
        if matches!(mode, Mode::FrequencyAdmittedDocumentTitle) {
            // A title match can change the order of results, with no cost to
            // the evidence already selected by the count and byte budgets.
            selected.sort_by(|(score_a, title_a, a), (score_b, title_b, b)| {
                (score_b + *title_b as f64)
                    .total_cmp(&(score_a + *title_a as f64))
                    .then_with(|| a.evidence.digest().cmp(b.evidence.digest()))
            });
        }
        selected.into_iter().map(|(_, _, hit)| hit).collect()
    }
}

fn terms(text: &str, mode: Mode) -> impl Iterator<Item = String> + '_ {
    let normalize_plurals = matches!(
        mode,
        Mode::Bm25
            | Mode::Frequency
            | Mode::FrequencyInflection
            | Mode::FrequencyInflectionFallback
            | Mode::FrequencyOrderedPairs
            | Mode::FrequencyDocumentTitle
            | Mode::FrequencyAdmittedDocumentTitle
    );
    let normalize_verbs = matches!(mode, Mode::FrequencyInflection);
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
        .map(move |mut term| {
            if normalize_plurals && term.is_ascii() {
                if term.len() > 5 && term.ends_with("ies") {
                    term.truncate(term.len() - 3);
                    term.push('y');
                } else if term.len() > 4
                    && term.ends_with('s')
                    && !["ss", "us", "is"]
                        .iter()
                        .any(|suffix| term.ends_with(suffix))
                {
                    term.pop();
                }
            }
            if normalize_verbs {
                term.truncate(verb_stem(&term).len());
            }
            term
        })
}

fn verb_stem(term: &str) -> &str {
    if term.is_ascii() {
        if term.len() > 6 && term.ends_with("ing") {
            return &term[..term.len() - 3];
        }
        if term.len() > 5 && term.ends_with("ed") {
            return &term[..term.len() - 2];
        }
    }
    term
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
    fn bm25_uses_uncapped_term_frequency_and_scoped_document_lengths() {
        let mut catalog = Catalog::new(1024);
        let payloads = [
            "repair repair repair repair repair info",
            "repair repair repair repair info info",
            "repair repair repair repair info info info info",
        ];
        let digests: Vec<_> = payloads
            .iter()
            .map(|text| {
                catalog
                    .record(
                        SCOPE,
                        text.as_bytes().to_vec(),
                        Observation {
                            source_ref: "fixture".to_owned(),
                            observed_at_unix_secs: 0,
                        },
                    )
                    .unwrap()
            })
            .collect();
        let pins: Vec<_> = digests.iter().map(|digest| digest.as_str()).collect();
        let index = WeightedIndex::new(catalog.resolve_all(SCOPE, &pins).unwrap(), Mode::Bm25);
        let hits = index.retrieve("repair", 3, 1024).unwrap();
        for (hit, expected) in hits.iter().zip(&digests) {
            assert_eq!(hit.evidence.digest(), expected);
        }
        assert_eq!(hits.len(), 3);
        assert_eq!(
            index.postings["repair"].iter().map(|p| p.count).max(),
            Some(5)
        );
    }

    #[test]
    fn fallback_postings_equal_a_direct_inflection_index() {
        let mut catalog = Catalog::new(1024);
        let payloads = [
            "redirect redirected redirected redirecting redirecting redirects",
            "redirected migration policies testing testinged tested",
            "redirecting redirects décorating and",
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
        let entries = catalog.resolve_all(SCOPE, &pins).unwrap();
        let direct = WeightedIndex::build_postings(&entries, Mode::FrequencyInflection);
        let candidate = WeightedIndex::new(entries, Mode::FrequencyInflectionFallback);
        let overrides = candidate.inflection_fallback.unwrap();
        assert!(!overrides.contains_key("migration"));
        let mut reconstructed = candidate.postings;
        for (term, postings) in overrides {
            if postings.is_empty() {
                reconstructed.remove(&term);
            } else {
                reconstructed.insert(term, postings);
            }
        }
        assert_eq!(reconstructed, direct);
    }

    #[test]
    fn inflection_mode_uses_the_same_normalization_for_query_and_postings() {
        let mut catalog = Catalog::new(1024);
        let digest = catalog
            .record(
                SCOPE,
                b"handlers redirect after a rollback".to_vec(),
                Observation {
                    source_ref: "fixture".into(),
                    observed_at_unix_secs: 0,
                },
            )
            .unwrap();
        let entries = catalog.resolve_all(SCOPE, &[digest.as_str()]).unwrap();
        let query = "redirected";
        let prior = WeightedIndex::new(entries.clone(), Mode::Frequency);
        let inflection = WeightedIndex::new(entries.clone(), Mode::FrequencyInflection);
        let fallback = WeightedIndex::new(entries, Mode::FrequencyInflectionFallback);
        assert!(prior.retrieve(query, 1, 1024).unwrap().is_empty());
        let hits = inflection.retrieve(query, 1, 1024).unwrap();
        assert_eq!(hits[0].evidence.digest(), &digest);
        assert!(inflection.retrieve(query, 1, 2).unwrap().is_empty());
        assert_eq!(fallback.retrieve(query, 1, 1024).unwrap(), hits);
        assert!(fallback.retrieve(query, 1, 2).unwrap().is_empty());
        let exact_query = "redirected rollback";
        let exact = prior.retrieve(exact_query, 1, 1024).unwrap();
        assert_eq!(exact[0].matched_terms, 1);
        assert_eq!(
            inflection.retrieve(exact_query, 1, 1024).unwrap()[0].matched_terms,
            2
        );
        assert_eq!(fallback.retrieve(exact_query, 1, 1024).unwrap(), exact);
    }

    #[test]
    fn ordered_pairs_prefer_matching_order_without_admitting_weak_overlap() {
        let mut catalog = Catalog::new(1024);
        let digests: Vec<_> = ["ledger repair", "repair ledger"]
            .into_iter()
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
        let ordered = WeightedIndex::new(
            catalog
                .resolve_all(SCOPE, &[digests[0].as_str(), digests[1].as_str()])
                .unwrap(),
            Mode::FrequencyOrderedPairs,
        );
        let pairs = ordered.ordered_pairs.as_ref().unwrap();
        let pair = (pairs.term_ids["ledger"], pairs.term_ids["repair"]);
        assert_eq!(pairs.postings[&pair], [0]);
        assert_eq!(
            pairs.pairs("ledger unknown repair", ordered.mode).count(),
            0
        );
        let hits = ordered.retrieve("ledger repair", 2, 1024).unwrap();
        assert_eq!(hits[0].evidence.digest(), &digests[0]);
        assert_eq!(hits[1].evidence.digest(), &digests[1]);
        let fallback = ordered.retrieve("ledgered repairing", 2, 1024).unwrap();
        assert_eq!(fallback[0].evidence.digest(), &digests[1]);
        assert_eq!(fallback[1].evidence.digest(), &digests[0]);
        assert!(ordered
            .retrieve("unknown diet ledger art drink nutrition", 2, 1024)
            .unwrap()
            .is_empty());
        assert!(ordered.retrieve("ledger repair", 2, 10).unwrap().is_empty());
    }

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
        let index = WeightedIndex::new(catalog.resolve_all(SCOPE, &pins).unwrap(), Mode::Coverage);
        for query in ["what is it", "ledger breakfast calories avocado recipe"] {
            assert!(index.retrieve(query, 3, 1024).unwrap().is_empty());
        }

        let no_cutoff =
            WeightedIndex::new(catalog.resolve_all(SCOPE, &pins).unwrap(), Mode::NoCutoff)
                .retrieve("ledger breakfast calories avocado recipe", 3, 1024)
                .unwrap();
        assert_eq!(no_cutoff.len(), 2);

        let query = "ledger transaction scheduler";
        let result = index.retrieve(query, 3, 1024).unwrap();
        assert_eq!(result[0].evidence.digest(), &digests[0]);
        assert_eq!(result[0].matched_terms, 3);
        let result = index.retrieve(query, 3, payloads[1].len()).unwrap();
        assert_eq!(result.len(), 1);
        assert_eq!(result[0].evidence.digest(), &digests[1]);
        assert_eq!(
            index.retrieve(&"é".repeat(129), 3, 1024),
            Err(CatalogError::InvalidQuery)
        );
    }

    #[test]
    fn document_title_bonus_only_reranks_admitted_markdown() {
        let mut catalog = Catalog::new(1024);
        let payloads = [
            "docs/first.md\n# Ledger\n\nRecovery steps",
            "docs/second.md\n# Maintenance\n\nLedger ledger ledger recovery steps",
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
        let entries = catalog.resolve_all(SCOPE, &pins).unwrap();
        let reference = WeightedIndex::new(entries.clone(), Mode::FrequencyOrderedPairs);
        let candidate = WeightedIndex::new(entries.clone(), Mode::FrequencyDocumentTitle);
        let admitted = WeightedIndex::new(entries, Mode::FrequencyAdmittedDocumentTitle);
        assert_eq!(
            reference.retrieve("ledger", 2, 1024).unwrap()[0]
                .evidence
                .digest(),
            &digests[1]
        );
        assert_eq!(
            candidate.retrieve("ledger", 2, 1024).unwrap()[0]
                .evidence
                .digest(),
            &digests[0]
        );
        assert_eq!(
            admitted.retrieve("ledger", 2, 1024).unwrap(),
            candidate.retrieve("ledger", 2, 1024).unwrap()
        );
        for (count, bytes) in [(1, 1024), (2, payloads[1].len())] {
            assert_eq!(
                admitted.retrieve("ledger", count, bytes).unwrap(),
                reference.retrieve("ledger", count, bytes).unwrap()
            );
            assert_eq!(
                candidate.retrieve("ledger", count, bytes).unwrap()[0]
                    .evidence
                    .digest(),
                &digests[0]
            );
        }
        assert!(candidate
            .retrieve("ledger daffodil avocado avalanche breakfast", 2, 1024)
            .unwrap()
            .is_empty());
    }

    #[test]
    fn frequency_normalization_recovers_three_terms_without_counting_repetition_as_coverage() {
        let mut catalog = Catalog::new(1024);
        let payloads = [
            "handler migration policies",
            "handlers handlers handlers migration policies policies policies",
            "handler handler handler handler handler handler handler",
        ];
        let digests: Vec<_> = payloads
            .iter()
            .map(|payload| {
                catalog
                    .record(
                        SCOPE,
                        payload.as_bytes().to_vec(),
                        Observation {
                            source_ref: "fixture".into(),
                            observed_at_unix_secs: 0,
                        },
                    )
                    .unwrap()
            })
            .collect();
        let pins: Vec<_> = digests.iter().map(|digest| digest.as_str()).collect();
        let entries = catalog.resolve_all(SCOPE, &pins).unwrap();
        let index = WeightedIndex::new(entries.clone(), Mode::Frequency);
        let query = "handlers migrations policy avalanche bamboo citrus daffodil elm forest granite heather iris juniper kale linen";
        let hits = index.retrieve(query, 3, 1024).unwrap();
        assert_eq!(hits.len(), 2);
        assert_eq!(hits[0].matched_terms, 3);
        assert_eq!(hits[0].evidence.digest(), &digests[1]);
        assert_eq!(hits[1].evidence.digest(), &digests[0]);
        assert!(index.retrieve(query, 3, 10).unwrap().is_empty());

        let coverage = WeightedIndex::new(entries.clone(), Mode::Coverage);
        let reranked = WeightedIndex::new(entries, Mode::CoverageFrequency);
        assert!(reranked.retrieve(query, 3, 1024).unwrap().is_empty());
        for limit in [10, 1024] {
            for query in ["handler migration policies", "handler", "unrelated"] {
                let admitted = coverage.retrieve(query, 3, limit).unwrap();
                let hits = reranked.retrieve(query, 3, limit).unwrap();
                assert_eq!(admitted.is_empty(), hits.is_empty());
            }
        }
        let hits = reranked.retrieve("migration policies", 3, 1024).unwrap();
        assert_eq!(hits[0].evidence.digest(), &digests[1]);
    }
}
