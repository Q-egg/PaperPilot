# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Search public keywords only. Metadata cannot certify a claim in the manuscript."""

from research_core.common.hash_utils import digest
from research_core.runtime.reliability import ContextExecutor

from .deduplicator import group_records
from .http_client import LiteratureHTTP
from .metadata_resolver import MetadataResolver, available
from .models import SearchHit
from .providers import DBLP, Arxiv, Crossref, OpenAlex, Provider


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
        merged = [
            batch[i]
            for i in range(max(map(len, batches), default=0))
            for batch in batches
            if i < len(batch)
        ]
        if not any(p.abstract and p.authors for p in merged):
            merged.extend(available(self.fallback.search, query, cutoff) or [])
        return [SearchHit(tuple(group)) for group in group_records(merged) if group]


def candidate(records):
    """Prefer the published edition, retaining the source of a preprint abstract."""
    priority = {"crossref": 0, "dblp": 1, "s2": 2, "openalex": 3, "arxiv": 4}
    ranked = sorted(records, key=lambda r: (r.is_preprint, not r.venue, priority.get(r.engine, 5)))
    paper = next((r for r in ranked if r.authors), None)
    abstract = next((r for r in ranked if r.abstract.strip()), None)
    if not paper or not abstract:
        return None
    key = "Ref" + digest(paper.identity)[:16]
    counted = next((r for r in ranked if r.citations is not None), None)
    return dict(
        citation_key=key,
        title=paper.title,
        paper_id=paper.identity,
        authors=list(paper.authors),
        year=paper.year,
        doi=next((r.doi for r in ranked if r.doi), ""),
        venue=paper.venue,
        abstract=abstract.abstract[:2000],
        abstract_source=abstract.engine,
        metadata_source=paper.engine,
        citation_count=counted.citations if counted else None,
        url=paper.url,
        verification="metadata_only",
        sources=[{"engine": r.engine, "url": r.url} for r in ranked],
    )


def search_papers(query, limit, cutoff):
    hits = FreePaperSearch().search(query, cutoff)
    resolver = MetadataResolver()
    results = {}
    for hit in hits[:limit]:
        item = candidate(resolver.resolve(hit, cutoff))
        if item:
            results[item["citation_key"]] = item
    return results
