"""Split a PDF into text passages, preserving page numbers and section headings."""

import re

_HEADING = re.compile(
    r"(?:[0-9]+(?:\.[0-9]+)*[.)、]?\s+|[IVX]+[.]\s+|第[一二三四五六七八九十\d]+[章节]\s*)"
    r"[^\n。.!?！？,，]{1,88}|"
    r"abstract|introduction|background|related work|methods?|methodology|experiments?|"
    r"evaluation|results(?: and discussion)?|discussion|conclusions?|references|"
    r"摘要|引言|研究背景|相关工作|方法|实验|实验结果|结果与讨论|讨论|结论|参考文献",
    re.I,
)


def passages(document):
    by_page = {page: title for _, title, page in document.get_toc() if page > 0}
    section = ""
    for page_no, page in enumerate(document, 1):
        section = by_page.get(page_no, section)
        for block in page.get_text("blocks", sort=True):
            if block[6] != 0:
                continue
            lines = []
            for line in block[4].splitlines():
                line = line.strip()
                if not line:
                    continue
                heading = _HEADING.fullmatch(line.rstrip(":："))
                if heading or sum(map(len, lines)) + len(line) > 1200:
                    if lines:
                        yield page_no, section, "\n".join(lines)
                        lines = []
                if heading:
                    section = line
                elif not (line == str(page_no) and (block[1] < 30 or block[3] > page.rect.height - 30)):
                    lines.append(line)
            if lines:
                yield page_no, section, "\n".join(lines)
