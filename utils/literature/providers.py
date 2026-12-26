"""Free academic APIs. Adapters translate only metadata from their own service."""
from dataclasses import asdict
from datetime import timedelta
from html import unescape
import re
from typing import Protocol
import time
from urllib.parse import quote
from xml.etree import ElementTree

from utils.model_config import setting
from .transport import PendingActivation
from .records import Publication, arxiv_id, boundary, normalized_doi


class Provider(Protocol):
    def search(self, query: str, cutoff: str) -> list[Publication]: ...


def clean(text):
    return " ".join(unescape(str(text or "")).split())


def last_day(cutoff):
    if not cutoff:
        from datetime import date
        return date.today().isoformat()
    return (boundary(cutoff) - timedelta(days=1)).isoformat()


def year_of(value):
    return int(str(value)[:4]) if str(value)[:4].isdigit() else 0


class MetadataAPI:
    def __init__(self, http):
        self.http = http

    def fetch(self, url, params, cutoff, *, headers=None, missing_ok=False):
        def parse(response):
            return [asdict(record) for record in self.read(response)
                    if record.title and record.url and record.year]

        rows = self.http.fetch(self.name, url, params, parse, headers=headers, missing_ok=missing_ok)
        return [p for row in rows if (p := Publication(**row)).eligible(cutoff)]


class Arxiv(MetadataAPI):
    name = "arxiv"

    def search(self, query, cutoff):
        words = re.findall(r"[\w-]+", query)
        if not words:
            return []
        useful = [w for w in words if w not in {"a", "an", "the", "of", "all", "is", "in", "on", "and", "to", "for"}]
        terms = " AND ".join(f"all:{word}" for word in (useful or words)[:8])
        if len(words) > 1:
            terms = f'ti:"{" ".join(words)}" OR ({terms})'
        return self.fetch("https://export.arxiv.org/api/query", {
            "search_query": terms, "start": 0, "max_results": 10,
            "sortBy": "relevance", "sortOrder": "descending",
        }, cutoff)

    @staticmethod
    def read(response):
        ns = {"a": "http://www.w3.org/2005/Atom", "x": "http://arxiv.org/schemas/atom"}
        feed = ElementTree.fromstring(response.content)
        if feed.tag != "{http://www.w3.org/2005/Atom}feed":
            raise ValueError("Unexpected arXiv response")
        for entry in feed.findall("a:entry", ns):
            def field(tag):
                return clean(entry.findtext(tag, "", ns))
            ident = arxiv_id(field("a:id"))
            if not ident:
                continue
            published = field("a:published")[:10]
            yield Publication(
                "arxiv", field("a:title"), "https://arxiv.org/abs/" + ident, year_of(published),
                tuple(clean(a.text) for a in entry.findall("a:author/a:name", ns) if a.text),
                field("a:summary"), "arXiv", published, field("x:doi"), ident,
            )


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
            "search": query, "filter": "to_publication_date:" + last_day(cutoff),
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
            authors = [clean((a.get("author") or {}).get("display_name"))
                       for a in item.get("authorships") or []]
            yield Publication(
                "openalex", clean(item.get("title")), url, year_of(item.get("publication_year")),
                tuple(filter(None, authors)), abstract_text(item.get("abstract_inverted_index")),
                clean(source.get("display_name")),
                item.get("publication_date") or "", item.get("doi"), arxiv_id(url),
                item.get("cited_by_count"), item.get("id") or "",
                journal=clean(source.get("display_name")) if source.get("type") == "journal" else "",
            )


class DBLP(MetadataAPI):
    name = "dblp"

    def search(self, query, cutoff):
        return self.fetch("https://dblp.org/search/publ/api",
                          {"q": query, "format": "json", "h": 8}, cutoff)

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
                "dblp", clean(item.get("title")).rstrip("."), item.get("url"), year_of(item.get("year")),
                tuple(re.sub(r" \d{4}$", "", name) for name in names if name), venue=clean(venue),
                doi=item.get("doi"), arxiv=arxiv_id(item.get("ee")),
                journal=clean(venue) if item.get("type") == "Journal Articles" else "",
            )


class Crossref(MetadataAPI):
    name = "crossref"
    endpoint = "https://api.crossref.org/works"

    def search(self, query, cutoff):
        return self.fetch(self.endpoint, {
            "query.bibliographic": query, "filter": "until-pub-date:" + last_day(cutoff), "rows": 6,
        }, cutoff)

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
            names = [clean(a.get("name") or f"{a.get('given', '')} {a.get('family', '')}")
                     for a in item.get("author") or []]
            venue = clean((item.get("container-title") or [""])[0])
            abstract = clean(re.sub(r"<[^>]+>", " ", item.get("abstract") or ""))
            yield Publication(
                "crossref", clean(item["title"][0]), "https://doi.org/" + doi, year_of(parts[0]),
                tuple(filter(None, names)), abstract, venue,
                published, doi, citations=item.get("is-referenced-by-count"),
                journal=venue if item.get("type") == "journal-article" else "",
            )
