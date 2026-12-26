"""Shared project scope and source offsets for offline quality checks."""
import hashlib
import json
from contextlib import closing, contextmanager
from pathlib import Path
import re
import sqlite3
import unicodedata


def digest(*parts):
    data = json.dumps(parts, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


class ProjectStore:
    def __init__(self, root, user, project):
        if any(not isinstance(x, str) or not x.strip() for x in (user, project)):
            raise ValueError("A user and project are both required.")
        self.scope = digest(user, project)
        directory = Path(root) / "quality"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = directory / (self.scope + ".sqlite")

    @contextmanager
    def connect(self, *, write=False):
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db


CITE = re.compile(r"\\(?:cite[a-z]*|textcite|parencite|autocite|footcite|supercite|"
                  r"smartcite|fullcite|citeauthor)\*?(?:\s*\[[^\]]*\])*\s*\{([^{}]*)\}", re.I)
REF = re.compile(r"\\(?:[cC]ref|[aA]utoref|(?:eq|page|name|v)?ref)\*?\s*\{([^{}]+)\}")
LABEL = re.compile(r"\\label\s*\{([^{}]+)\}")
GRAPHIC = re.compile(r"\\includegraphics\*?(?:\s*\[[^\]]*\])?\s*\{([^{}]+)\}")
_BREAK = re.compile(r"\r?\n[ \t]*\r?\n(?:[ \t]*\r?\n)*")
_SENTENCE_END = re.compile(r"[。！？!?]+|[.](?=\s|$)")
_INACTIVE = re.compile(
    r"\\begin\{(verbatim\*?|lstlisting|comment)\}.*?\\end\{\1\}|"
    r"\\verb\*?([^a-zA-Z\s]).*?\2|(?<![\\\d])%[^\n]*", re.S
)
_STRUCTURE = re.compile(
    r"\\(?:[a-z]*section|paragraph|begin|end|title|author|input|bibliography|"
    r"bibliographystyle)\*?(?:\[[^\]]*\])?\s*\{[^{}]*\}"
)


def active(text):
    """Ignore comments and verbatim samples without shifting edit positions."""
    return _INACTIVE.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), text)


def paragraphs(sections):
    """Yield the section, one-based paragraph, start offset, original text and active text."""
    for section, text in sections.items():
        if not isinstance(text, str):
            raise ValueError("Each section must be a string.")
        visible = active(text)
        start = number = 0
        for end in [*_BREAK.finditer(text), None]:
            stop = end.start() if end else len(text)
            block = text[start:stop]
            if block.strip():
                number += 1
                yield section, number, start, block, visible[start:stop]
            if end:
                start = end.end()


def sentences(text):
    """Split on sentence boundaries, keeping decimals and citation options intact."""
    masked = CITE.sub(lambda m: " " * len(m[0]), text)
    start = 0
    for match in _SENTENCE_END.finditer(masked):
        end = match.end()
        if re.search(r"\b(?:al|vs|figs?|eq|e\.g|i\.e|dr|prof)\.$", masked[start:end], re.I):
            continue
        yield start, text[start:end]
        start = end
    if start < len(text):
        yield start, text[start:]


def prose(text):
    for command in (CITE, REF, LABEL, GRAPHIC, _STRUCTURE):
        text = command.sub(" ", text)
    text = re.sub(r"\\(?:textbf|textit|emph|textrm|text|mathrm|underline|caption)\b", "", text)
    text = re.sub(r"\\([%&_#$])", r"\1", text).translate(str.maketrans("~{}$", "    "))
    return " ".join(text.split()).strip(" ,;:，；：。.!?！？")


def norm(text):
    return unicodedata.normalize("NFKC", text).casefold().replace("−", "-")
