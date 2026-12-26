"""Free-source orchestration. No model SDK, private prompts or ranking logic."""
from orchestra.reliability import ContextExecutor
from dataclasses import dataclass
import logging
from typing import Protocol

from utils.literature.providers import Arxiv, Crossref, DBLP, OpenAlex, Provider
from utils.literature.records import Publication, group_records, same_work
from utils.literature.transport import LiteratureHTTP, SearchError
from utils.scholar_utils import s2_title_search

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class SearchHit:
    records: tuple[Publication, ...]

    def summary(self):
        """Only send bibliographic previews to the ranker."""
        primary = self.records[0]
        return {
            "title": primary.title, "year": primary.year,
            "authors": primary.authors[:4], "venue": primary.venue,
            "sources": [p.engine for p in self.records],
            "snippet": next((p.abstract[:600] for p in self.records if p.abstract), ""),
        }


class PaperSearch(Protocol):
    def search(self, query: str, cutoff: str) -> list[SearchHit]: ...


def available(fetch, *args, **kwargs):
    """Isolate expected provider failures without hiding programming errors."""
    try:
        return fetch(*args, **kwargs)
    except SearchError as exc:
        log.warning("Literature provider unavailable: %s", exc)
        return None


class FreePaperSearch:
    def __init__(self, http=None, providers: list[Provider] | None = None, fallback=None):
        http = http or LiteratureHTTP()
        self.providers = providers if providers is not None else [Arxiv(http), OpenAlex(http), DBLP(http)]
        self.fallback = fallback or Crossref(http)

    def search(self, query: str, cutoff: str) -> list[SearchHit]:
        query = " ".join(query.split()).casefold()
        if not query:
            return []
        with ContextExecutor(max_workers=3) as pool:
            jobs = [pool.submit(available, source.search, query, cutoff) for source in self.providers]
            batches = [job.result() or [] for job in jobs]
        # Mix providers in relevance order rather than burying later providers.
        merged = [batch[i] for i in range(max(map(len, batches), default=0))
                  for batch in batches if i < len(batch)]
        if not any(p.abstract and p.authors for p in merged):
            merged.extend(available(self.fallback.search, query, cutoff) or [])
        return [SearchHit(tuple(group)) for group in group_records(merged) if group]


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
