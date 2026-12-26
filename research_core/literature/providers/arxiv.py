import re
from xml.etree import ElementTree

from ..models import Publication, arxiv_id
from .base import MetadataAPI, clean, year_of


class Arxiv(MetadataAPI):
    name = "arxiv"

    def search(self, query, cutoff):
        words = re.findall(r"[\w-]+", query)
        if not words:
            return []
        useful = [
            w
            for w in words
            if w not in {"a", "an", "the", "of", "all", "is", "in", "on", "and", "to", "for"}
        ]
        terms = " AND ".join(f"all:{word}" for word in (useful or words)[:8])
        if len(words) > 1:
            terms = f'ti:"{" ".join(words)}" OR ({terms})'
        return self.fetch(
            "https://export.arxiv.org/api/query",
            {
                "search_query": terms,
                "start": 0,
                "max_results": 10,
                "sortBy": "relevance",
                "sortOrder": "descending",
            },
            cutoff,
        )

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
                "arxiv",
                field("a:title"),
                "https://arxiv.org/abs/" + ident,
                year_of(published),
                tuple(clean(a.text) for a in entry.findall("a:author/a:name", ns) if a.text),
                field("a:summary"),
                "arXiv",
                published,
                field("x:doi"),
                ident,
            )
