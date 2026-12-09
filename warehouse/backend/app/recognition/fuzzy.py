"""Optional fuzzy candidate generator (RapidFuzz, MIT). Never automatic: its candidates are CANDIDATE at most.

Compares the folded title phrase with every alias phrase of the canonical vocabulary (canonical_rules.LEX) and the
lexicon targets. Used where no rule names a function, and in the CP-01 method comparison.
"""
from __future__ import annotations

from app.recognition.normalize import fold

THRESHOLD = 88


class FuzzyMatcher:
    def __init__(self, threshold=THRESHOLD, scorer="token_set_ratio"):
        from rapidfuzz import fuzz, process  # optional dependency: imported only when fuzzy matching is enabled
        from app.services.canonical_rules import LEX

        self.process = process
        self.scorer = getattr(fuzz, scorer)
        self.scorer_name = scorer
        self.threshold = threshold
        self.choices, self.targets = [], []
        for phrase, rules in LEX.items():
            ids = {r["type_id"] for r in rules}
            if len(ids) == 1 and phrase:
                self.choices.append(fold(phrase))
                self.targets.append(next(iter(ids)))

    def best(self, text):
        hit = self.process.extractOne(fold(text), self.choices, scorer=self.scorer, score_cutoff=self.threshold)
        if not hit:
            return None
        phrase, score, i = hit
        return dict(type_id=self.targets[i], phrase=phrase, score=round(score, 1), scorer=self.scorer_name)
