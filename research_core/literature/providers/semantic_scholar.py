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

"""Semantic Scholar verification, independent of candidate discovery and generation."""
import re

from thefuzz import fuzz

from research_core.literature.http_client import LiteratureHTTP
from research_core.literature.models import before_cutoff, normalized_title
from research_core.llm.model_config import setting

_URL = "https://api.semanticscholar.org/graph/v1/paper/search/match"
_FIELDS = "paperId,title,authors,venue,year,abstract,citationCount,journal,publicationDate,externalIds,url"


def s2_title_search(title_query, year_hint=None, cutoff_date=None, *, api_key=None, http=None):
    title = normalized_title(title_query)
    if not title:
        return None
    key = setting("SEMANTIC_SCHOLAR_API_KEY") if api_key is None else api_key
    rows = (http or LiteratureHTTP()).fetch(
        "s2", _URL, {"query": title_query, "fields": _FIELDS},
        lambda response: response.json().get("data") or [],
        headers={"x-api-key": key} if key else {}, missing_ok=True,
    )
    for row in rows:
        if not row.get("paperId") or not row.get("title") or not before_cutoff(row, cutoff_date):
            continue
        other = normalized_title(row["title"])
        # Near-identical titles can refer to different editions, model versions or years.
        if re.findall(r"\d+", title) != re.findall(r"\d+", other):
            continue
        score = fuzz.ratio(title, other)
        if title != other and (len(title) < 25 or score < 94):
            continue
        if year_hint and row.get("year") and abs(row["year"] - year_hint) > 1:
            continue
        return row
    return None
