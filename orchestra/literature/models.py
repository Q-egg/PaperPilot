"""Bibliographic identity and publication dates shared by search and verification."""
import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from urllib.parse import unquote


def normalized_title(value):
    return re.sub(r"[\W_]+", " ", unicodedata.normalize("NFKC", value).casefold()).strip()


def normalized_doi(value):
    value = unquote(str(value or "")).strip().lower()
    value = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", value)
    return value if re.fullmatch(r"10\.\d{4,9}/[^\s]+", value) else ""


def arxiv_id(value):
    value = re.sub(r"^(?:https?://(?:www\.)?arxiv.org/(?:abs|pdf)/|arxiv:|10.48550/arxiv\.)",
                   "", str(value or "").strip().lower())
    match = re.fullmatch(r"(\d{4}\.\d{4,5}|[a-z.-]+/\d{7})(?:v\d+)?(?:\.pdf)?", value)
    return match.group(1) if match else ""


def boundary(cutoff):
    return date.fromisoformat(cutoff + "-01" if len(cutoff) == 7 else cutoff)


def before_cutoff(record, cutoff):
    if not cutoff:
        return True
    limit = boundary(cutoff)
    try:
        if record.get("publicationDate"):
            return date.fromisoformat(record["publicationDate"]) < limit
        return int(record["year"]) < limit.year
    except (KeyError, TypeError, ValueError):
        return False


@dataclass(frozen=True)
class Publication:
    engine: str
    title: str
    url: str
    year: int
    authors: tuple[str, ...] = ()
    abstract: str = ""
    venue: str = ""
    published: str = ""
    doi: str = ""
    arxiv: str = ""
    citations: int | None = None
    identifier: str = ""
    journal: str = ""

    def __post_init__(self):
        object.__setattr__(self, "authors", tuple(self.authors))
        object.__setattr__(self, "doi", normalized_doi(self.doi))
        object.__setattr__(self, "arxiv", arxiv_id(self.arxiv) or arxiv_id(self.doi))

    def eligible(self, cutoff):
        return bool(self.title and self.url and self.year and before_cutoff(
            {"publicationDate": self.published, "year": self.year}, cutoff
        ))

    @property
    def identity(self):
        if self.doi and not arxiv_id(self.doi):
            return "doi:" + self.doi
        if self.arxiv:
            return "arxiv:" + self.arxiv
        return self.identifier or self.url

    @property
    def is_preprint(self):
        return self.engine == "arxiv" or bool(arxiv_id(self.doi)) or self.venue.lower() in {"corr", "arxiv"}


@dataclass(frozen=True)
class SearchHit:
    records: tuple[Publication, ...]
