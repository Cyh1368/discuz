from datetime import date
import json
import unittest

from chatroom.research import (MEMO_FIELDS, evidence_only_memo, operating_margin,
                               period_facts, render_memo)


class ResearchTests(unittest.TestCase):
    def test_matches_quarter_and_excludes_ytd_and_other_accessions(self):
        rows = [
            ("latest", "2026-01-01", "2026-03-31", 30),
            ("latest", "2025-01-01", "2025-03-31", 25),
            ("latest", "2025-07-01", "2026-03-31", 90),
            ("other", "2025-01-01", "2025-03-31", 28),
        ]
        values = [{"accn": a, "start": s, "end": e, "val": v} for a, s, e, v in rows]
        facts = {"Revenue": {"units": {"USD": values}}}
        matched = period_facts(facts, ("Revenue",), "USD", "latest", date(2026, 3, 31), False)
        self.assertEqual(matched["current"]["val"], 30)
        self.assertEqual(matched["prior"]["val"], 25)
        values.append({**values[1], "val": 26})
        self.assertIsNone(period_facts(facts, ("Revenue",), "USD", "latest", date(2026, 3, 31), False))

    def test_margin_requires_total_revenue_and_matching_dates(self):
        revenue = {"current": {"start": "a", "end": "b", "val": 100},
                   "prior": {"start": "c", "end": "d", "val": 80}}
        income = {"current": {**revenue["current"], "val": 10},
                  "prior": {**revenue["prior"], "val": 4}}
        self.assertIsNone(operating_margin({"net_sales": revenue, "operating_income": income}))
        self.assertEqual(operating_margin({"total_revenue": revenue, "operating_income": income}),
                         {"current": 10.0, "prior": 5.0})

    def test_memo_rejects_model_figures_and_attaches_primary_source(self):
        evidence = {
            "issuer": "Example", "as_of": "2026-11-27", "form": "10-K",
            "filing_date": "2026-10-07", "period_end": "2026-08-30",
            "url": "https://www.sec.gov/filing", "metrics": {},
            "operating_margin_pct": None, "unverified": ["renewal rates"],
        }
        draft = dict.fromkeys(MEMO_FIELDS, "Check the filing.")
        draft["bear_case"] = "The stock trades at 115 times earnings."
        with self.assertRaisesRegex(ValueError, "bear_case"):
            render_memo(json.dumps(draft), evidence)
        draft["bear_case"] = "The valuation appears high."
        with self.assertRaisesRegex(ValueError, "unverified input"):
            render_memo(json.dumps(draft), evidence)
        draft["bear_case"] = "Operating income growth could moderate."
        memo = render_memo(json.dumps(draft), evidence)
        self.assertIn("Operating income growth could moderate. [E1]", memo)
        self.assertIn(evidence["url"], memo)
        self.assertIn("- renewal rates", memo)
        fallback = evidence_only_memo(evidence, {"total revenue": "increased"})
        self.assertIn("This version summarizes the verified evidence only.", fallback)
        self.assertIn("Total revenue increased.", fallback)
        draft["bear_case"] = "The valuation appears high."
        repaired = evidence_only_memo(evidence, {"total revenue": "increased"}, json.dumps(draft))
        self.assertIn("Sections that failed the checks use evidence-only text.", repaired)
        self.assertNotIn("The valuation appears high.", repaired)

    def test_edgar_rejects_ticker_mismatch_before_fetching_financials(self):
        from unittest.mock import patch

        from chatroom.tools import execute

        with patch("chatroom.research.sec_json", return_value={"tickers": ["OTHER"]}) as fetch:
            result = execute(None, "head", ("sec_filing_evidence",), "sec_filing_evidence",
                             {"ticker": "COST", "cik": 909832})
        self.assertIn("does not match the requested ticker", result)
        fetch.assert_called_once_with("submissions/CIK0000909832.json")

    def test_follow_up_reserves_last_reply_for_research_lead(self):
        import io
        from pathlib import Path
        from unittest.mock import patch

        from chatroom.config import Config
        from chatroom.room import Room

        config = Config(Path(__file__).resolve().parents[1] / "room.toml")
        transcript = io.StringIO()
        room = Room(config, Path("."), transcript, lambda event: None)
        room.initialize()
        room.publish_reply("head", "Discuss the revised thesis.", published=True)

        def generate(url, timeout, payload):
            if "Close the discussion now." in payload["messages"][0]["content"]:
                yield {"content": "The revised thesis needs more evidence."}
            else:
                yield {"content": "The thesis is provisional."}

        with patch("chatroom.room.stream_chat", generate):
            reason = room.run(message_limit=len(config.agents))
        self.assertEqual(reason, "Discussion concluded.")
        self.assertEqual(room.history[-1]["speaker"], config.research_lead)
        self.assertEqual(room.history[-1]["text"], "Conclusion: The revised thesis needs more evidence.")
        self.assertEqual(len(room.history), 2 + len(config.agents))
        self.assertEqual(room.publication_revision, room.discussed_publication_revision)
