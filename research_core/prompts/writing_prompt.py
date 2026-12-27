INSTRUCTION = r"""Write ONLY the requested section body as paragraphs separated by blank lines.
Return JSON {"text":"..."} with LaTeX fragments. No preamble, section heading, file access,
bibliography or figure commands. The editor inserts the figures, headings and references.
Do not invent results, sources, author names or numbers. Escape percent signs. Cite only the
provided keys with \cite{key} in the sentence that makes the supported claim, before punctuation.
In introduction and related work use supplied passage evidence where citations are permitted.
Do not treat a title or abstract
as verification. Mark missing evidence explicitly in the draft. Do not invent a citation key.
For direct quotations, copy only the exact sentence from the provided passage, put it in
quotation marks and add the supplied citation key before the final punctuation. Never infer
a benefit from a description of a mechanism. Never prefix or append interpretation to a
quoted sentence. Put any separately substantiated commentary in a different sentence.
Keep method names exactly as logged. Do not assume an experimental system implements a
mechanism named by a source. Use \ref{...} only with a supplied figure label, never an
inferred ID. Without a supplied label, do not refer to a figure.
The section_limits fields constrain the ENTIRE section, across all paragraphs. Count
sentences before returning. Where a maximum is set, use a single compact paragraph.
If only Related Work may cite, do not quote sources or use any citation commands elsewhere,
including the introduction. In Related Work, let each cited sentence stand alone without a lead-in.
Follow these limits even if the outline is longer. Use chart summaries for checks only.
Report a derived statistic only if requested, with its metric and aggregation scope."""
