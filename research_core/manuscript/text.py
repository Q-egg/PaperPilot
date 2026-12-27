"""LaTeX-aware text normalization with stable paragraph and citation offsets."""
import re
import unicodedata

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


def normalize_quoted_citations(text):
    """Move a quote's trailing period after its citation in generated text only."""
    visible = active(text)
    for cite in reversed(list(CITE.finditer(visible))):
        closing = re.search(r'''([.。])(["”」]|\x27\x27)[ \t~]*$''', visible[:cite.start()])
        if not closing:
            continue
        tail = visible[cite.end():]
        if tail and not re.match(r"[.。]|[ \t]*(?:\r?\n|$)|\s+[A-Z]", tail):
            continue
        end = cite.end() + int(tail.startswith((".", "。")))
        text = text[:closing.start()] + text[closing.start()+1: cite.end()] + closing[1] + text[end:]
    return text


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
        # A terminal inside a quotation may be followed by its citation.
        if re.match(r'["”」]\s*~?\s*\\(?:cite|textcite|parencite)', text[end:], re.I):
            continue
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
