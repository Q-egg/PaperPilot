"""Offline acceptance of local evidence, project memory and targeted revisions."""
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import pymupdf

from research_core.agents.fact_check_agent import FactCheckAgent
from research_core.memory import ContextOverflow, MemoryStore
from research_core.rag.evidence_library import EvidenceLibrary

QUOTE = "Sparse routing reached 92% accuracy."
CLAIM = r"Sparse routing reached 92\% accuracy"
LOG = "A accuracy: 90%\nB accuracy: 92%\nLatency: 12.5 ms"


class LocalCase(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.library = EvidenceLibrary(self.root, "reader", "project")
        connect = patch("socket.socket.connect", side_effect=AssertionError("unexpected network access"))
        connect.start()
        self.addCleanup(connect.stop)

    def pdf(self, key, pages, *, chinese=False):
        path = self.root / f"{key}.pdf"
        with pymupdf.open() as pdf:
            pdf.set_metadata({"title": key + " paper", "author": "S. Lee; A. Li"})
            for text in pages:
                page = pdf.new_page()
                if text:
                    page.insert_text((70, 80), text, fontname="china-s" if chinese else "helv")
            pdf.save(path)
        return path

    def sample(self):
        src = self.pdf("Good", ["Abstract\nSimple routing experiments.", "2 Results\n" + QUOTE])
        self.library.index_pdf(src, year=2024, doi="10.1234/example")
        self.library.index_pdf(self.pdf("Bad", ["Methods\nSparse routing was not evaluated."]))
        return self.library.citation_map("sparse routing accuracy")


class EvidenceTests(LocalCase):
    def test_empty_citations_are_not_replaced_and_default_tracks_current_documents(self):
        self.sample()
        sections = {"related": CLAIM + r" \cite{Good}."}
        self.assertEqual(self.library.supporting_keys(CLAIM), ["Good"])
        self.assertTrue(self.library.audit(sections)[0]["supported"])
        self.assertEqual(self.library.supporting_keys(CLAIM, {}), [])
        self.assertEqual(self.library.audit(sections, {})[0]["reason"], "unregistered_key")
        self.assertTrue(self.library.remove("Good"))
        self.assertEqual(self.library.supporting_keys(CLAIM), [])
        self.assertEqual(self.library.audit(sections)[0]["reason"], "unregistered_key")

    def test_article_to_exact_pdf_page_and_unsupported_real_source(self):
        citations = self.sample()
        self.assertEqual(set(citations), {"Good", "Bad"})
        self.assertEqual(citations["Good"]["authors"], ["S. Lee", "A. Li"])
        self.assertEqual(citations["Good"]["year"], 2024)
        self.assertEqual(citations["Good"]["abstract"], "Simple routing experiments.")
        self.assertEqual(citations["Good"]["evidence"][0]["page"], 2)
        sections = {"related": "Introduction.\n\n" + CLAIM + r"~\citep[see][p. 2]{Good, Bad}."
                    + "\n% " + CLAIM + r"\cite{Fake}."}
        ok, bad = self.library.audit(sections, citations)
        self.assertTrue(ok["supported"])
        self.assertEqual((ok["section"], ok["paragraph"], ok["cite_key"]), ("related", 2, "Good"))
        quote = ok["evidence"]
        self.assertEqual((quote["section"], quote["page"], quote["text"]), ("2 Results", 2, QUOTE))
        self.assertEqual(self.library.lookup(quote["evidence_id"]), quote)
        self.assertEqual(quote["version"], citations["Good"]["version"])
        self.assertTrue(bad["exists"])
        self.assertFalse(bad["supported"])
        self.assertEqual(bad["reason"], "polarity_conflict")
        changed = self.library.verify("Sparse routing reached 93% accuracy.", "Good")
        self.assertEqual(changed["reason"], "numeric_conflict")
        self.assertFalse(changed["supported"])
        self.assertFalse(self.library.verify(QUOTE, "missing")["exists"])
        json.dumps([ok, bad, citations], allow_nan=False)

    def test_no_claim_verification_from_metadata_or_arbitrary_keys(self):
        citations = self.sample()
        ext = {"verification": "metadata_only", "paper_id": "doi:sample", "abstract": QUOTE}
        sections = {"related": CLAIM + r" \cite{Online,Good}."}
        online, unknown = self.library.audit(sections, {"Online": ext})
        self.assertEqual((online["exists"], online["supported"], online["reason"]),
                         (True, False, "metadata_only"))
        self.assertIsNone(online["approval_id"])
        self.assertEqual(unknown["reason"], "unregistered_key")
        self.assertFalse(unknown["supported"])
        self.assertFalse(self.library.verify(
            QUOTE, "Good", evidence_id=citations["Bad"]["evidence"][0]["evidence_id"])["supported"])
        translated = {"相关工作": r"研究报告的准确率为百分之九十二\cite{Good}。"}
        # A translation can be reviewed but a caller cannot forge the displayed PDF quote.
        citations["Good"]["evidence"][0]["text"] = "Unauthenticated text."
        manual, = self.library.audit(translated, citations)
        self.assertFalse(manual["supported"])
        self.assertEqual(manual["evidence"]["text"], QUOTE)
        approved, = self.library.audit(translated, citations, approvals=[manual["approval_id"]])
        self.assertTrue(approved["supported"])

    def test_chinese_pdf_and_safe_bib_key(self):
        quote = "引入稀疏路由可以减少计算开销。"
        doc = self.library.index_pdf(self.pdf("中文", ["实验结果\n" + quote], chinese=True))
        key = doc["citation_key"]
        self.assertRegex(key, r"^Local[0-9a-f]+$")
        citations = self.library.citation_map("路由计算开销")
        sections = {"引言": "引入稀疏路由可以减少计算开销" + r"\cite{" + key + "}。"}
        result, = self.library.audit(sections, citations)
        self.assertTrue(result["supported"])
        self.assertEqual(result["evidence"]["section"], "实验结果")
        self.assertEqual(result["evidence"]["text"], quote)
        self.assertIsNone(doc["year"])

    def test_hybrid_rerank_dedup_and_bounded_query_expansion(self):
        quote = "Retrieval augmented generation improves answer quality."
        self.library.index_pdf(self.pdf("Long", ["Results\n" + quote, "Results\n" + quote]))
        self.library.index_pdf(self.pdf("Other", ["Background\nRetrieval of short titles."]))
        ranked = self.library.search("retrieval augmented generation")
        self.assertEqual([hit["doc_id"] for hit in ranked], ["Long", "Other"])
        self.assertGreater(ranked[0]["bm25"], 0)
        self.assertGreater(ranked[0]["cosine"], 0)
        self.assertGreater(ranked[0]["score"], ranked[1]["score"])
        # No exact token overlap. This result comes from the character-vector branch.
        variant = self.library.search("generations")[0]
        self.assertEqual((variant["doc_id"], variant["bm25"]), ("Long", 0))
        self.assertGreater(variant["cosine"], 0)
        hits = self.library.search("RAG", rounds=1)
        self.assertEqual(hits[0]["round"], 1)
        self.assertEqual(hits[0]["doc_id"], "Long")
        rewrite = Mock(side_effect=["unfindable", "retrieval augmented generation"])
        alternate = EvidenceLibrary(self.root, "reader", "project", rewriter=rewrite)
        self.assertEqual(alternate.search("xyzzy", rounds=1), [])
        self.assertEqual(rewrite.call_count, 1)
        alternate.search("retrieval augmented generation", limit=1, rounds=2)
        self.assertEqual(rewrite.call_count, 1)
        with self.assertRaises(ValueError):
            alternate.search("bad", rounds=-1)

    def test_version_binding_approval_and_atomic_refresh(self):
        citations = self.sample()
        sections = {"related": r"Accuracy was 92\% for sparse routing \cite{Good}."}
        original, = self.library.audit(sections, citations)
        self.assertFalse(original["supported"])
        self.assertTrue(original["approval_id"])
        consent = [original["approval_id"]]
        approved, = self.library.audit(sections, citations, approvals=consent)
        self.assertEqual((approved["supported"], approved["reason"]), (True, "manual_approval"))
        for changed in ({"method": sections["related"]},
                        {"related": sections["related"].replace("92", "93")},
                        {"related": "Other paragraph.\n\n" + sections["related"]}):
            self.assertFalse(self.library.audit(changed, citations, approvals=consent)[0]["supported"])
        sibling = EvidenceLibrary(self.root, "reader", "other")
        self.assertFalse(sibling.audit(sections, citations, approvals=consent)[0]["supported"])
        writer = EvidenceLibrary(self.root, "reader", "project")
        with self.assertRaises(ValueError):
            writer.index_pdf(self.pdf("Empty", [""]), doc_id="Good")
        self.assertTrue(self.library.verify(QUOTE, "Good")["supported"])
        writer.index_pdf(self.pdf("Updated", ["Results\nSparse routing reached 88% accuracy."]), doc_id="Good")
        stale, = self.library.audit(sections, citations, approvals=consent)
        self.assertEqual(stale["reason"], "stale_version")
        self.assertFalse(stale["supported"])
        fresh, = self.library.audit(sections, self.library.citation_map("routing"), approvals=consent)
        self.assertFalse(fresh["supported"])
        self.assertNotEqual(original["approval_id"], fresh["approval_id"])
        self.assertIsNone(self.library.lookup(original["evidence"]["evidence_id"]))
        writer.remove("Good")
        self.assertFalse(self.library.verify(QUOTE, "Good")["exists"])

    def test_reimport_across_threads_and_project_isolation(self):
        path = self.pdf("Shared", ["Results\n" + QUOTE])
        with ThreadPoolExecutor(max_workers=4) as pool:
            versions = list(pool.map(lambda _: self.library.index_pdf(path)["version"], range(8)))
        self.assertEqual(len(set(versions)), 1)
        self.assertEqual(len(self.library.documents()), 1)
        hit, = self.library.search("sparse routing")
        for user, project in [("someone", "project"), ("reader", "other"), ("reader", "../project")]:
            outsider = EvidenceLibrary(self.root, user, project)
            self.assertEqual(outsider.search("sparse routing"), [])
            self.assertIsNone(outsider.lookup(hit["evidence_id"]))
        with self.assertRaises(ValueError):
            EvidenceLibrary(self.root, "reader", "")


class MemoryTests(LocalCase):
    def test_legacy_writer_budget_alias_and_explicit_override(self):
        memory = MemoryStore(self.root, "alice", "red", budgets={"write": 321})
        self.assertEqual(memory.context("writer")["budget"], 321)
        memory = MemoryStore(self.root, "alice", "red", budgets={"writer": 123, "write": 321})
        self.assertEqual(memory.context("writer")["budget"], 123)
        self.assertEqual(memory.context("write:method")["budget"], 321)

    def test_two_projects_private_state_and_compression(self):
        memory = MemoryStore(self.root, "alice", "red")
        memory.remember("青色仅用于图例", "decision.md")
        shared = {"constraints": ["Do not use test labels"], "evidence_id": "LeePaperAlpha",
                  "approval": "approved", "experimental_log": "loss=0.007, batch=-32"}
        private = {"section": "results", "notes": "writer-private"}
        history = ["verbose conversation " * 12] * 20 + [
            r"Prior work \cite{LeePaperAlpha}", "人工驳回了扩充测试集的提议。",
            {"role": "user", "content": "不要删除负面结果。"}]
        original = memory.context("write", shared=shared, private=private, history=history)
        small = memory.context("write", shared=shared, private=private, history=history, budget=450)
        self.assertGreater(small["dropped"], 0)
        self.assertLessEqual(small["tokens"], small["budget"])
        self.assertLess(small["tokens"], original["tokens"])
        for required in ["0.007", "-32", "LeePaperAlpha", r"\cite{LeePaperAlpha}", "approved",
                         "Do not use test labels", "人工驳回", "不要删除负面结果。", "writer-private"]:
            self.assertIn(required, original["text"])
            self.assertIn(required, small["text"])
        separate = memory.context("review", shared=shared)
        self.assertNotIn("writer-private", separate["text"])
        self.assertIn("青色", separate["text"])
        for user, project in [("alice", "blue"), ("bob", "red")]:
            peer = MemoryStore(self.root, user, project)
            self.assertEqual(peer.list(), [])
            self.assertEqual(peer.search("青色"), [])
            self.assertNotIn("青色", peer.context("review")["text"])
        with self.assertRaises(ContextOverflow) as caught:
            memory.context("search", shared=shared, budget=8)
        self.assertGreater(caught.exception.required, caught.exception.budget)

    def test_lifecycle_version_expiration_delete_and_source_invalidation(self):
        now = [100.]
        store = MemoryStore(self.root, "alice", "red", clock=lambda: now[0])
        first = store.remember("test split", "data.md", key="split", source_version="v1", expires_at=120)
        corrected = store.correct(first["key"], "validation split", "data.md", expected_version=1)
        self.assertEqual(corrected["version"], 2)
        self.assertEqual(corrected["source_version"], "v1")
        self.assertEqual(store.search("validation")[0]["text"], corrected["text"])
        with self.assertRaisesRegex(ValueError, "Stale"):
            store.correct(first["key"], "old", "review.md", expected_version=1)
        self.assertFalse(store.delete("split", expected_version=1))
        self.assertEqual(store.invalidate("data.md", "v1"), 0)
        self.assertEqual(store.invalidate("data.md", "v2"), 1)
        self.assertEqual(store.list(), [])
        self.assertTrue(store.list(include_inactive=True)[0]["invalidated"])
        store.remember("temporary split", "table", expires_at=101, key="temporary")
        now[0] = 101
        self.assertNotIn("split", store.context("review")["text"])
        self.assertTrue(store.delete("split"))
        self.assertTrue(store.delete("temporary"))
        self.assertEqual(store.list(include_inactive=True), [])

    def test_context_preserves_chart_positions_and_paragraphs(self):
        store = MemoryStore(self.root, "alice", "red", budgets={"plot": 300},
                            token_counter=lambda text: len(text.split()))
        body = "One.\n\nTwo.\n\nOne."
        private = {"sections": {"results": body}, "values": [42, 42, 45]}
        context = store.context("plot", private=private)
        self.assertEqual(context["budget"], 300)
        self.assertIn(body, context["text"])
        self.assertEqual(context["text"].count("42"), 2)
        self.assertEqual(context["tokens"], len(context["text"].split()))
        self.assertNotEqual(store.context("search")["budget"], store.context("write:method")["budget"])


class FactTests(LocalCase):
    def test_local_correction_with_recheck_keeps_other_sections_and_paragraphs(self):
        citations = self.sample()
        original = {
            "abstract": r"A achieved 95\% accuracy.",
            "method": "Preserve these bytes.\r\n\r\n Including whitespace. ",
            "results": ("Unrelated first paragraph.\n\n" + r"A accuracy is 99\%. " + CLAIM
                        + r" \cite{Bad}. See Fig.~\ref{fig:auto0}." + "\n\nUnrelated third paragraph."),
            "conclusion": r"B achieves 92\% accuracy. See Section~\ref{sec:results}.",
        }
        original["results"] = r"\label{sec:results}" + original["results"]
        figures = [{"name": "accuracy.png", "caption": "Accuracy per model.",
                    "chart": {"labels": ["A", "B"], "series": [{"name": "Accuracy", "values": [90, 92]}]}}]
        agent = FactCheckAgent(self.library)
        issues = agent.review(original, LOG, citations=citations, figures=figures)
        self.assertEqual([(i["section"], i["paragraph"], i["type"]) for i in issues],
                         [("abstract", 1, "numeric"), ("results", 2, "numeric"), ("results", 2, "citation")])
        self.assertEqual(issues[-1]["alternatives"], ["Good"])
        self.assertTrue(all(i["suggestion"] and i["evidence"] for i in issues))
        rewrite = Mock(side_effect=AssertionError("unnecessary model call"))
        corrected = agent.revise(original, LOG, citations=citations, figures=figures, issues=issues, rewrite=rewrite)
        self.assertEqual(corrected["status"], "verified")
        self.assertEqual(corrected["previous"], original)
        self.assertEqual(corrected["issues"], [])
        self.assertEqual(corrected["sections"]["results"],
                         original["results"].replace("99", "90").replace("{Bad}", "{Good}"))
        self.assertEqual(corrected["sections"]["abstract"], r"A achieved 90\% accuracy.")
        for unchanged in ["method", "conclusion"]:
            self.assertEqual(original[unchanged], corrected["sections"][unchanged])
        self.assertEqual(len(corrected["changed"]), 2)
        self.assertIn("99", original["results"])
        newly_checked = agent.revise(corrected["sections"], LOG, citations=citations, figures=figures)
        self.assertEqual(newly_checked["changed"], [])
        json.dumps(corrected)

    def test_table_and_figure_label_swaps_even_when_numbers_exist(self):
        log = "| Method | Accuracy | F1 |\n|---|---|---|\n| A | 90 | 0.72 |\n| B | 92 | 0.70 |"
        sections = {"results": r"Model A achieves 92\% accuracy. Model B achieves 90\% accuracy."}
        data = {"labels": ["A", "B"], "series": [{"name": "Accuracy", "values": [92, 90]}]}
        agent = FactCheckAgent()
        output = agent.revise(sections, log, figures=[{"chart": data}])
        self.assertEqual(output["sections"]["results"], r"Model A achieves 90\% accuracy. Model B achieves 92\% accuracy.")
        self.assertEqual(output["status"], "needs_human")
        self.assertEqual([i["evidence"]["label"] for i in output["issues"]], ["A", "B"])
        data["series"][0]["values"] = [90, 92]
        self.assertFalse(agent.review(output["sections"], log, figures=[{"chart": data}]))

    def test_ambiguous_measurements_and_changed_units_require_manual_review(self):
        agent = FactCheckAgent(max_revisions=1)
        for body in [r"The accuracy was 99\%.", r"The latency was 12.5 s."]:
            result = agent.revise({"results": body}, LOG)
            self.assertEqual(result["status"], "needs_human")
            self.assertEqual(result["changed"], [])
            self.assertIsNone(result["issues"][0]["replacement"])
        chinese = agent.revise({"实验": r"本模型的准确率为 99\%。"}, "准确率为 92%。")
        self.assertEqual(chinese["sections"]["实验"], r"本模型的准确率为 92\%。")

    def test_paragraph_callback_and_recheck_detect_broken_references(self):
        sections = {"method": r"\label{method}Stable.", "results": "Unrelated.\n\n" + r"See \ref{method}."}
        review = {"issues": [{"section": "results", "paragraph": 2, "type": "ambiguity",
                               "evidence": "source", "suggestion": "Clarify."}]}
        agent = FactCheckAgent(max_revisions=2)
        rewrite = Mock(return_value=r"See our method in \ref{missing}.")
        output = agent.revise(sections, LOG, review=review, rewrite=rewrite,
                              recheck=lambda manuscript: {"issues": []})
        self.assertEqual(rewrite.call_count, 1)
        self.assertEqual(rewrite.call_args.args[:3], ("results", 2, r"See \ref{method}."))
        self.assertEqual(output["status"], "needs_revision")
        self.assertEqual(output["issues"][0]["type"], "cross_reference")
        self.assertEqual(output["issues"][0]["evidence"]["label"], "missing")
        second = agent.revise(output["sections"], LOG, issues=output["issues"], round_no=1)
        self.assertEqual(second["status"], "needs_human")
        stop = agent.revise(second["sections"], LOG, round_no=2, rewrite=rewrite)
        self.assertEqual(stop["status"], "needs_human")
        self.assertEqual(rewrite.call_count, 1)

    def test_reject_unlocated_notes_stale_edits_and_deleted_citations(self):
        agent = FactCheckAgent()
        sections = {"results": r"A achieves 99\% accuracy."}
        old = agent.review(sections, LOG)
        changed = {"results": r"Manual change. A achieves 92\% accuracy."}
        stale = agent.revise(changed, LOG, issues=old)
        self.assertEqual(stale["status"], "needs_human")
        self.assertEqual(stale["sections"], changed)
        missing = agent.revise({"method": "Draft."}, LOG, review={"Weaknesses": ["Needs stronger evidence."]})
        self.assertEqual(missing["status"], "needs_human")
        erased = agent.revise({"results": r"The accuracy was 99\%."}, LOG,
                               rewrite=lambda *args: "The results are good.")
        self.assertEqual(erased["status"], "needs_human")
        self.assertEqual(erased["changed"], [])
        original = {"discussion": r"Unknown effect \cite{nonexistent}."}
        for candidate in ["No citation.", "Other.\n\nAnother paragraph."]:
            output = agent.revise(original, LOG, rewrite=lambda *args: candidate)
            self.assertEqual(output["sections"], original)
            self.assertEqual(output["status"], "needs_human")


if __name__ == "__main__":
    unittest.main()
