"""Validate model-supplied LaTeX body fragments."""

import re

# The writing and revision agents supply fragments, never a preamble, file inputs or executable commands.
_ALLOWED = frozenset(
    """
cite citep citet citealt citealp citeauthor citeyear citeyearpar ref eqref cref Cref autoref label
emph textbf textit texttt textsc textrm textsf textnormal textsuperscript underline small scriptsize
footnotesize footnote paragraph subparagraph subsection subsubsection noindent par newline ldots
begin end item centering multicolumn multirow hline cline top rule toprule midrule cmidrule bottomrule
caption tabcolsep arraystretch linewidth columnwidth textwidth
frac dfrac tfrac overline underbrace overset underset sqrt text mathbf mathcal mathrm mathbb mathit
mathsf mathnormal boldsymbol operatorname left right cdot times div pm mp sum prod int lim min max
exp log ln sin cos tan det arg sup inf approx sim simeq equiv neq le leq ge geq gt lt in notin ni
subset subseteq supset cap cup setminus emptyset forall exists partial nabla to mapsto rightarrow
leftarrow Rightarrow Leftrightarrow quad qquad space dots cdots vdots ddots ldots ell infty
alpha beta gamma delta epsilon varepsilon zeta eta theta iota kappa lambda mu nu xi pi rho sigma tau
upsilon phi varphi chi psi omega Gamma Delta Theta Lambda Xi Pi Sigma Phi Psi Omega
langle rangle lvert rvert lVert rVert vert Vert hat bar tilde vec dot ddot mathop mathbin
big Big Bigg bigg bigl bigr Bigl Bigr limits nonumber notag ensuremath LaTeX TeX ie eg etal
""".split()
)
_ENVIRONMENTS = frozenset(
    """
itemize enumerate description quote center equation equation* align align* aligned gather gather*
tabular table table* array cases matrix pmatrix bmatrix small
""".split()
)


def validate_fragment(text):
    if not isinstance(text, str) or not text.strip() or "^^" in text or "\0" in text:
        raise ValueError("请检查段落内容。")
    for command in re.findall(r"\\([a-zA-Z@]+)", text):
        if command not in _ALLOWED:
            raise ValueError(f"稿件含未授权的 LaTeX 指令 {command}")
    for env in re.findall(r"\\(?:begin|end)\s*\{([^{}]*)\}", text):
        if env not in _ENVIRONMENTS:
            raise ValueError("请检查 LaTeX 环境。")
