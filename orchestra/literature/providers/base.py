"""Shared transport and normalization for academic metadata providers."""

from dataclasses import asdict
from datetime import timedelta
from html import unescape
from typing import Protocol

from ..models import Publication, boundary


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
            return [
                asdict(record)
                for record in self.read(response)
                if record.title and record.url and record.year
            ]

        rows = self.http.fetch(self.name, url, params, parse, headers=headers, missing_ok=missing_ok)
        return [p for row in rows if (p := Publication(**row)).eligible(cutoff)]
