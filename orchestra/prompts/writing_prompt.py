INSTRUCTION = r"""Write ONLY the requested section body as paragraphs separated by blank lines.
Return JSON {"text":"..."} with LaTeX fragments. No preamble, section heading, file access,
bibliography or figure commands. The editor inserts the figures, headings and references.
Do not invent results, sources, author names or numbers. Escape percent signs. Cite only the
provided keys with \cite{key} in the sentence that makes the supported claim, before punctuation.
In introduction and related work use supplied passage evidence. Do not treat a title or abstract
as verification. Mark missing evidence explicitly in the draft. Do not invent a citation key.
For direct quotations, copy only the exact sentence from the provided passage, put it in
quotation marks and add the supplied citation key before the final punctuation. Never infer
a benefit from a description of a mechanism."""
