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

"""Produce BibTeX from registered records and check manuscript keys."""

import re


def plain(text):
    symbols = {"\\": r"\textbackslash{}", "^": r"\textasciicircum{}", "~": r"\textasciitilde{}"}
    return "".join(symbols.get(c, "\\" + c if c in "#$%&_{}" else c) for c in " ".join(str(text).split()))


def bibliography(citations):
    entries = []
    for key, paper in sorted(citations.items()):
        if not re.fullmatch("[a-zA-Z0-9_.:+-]{1,160}", key):
            raise ValueError("引用键包含不支持的字符")
        fields = {
            "title": paper["title"],
            "author": " and ".join(paper.get("authors") or []),
            "year": paper.get("year"),
            "howpublished": paper.get("venue"),
            "doi": paper.get("doi"),
        }
        body = ",\n".join("  %s={%s}" % (k, plain(v)) for k, v in fields.items() if v)
        entries.append("@misc{%s,\n%s\n}" % (key, body))
    return "\n\n".join(entries) + "\n"


def validate_citations(latex, citation_map, *, require_citation=False):
    """Reject keys that were not independently verified, including after revisions."""
    active = re.sub(r"(?<!\\)%[^\n]*", "", latex)
    groups = re.findall(
        r"\\(?:cite[a-zA-Z]*|[tT]extcite|parencite|[Cc]ite)\*?(?:\[[^\]]*\])*\s*\{([^{}]+)\}", active
    )
    used = {key.strip() for group in groups for key in group.split(",")}
    unknown = used.difference(citation_map)
    if unknown:
        raise ValueError(f"Unverified citation keys: {sorted(unknown)[:10]}")
    if require_citation and not used:
        raise ValueError("The literature review contained no verified citations.")
