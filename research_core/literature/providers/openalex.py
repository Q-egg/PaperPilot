import time

from research_core.llm.model_config import setting

from ..http_client import PendingActivation
from ..models import Publication, arxiv_id
from .base import MetadataAPI, clean, last_day, year_of


def abstract_text(index):
    if not index:
        return ""
    positions = [(pos, word) for word, offsets in index.items() for pos in offsets]
    return " ".join(word for _, word in sorted(positions))


class OpenAlex(MetadataAPI):
    name = "openalex"
    anonymous_until = 0.0

    def search(self, query, cutoff):
        key = setting("OPENALEX_API_KEY")
        params = {
            "search": query,
            "filter": "to_publication_date:" + last_day(cutoff),
            "per_page": 10,
            "select": "id,title,doi,publication_year,publication_date,authorships,primary_location,abstract_inverted_index,cited_by_count,is_retracted",
        }
        url = "https://api.openalex.org/works"
        if key and time.monotonic() >= self.anonymous_until:
            try:
                return self.fetch(url, params, cutoff, headers={"Authorization": "Bearer " + key})
            except PendingActivation:
                self.anonymous_until = time.monotonic() + 120
        return self.fetch(url, params, cutoff)

    @staticmethod
    def read(response):
        for item in response.json()["results"]:
            if item.get("is_retracted"):
                continue
            location = item.get("primary_location") or {}
            url = location.get("landing_page_url") or item.get("id")
            source = location.get("source") or {}
            authors = [
                clean((a.get("author") or {}).get("display_name")) for a in item.get("authorships") or []
            ]
            yield Publication(
                "openalex",
                clean(item.get("title")),
                url,
                year_of(item.get("publication_year")),
                tuple(filter(None, authors)),
                abstract_text(item.get("abstract_inverted_index")),
                clean(source.get("display_name")),
                item.get("publication_date") or "",
                item.get("doi"),
                arxiv_id(url),
                item.get("cited_by_count"),
                item.get("id") or "",
                journal=clean(source.get("display_name")) if source.get("type") == "journal" else "",
            )
