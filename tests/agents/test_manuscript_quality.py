"""Quality gates for source fragments, chart summaries, author instructions and local edits."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock

from research_core.agents.fact_check_agent import FactCheckAgent
from research_core.agents.revision_agent import RevisionAgent, _duplicates, _preserves_section
from research_core.agents.writing_agent import WritingAgent
from research_core.figures.chart_validator import Measurements
from research_core.manuscript import compose
from research_core.manuscript.figure_refs import figure_context, resolve_figure_refs
from research_core.manuscript.quality import author_limits, grounded_title, sentence_count
from research_core.manuscript.text import normalize_quoted_citations
from research_core.rag.citation_verifier import claims, verify_claim


LOG = "Atlas accuracy: 82%\nLuna accuracy: 91%"
SOURCE = "Selection activates a subset of experts."
FIG = {
    "figure_id": "accuracy", "path": "/tmp/synthetic-chart.png", "caption": "Reported accuracy.",
    "chart": {"labels": ["Atlas", "Luna"], "series": [{"name": "Accuracy", "values": [82, 91]}]},
    "summaries": [{"count": 2, "mean": 86.5, "median": 86.5}],
}


def passage(text=SOURCE):
    return {"text": text, "title": "Mechanisms", "doc_id": "Note", "evidence_id": "sample",
            "page": 2, "section": "Background", "ordinal": 1}


class QuoteTests(unittest.TestCase):
    def test_quoted_paragraphs_count_each_sentence_and_keep_keys(self):
        old = r'"First sentence." \cite{A}' + "\n\n" + r'"Second sentence." \cite{B}' + "\n\nThird. Fourth."
        expected = r'"First sentence" \cite{A}.' + "\n\n" + r'"Second sentence" \cite{B}.' + "\n\nThird. Fourth."
        self.assertEqual(normalize_quoted_citations(old), expected)
        self.assertEqual(normalize_quoted_citations(expected), expected)
        self.assertEqual(sentence_count(old), 4)
        self.assertEqual(sentence_count(expected), 4)
        self.assertEqual(normalize_quoted_citations(r'“引述。”\cite{Key}。'), r'“引述”\cite{Key}。')
        self.assertEqual([row["cite_key"] for row in claims({"related": expected})], ["A", "B"])

    def test_adjacent_quotes_are_bound_to_their_own_keys(self):
        text = r'Two sources state "First assertion" \cite{A}, and "Second assertion" \cite{B}.'
        a, b = claims({"introduction": text})
        self.assertEqual((a["adjacent_quote"], b["adjacent_quote"]), ("First assertion", "Second assertion"))
        for record in (a, b):
            hit = verify_claim(record["claim"], [passage(record["adjacent_quote"])],
                               adjacent_quote=record["adjacent_quote"])
            self.assertTrue(hit["quote_supported"])
            self.assertFalse(hit["supported"])
        self.assertFalse(verify_claim(a["claim"], [passage(b["adjacent_quote"])],
                                      adjacent_quote=a["adjacent_quote"])["supported"])

    def test_only_verified_duplicates_can_be_omitted_with_placement_constraint(self):
        old = r'"First assertion" \cite{Note}.'
        row = dict(section="introduction", cite_key="Note", claim="First assertion", reason="text_match",
                   supported=True)
        for related in [dict(row, section="related", claim="Other assertion"),
                        dict(row, section="related", supported=False)]:
            self.assertEqual(_duplicates([row, related], "introduction"), [])
        duplicates = _duplicates([row, dict(row, section="related")], "introduction")
        self.assertTrue(_preserves_section(old, "Only the research question.", "", False, duplicates))
        self.assertFalse(_preserves_section(old, "First assertion.", "", False, duplicates))
        self.assertFalse(_preserves_section(old, "Only the research question.", "", False, []))

    def test_neutral_attribution_is_supported_but_not_an_added_claim(self):
        for prefix in ("The paper states that ", "The authors report: ", "原文指出："):
            result = verify_claim(prefix + '“' + SOURCE + '”', [passage()])
            self.assertTrue(result["supported"])
            self.assertEqual(result["reason"], "attributed_quote")
        for text in ('This improves performance and the note states "' + SOURCE + '"',
                     '"' + SOURCE + '" therefore cost is lower'):
            result = verify_claim(text, [passage()])
            self.assertFalse(result["supported"])
            self.assertTrue(result["quote_supported"])
            self.assertEqual(result["reason"], "context_review_required")

    def test_negation_ambiguous_or_stale_quotes_are_not_approved(self):
        for text in ('Never "' + SOURCE + '"', '"Selection activates all experts."',
                     'The study states "' + SOURCE + '" and "Costs are lower."'):
            self.assertFalse(verify_claim(text, [passage()])["supported"])
        self.assertEqual(verify_claim('The paper reports "' + SOURCE + '"', [passage()],
                                      evidence_id="gone")["reason"], "stale_evidence")

    def test_chinese_quote_punctuation_preserves_key_offsets(self):
        text = r"原文指出：“选择机制仅激活部分专家。”\cite{Note}。"
        row, = claims({"related": text})
        self.assertEqual(text[row["start"]:row["end"]], "Note")
        self.assertTrue(verify_claim(row["claim"], [passage("选择机制仅激活部分专家。")])["supported"])


class FigureTests(unittest.TestCase):
    def test_tex_only_formats_bare_figure_references_and_cited_quotes(self):
        text = (r'The chart in \ref{fig:accuracy} agrees with Figure~\ref{fig:auto0}. '
                r'See \cref{fig:auto0}. "A source" \cite{Key}. % See \ref{fig:auto0}')
        results = {"write": {"method": {"text": text}}, "outline": {"title": "Report"},
                   "plot": {"figures": [FIG]}, "search": {}}
        body = compose(results, {"template": "cvpr2025", "language": "en"}, draft=True)
        self.assertIn(r"in Figure~\ref{fig:auto0} agrees with Figure~\ref{fig:auto0}", body)
        self.assertIn(r"See \cref{fig:auto0}. ``A source'' \cite{Key}. % See \ref{fig:auto0}", body)
        self.assertEqual(results["write"]["method"]["text"], text)

    def test_resolve_each_figure_at_actual_output_position(self):
        figures = [{"figure_id": "first", "path": "x.png"}, FIG]
        text = r"See \ref{fig:accuracy} and \cref{fig:first,fig:accuracy}."
        self.assertEqual(resolve_figure_refs(text, figures),
                         r"See \ref{fig:auto1} and \cref{fig:auto0,fig:auto1}.")
        self.assertFalse(FactCheckAgent().review({"method": text}, LOG, figures=figures))
        body = compose({"write": {"method": {"text": text}}, "outline": {"title": "Report"},
                        "plot": {"figures": figures}, "search": {}},
                       {"template": "cvpr2025", "language": "en", "goal": "compare"}, draft=True)
        self.assertIn(r"\ref{fig:auto1}", body)
        self.assertIn(r"\label{fig:auto1}", body)
        self.assertNotIn(r"\ref{fig:accuracy}", body)

    def test_unknown_and_ambiguous_labels_stay_unresolved(self):
        for ref, figures in (("fig:unknown", [FIG]), ("fig:accuracy", [FIG, FIG])):
            text = "\\ref{" + ref + "}"
            self.assertEqual(resolve_figure_refs(text, figures), text)
            self.assertIn("missing_label", [i["evidence"]["reason"] for i in
                          FactCheckAgent().review({"method": text}, LOG, figures=figures)])
        self.assertEqual(resolve_figure_refs(r"% \ref{fig:accuracy}", [FIG]), r"% \ref{fig:accuracy}")

    def test_writer_gets_label_and_no_private_file_path(self):
        ask = Mock(return_value={"text": r"See \ref{fig:accuracy}."})
        ctx = SimpleNamespace(section="experiments", scope="scope", inputs={},
                              results={"outline": {"title": "Example", "dependencies": {"experiments": ["plot"]}},
                                       "plot": {"figures": [FIG]}})
        self.assertEqual(WritingAgent(ask).run(ctx)["text"], r"See \ref{fig:auto0}.")
        self.assertEqual(ask.call_args.args[-1]["figures"][0]["label"], "fig:auto0")
        self.assertNotIn(FIG["path"], str(figure_context([FIG])))


class StatisticTests(unittest.TestCase):
    def test_only_recomputed_mean_or_median_with_explicit_scope(self):
        checker = Measurements(LOG)
        checker.bind_figures([FIG])
        self.assertEqual({x["statistic"] for x in checker.derivations}, {"mean", "median"})
        self.assertEqual(checker.derivations[0]["sources"], LOG.splitlines())
        for text in ("The mean of 86.5 recorded in the chart summary is descriptive.",
                     "The chart mean is 86.5%, not a repeated-run estimate.",
                     "图中准确率均值为86.5%，并非多次实验的均值。",
                     r"Mean accuracy across both methods was 86.5\%.", "图中准确率的中位数为86.5%。"):
            self.assertFalse(list(checker.check_text(text)), text)
        for text in ("Luna accuracy was 86.5%.", "The chart shows a mean speed of 86.5.",
                     "The chart mean accuracy was 82%.",
                     "Mean accuracy across both methods was 86.5 ms.",
                     "The chart shows Luna mean accuracy was 86.5%.",
                     "The chart mean was 86.5% across repeated trials.",
                     "The chart mean is 86.5% for precision.",
                     "图中准确率均值为86.5%，是多次实验的平均表现。",
                     "图中准确率均值为86.5%，对应的是召回率。",
                     "The chart shows the mean across repeated runs was 86.5%."):
            self.assertTrue(list(checker.check_text(text)), text)

    def test_forged_summary_ambiguous_inputs_and_mixed_units_are_rejected(self):
        sentence = "The chart mean was 86.5%."
        for log, figures in [(LOG, [dict(FIG, summaries=[{"count": 2, "mean": 75}])]),
                             (LOG, [FIG, FIG]), (LOG.replace("82%", "82 ms"), [FIG]),
                             (LOG + "\nAtlas accuracy: 50%", [FIG]), ("Other accuracy: 82%", [FIG])]:
            checker = Measurements(log)
            checker.bind_figures(figures)
            self.assertTrue(list(checker.check_text(sentence)), log)
        checker = Measurements(LOG)
        checker.bind_figures([dict(FIG, summaries=[{"count": 2, "mean": 82}])])
        self.assertFalse(checker.derivations)
        self.assertTrue(list(checker.check_text("The chart mean was 82%.")))

    def test_statistic_must_belong_to_the_referenced_figure(self):
        figs = [FIG, {"figure_id": "diagram", "path": "system.png"}]
        for key, wrong in (("accuracy", False), ("auto0", False), ("diagram", True), ("auto1", True)):
            text = r"Figure \ref{fig:" + key + r"} shows a mean accuracy of 86.5\%."
            issues = FactCheckAgent().review({"experiments": text}, LOG, figures=figs)
            self.assertEqual(bool(issues), wrong, key)
        figs[1]["caption"] = "The chart mean was 86.5%."
        issue, = FactCheckAgent().review({}, LOG, figures=figs)
        self.assertEqual(issue["evidence"]["reason"], "unverified_statistic")

    def test_mcp_float_rounding_and_units_in_metric_name(self):
        checker = Measurements("Atlas latency: 82.1 ms\nLuna latency: 91.3 ms")
        chart = {"labels": ["Atlas", "Luna"], "series": [{"name": "Latency (ms)", "values": [82.1, 91.3]}]}
        summary = {"count": 2, "mean": 86.69999999999999, "median": 86.69999999999999}
        checker.bind_figures([dict(FIG, chart=chart, summaries=[summary])])
        self.assertEqual([d["value"] for d in checker.derivations], ["86.7", "86.7"])
        self.assertFalse(list(checker.check_text("The chart mean latency was 86.7 ms.")))
        self.assertTrue(list(checker.check_text("The chart median latency was 86.7 s.")))
        checker.bind_figures([dict(FIG, chart=chart, summaries=[dict(summary, mean=86.70001)])])
        self.assertTrue(list(checker.check_text("The chart mean latency was 86.7 ms.")))


class ScopeTests(unittest.TestCase):
    def test_measurement_scope_includes_decimal_and_memory_but_excludes_identifiers(self):
        limits = ["Use numbers only in experiments."]
        log = "Atlas loss: 0.25\nAtlas memory: 32 GB\nLuna memory: 64 MB"
        for text in ("Atlas loss was 0.25.", "Atlas memory was 32 GB.", "Luna memory was 64 MB."):
            notes = FactCheckAgent().review({"method": text}, log, constraints=limits)
            self.assertIn("measurement_scope", {i["type"] for i in notes})
            self.assertFalse(_preserves_section(text, "Qualitative.", "", True, []))
            self.assertTrue(_preserves_section(text, "Qualitative.", text, True, []))
        text = r"Model-3.5 in Figure 1. See \ref{fig:1.2} and \cite{Paper2.5}."
        notes = FactCheckAgent().review({"method": text}, log, constraints=limits)
        self.assertNotIn("measurement_scope", {i["type"] for i in notes})

    def test_forbidden_citations_are_excluded_from_writer_and_checked_later(self):
        constraints = ["In Related Work cite both papers. Do not add citations elsewhere."]
        ctx = SimpleNamespace(section="introduction", scope="purpose", inputs={"constraints": constraints},
                              results={"outline": {"title": "Study", "dependencies": {"introduction": ["search"]}}})
        ask = Mock(return_value={"text": "Study."})
        WritingAgent(ask).run(ctx)
        data = ask.call_args.args[-1]
        self.assertNotIn("citations", data)
        self.assertIn("No citations", data["section_limits"]["citations"])
        issues = FactCheckAgent().review({"introduction": r"Claim \cite{Key}."}, LOG, constraints=constraints)
        self.assertIn("citation_scope", {i["type"] for i in issues})

    def test_unsupported_title_is_replaced_and_manual_title_blocked(self):
        inputs = {"language": "en", "experimental_log": LOG}
        title = "Selection versus Full Activation"
        self.assertEqual(grounded_title(title, inputs), "Reported Results for Atlas and Luna")
        self.assertEqual(grounded_title("Atlas vs. Luna", inputs), "Atlas vs. Luna")
        for title in (title, "模型甲与模型乙的准确率对比", "Luna accuracy 98%"):
            self.assertTrue(any(i["section"] == "@title" for i in
                                FactCheckAgent().review({"method": "ok"}, LOG, title=title)))

    def test_explicit_section_bounds_and_decimals(self):
        for text in ["Write 2 to 4 concise sentences per section.", "每章二至四句。",
                     "Each section should have 2–4 sentences."]:
            self.assertEqual(author_limits([text]), {"min_sentences": 2, "max_sentences": 4})
        self.assertEqual(author_limits(["At most two sentences per section."]), {"max_sentences": 2})
        self.assertEqual(sentence_count(r"The score was 1.25. See Fig. \ref{fig:auto0}."), 2)
        self.assertEqual(sentence_count("第一句。第二句！"), 2)
        self.assertFalse(author_limits(["Report 2 metrics in 4 tables."]))

    def test_section_checks_and_protection_against_dropping_sources(self):
        sections = {"related": r"Atlas reached 82\%. One. Two. Three. Four. \cite{Note}.",
                    "experiments": r"Atlas reached 82\%. Another result."}
        limits = ["Write 2 to 4 sentences per section.", "Use numbers only in experiments."]
        notes = FactCheckAgent().review(sections, LOG, constraints=limits)
        self.assertTrue({"section_length", "measurement_scope"} <= {i["type"] for i in notes})
        with TemporaryDirectory() as folder:
            ctx = SimpleNamespace(section="related", root=Path(folder), user="u", project="p",
                                  inputs={"revision_limit": 2, "experimental_log": LOG, "constraints": limits},
                                  results={"write": {k: {"text": v} for k,v in sections.items()},
                                           "review":{"issues":notes}, "search":{"citations":{}}, "plot":{"figures":[]}})
            rejected = RevisionAgent(Mock(return_value={"text": "A rewrite. No citation."})).run(ctx)
            self.assertEqual(rejected["text"], sections["related"])
            self.assertEqual(rejected["rechecked"], "invalid_revision")
            approved = RevisionAgent(Mock(return_value={"text": r"A definition \cite{Note}. A comparison."})).run(ctx)
            self.assertEqual(approved["text"], r"A definition \cite{Note}. A comparison.")
