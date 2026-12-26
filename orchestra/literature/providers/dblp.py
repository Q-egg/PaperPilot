import re

from ..models import Publication, arxiv_id
from .base import MetadataAPI, clean, year_of


class DBLP(MetadataAPI):
    name = "dblp"

    def search(self, query, cutoff):
        return self.fetch(
            "https://dblp.org/search/publ/api", {"q": query, "format": "json", "h": 8}, cutoff
        )

    @staticmethod
    def read(response):
        for hit in response.json()["result"]["hits"].get("hit") or []:
            item = hit["info"]
            authors = (item.get("authors") or {}).get("author") or []
            if not isinstance(authors, list):
                authors = [authors]
            names = [clean(a.get("text") if isinstance(a, dict) else a) for a in authors]
            venue = item.get("venue") or ""
            if isinstance(venue, list):
                venue = venue[0]
            yield Publication(
                "dblp",
                clean(item.get("title")).rstrip("."),
                item.get("url"),
                year_of(item.get("year")),
                tuple(re.sub(r" \d{4}$", "", name) for name in names if name),
                venue=clean(venue),
                doi=item.get("doi"),
                arxiv=arxiv_id(item.get("ee")),
                journal=clean(venue) if item.get("type") == "Journal Articles" else "",
            )
