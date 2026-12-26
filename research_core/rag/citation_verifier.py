"""Resolve cited passages and compare exact claims without using ranking scores."""

import re

from research_core.manuscript.text import CITE, norm, paragraphs, prose, sentences

from .hybrid_retriever import HybridIndex

_NUMBER = re.compile(r"[+-]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?%?")
_NEGATION = re.compile(r"\b(?:not|no|never|without|cannot|fails?|failed)\b|并非|没有|未能|不能|无法|不")


def _canonical(text):
    text = norm(prose(text))
    # Paired quotation marks around a whole sentence are presentation only.
    # Keep qualifiers, attributions and negation outside a quote in the claim.
    for opening, closing in (('"', '"'), ("“", "”"), ("「", "」"), ("``", "''")):
        if text.startswith(opening) and text.endswith(closing):
            text = text[len(opening) : -len(closing)].strip().rstrip(".!?。！？")
            break
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    text = re.sub(r"(?<=\d)\s+%", "%", text)
    text = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", text)
    return " ".join(text.split())


def _supports(claim, quote):
    """Use verbatim sentence evidence, never infer entailment from topic overlap."""
    target = _canonical(claim)
    if len(target) < 4 or not re.search(r"[^\W\d_]", target):
        return False
    return any(target == _canonical(sentence) for _, sentence in sentences(quote))


def _reason(claim, quote):
    claim, quote = _canonical(claim), _canonical(quote)
    if bool(_NEGATION.search(claim)) != bool(_NEGATION.search(quote)):
        return "polarity_conflict"
    if _NUMBER.search(quote) and not set(_NUMBER.findall(claim)).issubset(_NUMBER.findall(quote)):
        return "numeric_conflict"
    return "review_required"


def claims(sections):
    for section, number, _, _, visible in paragraphs(sections):
        last = ""
        for offset, sentence in sentences(visible):
            claim = prose(sentence)
            for match in CITE.finditer(sentence):
                for key in match[1].split(","):
                    yield {
                        "section": section,
                        "paragraph": number,
                        "claim": claim or last,
                        "cite_key": key.strip(),
                        "start": offset + match.start(1),
                        "end": offset + match.end(1),
                    }
            if claim:
                last = claim


def verify_claim(claim, passages, *, evidence_id=None):
    if not passages:
        return {"exists": False, "supported": False, "evidence": None, "reason": "missing_document"}
    if evidence_id is not None:
        passages = [hit for hit in passages if hit["evidence_id"] == evidence_id]
        if not passages:
            return {"exists": True, "supported": False, "evidence": None, "reason": "stale_evidence"}
    for hit in passages:
        if _supports(claim, hit["text"]):
            return {"exists": True, "supported": True, "evidence": dict(hit), "reason": "text_match"}
    ranked = HybridIndex(passages).rank(claim) if not evidence_id else []
    hit = ranked[0] if ranked else dict(passages[0]) if evidence_id else None
    return {
        "exists": True,
        "supported": False,
        "evidence": hit,
        "reason": _reason(claim, hit["text"]) if hit else "no_matching_passage",
    }
