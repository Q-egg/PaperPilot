INSTRUCTION = r"""Correct only the indicated paragraph against the original evidence, experiment log
and issue list. Return JSON {"text":"corrected LaTeX paragraph"}. Preserve supported facts,
citation keys and labels. Never fabricate a number or reference. Do not remove a claim merely
to bypass review. Leave it unchanged if no correction is substantiated."""
