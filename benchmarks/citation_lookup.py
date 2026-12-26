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

"""Cached citation identity lookup used to evaluate metadata matches."""

from research_core.literature.metadata_resolver import available
from research_core.literature.models import normalized_title
from research_core.literature.paper_search_service import FreePaperSearch
from research_core.literature.providers.semantic_scholar import s2_title_search


class CitationLookup:
    def __init__(self, *, search=None, api_key=None):
        self.title_ids = {}
        self.search = search or FreePaperSearch()
        self.api_key = api_key

    def fetch_paper_id(self, paper_title: str) -> dict | None:
        """Resolve a title once per evaluator, even when the enrichment API is offline."""
        key = normalized_title(paper_title or "")
        if not key:
            return None
        if key in self.title_ids:
            return self.title_ids[key]
        record = available(s2_title_search, paper_title, api_key=self.api_key)
        if record:
            result = {"fetched_paper_id": record["paperId"], "fetched_paper_title": record["title"]}
        else:
            matches = [
                hit
                for hit in self.search.search(paper_title, "")
                if any(normalized_title(p.title) == key for p in hit.records)
            ]
            if len(matches) != 1:
                return None
            best = matches[0].records[0]
            result = {"fetched_paper_id": best.identity, "fetched_paper_title": best.title}
        self.title_ids[key] = result
        return result
