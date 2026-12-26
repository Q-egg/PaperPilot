import re
from urllib.parse import quote

from ..models import Publication, normalized_doi
from .base import MetadataAPI, clean, last_day, year_of


class Crossref(MetadataAPI):
    name = "crossref"
    endpoint = "https://api.crossref.org/works"

    def search(self, query, cutoff):
        return self.fetch(
            self.endpoint,
            {
                "query.bibliographic": query,
                "filter": "until-pub-date:" + last_day(cutoff),
                "rows": 6,
            },
            cutoff,
        )

    def lookup(self, doi, cutoff):
        doi = normalized_doi(doi)
        if not doi or doi.startswith("10.48550/"):
            return []
        return self.fetch(self.endpoint + "/" + quote(doi, safe="/"), {}, cutoff, missing_ok=True)

    @staticmethod
    def read(response):
        message = response.json()["message"]
        for item in message.get("items", [message]):
            doi = normalized_doi(item.get("DOI"))
            if not doi or not item.get("title"):
                continue
            parts = (item.get("published") or item.get("issued") or {}).get("date-parts", [[]])[0]
            if not parts:
                continue
            published = "-".join(f"{x:02}" for x in parts[:3]) if len(parts) >= 3 else ""
            names = [
                clean(a.get("name") or f"{a.get('given', '')} {a.get('family', '')}")
                for a in item.get("author") or []
            ]
            venue = clean((item.get("container-title") or [""])[0])
            abstract = clean(re.sub(r"<[^>]+>", " ", item.get("abstract") or ""))
            yield Publication(
                "crossref",
                clean(item["title"][0]),
                "https://doi.org/" + doi,
                year_of(parts[0]),
                tuple(filter(None, names)),
                abstract,
                venue,
                published,
                doi,
                citations=item.get("is-referenced-by-count"),
                journal=venue if item.get("type") == "journal-article" else "",
            )
