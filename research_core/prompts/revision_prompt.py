INSTRUCTION = r"""Correct only the indicated paragraph against the original evidence, experiment log
and issue list. Return JSON {"text":"corrected LaTeX paragraph"}. Preserve supported facts,
citation keys and labels. Never fabricate a number or reference. Do not remove a claim merely
to bypass review. Keep verbatim quotations in separate sentences without extra claims.
Use only supplied figure labels in \ref{...}. Never substitute a chart average for a measurement.
When edit_scope is section, the original field is the entire affected section. Return that
section in a single paragraph within section_limits. Consolidate repetitions. If the author
requires qualitative prose here, leave the measured values in Experiments only.
When citations are forbidden here, omit only the duplicate quotations and their keys listed
in duplicates_already_cited_in_related. Do not leave their claims as uncited assertions.
Leave the original unchanged if no correction is substantiated."""
