"""Validate identifiers and keep the provenance of each field."""
import logging

from .deduplicator import same_work
from .http_client import LiteratureHTTP, SearchError
from .models import Publication
from .providers import Crossref
from .providers.semantic_scholar import s2_title_search

log = logging.getLogger(__name__)


def available(fetch, *args, **kwargs):
    """Isolate expected provider failures without hiding programming errors."""
    try:
        return fetch(*args, **kwargs)
    except SearchError as exc:
        log.warning("Literature provider unavailable: %s", exc)
        return None


class MetadataResolver:
    """Enrich selected results. Retain the original provider IDs and provenance."""

    def __init__(self, http=None, verify=s2_title_search):
        self.http = http or LiteratureHTTP()
        self.crossref = Crossref(self.http)
        self.verify = verify

    def resolve(self, hit, cutoff):
        records = [p for p in hit.records if p.eligible(cutoff)]
        if not records:
            return []
        primary = records[0]
        doi = next((p.doi for p in records if p.doi and not p.is_preprint), primary.doi)
        if not any(p.engine == "crossref" for p in records):
            if doi:
                extra = available(self.crossref.lookup, doi, cutoff)
            elif not any(p.abstract for p in records):
                extra = available(self.crossref.search, primary.title, cutoff)
            else:
                extra = []
            for p in extra or []:
                if all(same_work(p, other) for other in records):
                    records.append(p)
                    break
        row = available(self.verify, primary.title, cutoff_date=cutoff, http=self.http)
        if row and row.get("year") and row.get("paperId"):
            external = row.get("externalIds") or {}
            record = Publication(
                "s2", row["title"], row.get("url") or "https://www.semanticscholar.org/paper/" + row["paperId"],
                row["year"], tuple(a["name"] for a in row.get("authors") or [] if a.get("name")),
                row.get("abstract") or "", row.get("venue") or (row.get("journal") or {}).get("name") or "",
                row.get("publicationDate") or "", external.get("DOI"), external.get("ArXiv"),
                row.get("citationCount"), row["paperId"],
                journal=(row.get("journal") or {}).get("name") or "",
            )
            if record.eligible(cutoff) and all(same_work(record, p) for p in records):
                records.append(record)
        return records
