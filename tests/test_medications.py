"""Regression tests for route-aware, RxNorm-backed medication matching.

Runs on the stdlib alone (`python3 tests/test_medications.py`) so it needs no dev
dependency. Every case here is drawn from a real string in the sample notes or a
real row in one of the three protocol appendices.

The offline suite is the important one: it pins the behaviour the pipeline falls
back to when RxNav is unreachable, which is easy to break without noticing.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from prescreening import extract_criteria, medications, rxnorm  # noqa: E402
from prescreening.medications import infer_route, match  # noqa: E402
from prescreening.models import MedicationEntry, PatientMedication, Route  # noqa: E402


def med(text: str) -> PatientMedication:
    return PatientMedication(name=text, route=infer_route(text), verbatim=text)


def verdict(text: str, table: list[MedicationEntry]) -> str:
    matches, mismatches = match([med(text)], table)
    if matches:
        return "match"
    if mismatches:
        return "route-mismatch"
    return "none"


class RouteInference(unittest.TestCase):
    def test_dosage_forms_map_to_routes(self):
        cases = [
            ("tacrolimus 0.1 % ointment topical", Route.TOPICAL),
            ("cyclosporine 0.05 % emul (Bid)", Route.TOPICAL),  # ophthalmic emulsion
            ("azelaic acid 15 % gel topical", Route.TOPICAL),
            ("methotrexate 15 mg subcutaneous injection (weekly)", Route.INJECTION),
            ("dupilumab (Dupixent) 300 mg/2 mL subcutaneous injection", Route.INJECTION),
            ("upadacitinib (Rinvoq) 15 mg oral tablet (QD)", Route.ORAL),
            ("cyclosporine (Neoral) oral solution 150 mg (BID)", Route.ORAL),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertIs(infer_route(text), expected)


class NameCleaning(unittest.TestCase):
    def test_strips_dose_form_and_release_suffix(self):
        cases = [
            ("dupilumab (Dupixent) 300 mg/2 mL subcutaneous injection", "dupilumab"),
            ("tacrolimus 0.1 % ointment topical", "tacrolimus"),
            ("Xeljanz XR", "Xeljanz"),
            ("upadacitinib (Rinvoq) 15 mg oral tablet (QD)", "upadacitinib"),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(rxnorm.clean_name(text).lower(), expected.lower())

    def test_bracketed_brand_becomes_a_candidate(self):
        found = [c.lower() for c in rxnorm.candidates("tralokinumab (Adbry) 150 mg/mL")]
        self.assertIn("tralokinumab", found)
        self.assertIn("adbry", found)


class MatchingWithCache(unittest.TestCase):
    """Uses the committed RxNorm cache; no network required."""

    @classmethod
    def setUpClass(cls):
        cls.ad550 = extract_criteria.load_trial("AD-550")
        cls.ad555 = extract_criteria.load_trial("AD-555")
        cls.aa560 = extract_criteria.load_trial("AA-560")

    def test_route_traps_do_not_qualify(self):
        """The whole point of the matcher: right substance, wrong route."""
        self.assertEqual(
            verdict("tacrolimus 0.1 % ointment topical", self.ad555.medications),
            "route-mismatch",
        )
        self.assertEqual(
            verdict("cyclosporine 0.05 % emul (Bid)", self.ad550.medications),
            "route-mismatch",
        )

    def test_correct_route_qualifies(self):
        self.assertEqual(
            verdict("methotrexate 15 mg subcutaneous injection", self.ad550.medications),
            "match",
        )
        self.assertEqual(
            verdict("cyclosporine (Neoral) oral solution 150 mg", self.ad555.medications),
            "match",
        )

    def test_rxnorm_resolves_what_tokens_cannot(self):
        """Brand packs and biosimilar suffixes share no tokens with the protocol."""
        self.assertEqual(
            verdict("Xeljanz XR 5 mg oral tablet (BID)", self.ad555.medications), "match"
        )
        self.assertEqual(
            verdict("tralokinumab (Adbry) 150 mg/mL subcutaneous", self.ad555.medications),
            "match",
        )
        self.assertEqual(
            verdict("nemolizumab-ilto (Nemluvio) 30 mg/mL subcutaneous",
                    self.ad550.medications),
            "match",
        )

    def test_non_us_brands_fall_back_to_token_match(self):
        """Adtralza/Jakavi are EU names RxNorm does not carry; the appendix does."""
        self.assertEqual(
            verdict("Adtralza 150 mg/mL subcutaneous injection", self.ad555.medications),
            "match",
        )
        self.assertEqual(
            verdict("Jakavi 5 mg oral tablet (BID)", self.aa560.medications), "match"
        )

    def test_appendix_currency_is_respected(self):
        """Baricitinib is on the AD-555 table but was removed from AD-550 in 2024."""
        self.assertEqual(
            verdict("baricitinib (Olumiant) 4 mg oral tablet", self.ad555.medications),
            "match",
        )
        self.assertEqual(
            verdict("baricitinib (Olumiant) 4 mg oral tablet", self.ad550.medications),
            "none",
        )

    def test_unrelated_drugs_do_not_match(self):
        for text in (
            "amlodipine besylate 2.5 mg tablets (QD)",
            "atorvastatin 20 mg tab (QD)",
            "azelaic acid 15 % gel topical",
        ):
            with self.subTest(text=text):
                self.assertEqual(verdict(text, self.ad550.medications), "none")


class OfflineDegradation(unittest.TestCase):
    """With no cache and no network, matching must degrade -- never raise."""

    def setUp(self):
        self._cache, self._offline = rxnorm._cache, rxnorm._offline
        rxnorm._cache, rxnorm._offline = {}, True
        self.ad550 = extract_criteria.load_trial("AD-550")

    def tearDown(self):
        rxnorm._cache, rxnorm._offline = self._cache, self._offline

    def test_token_matchable_drugs_still_match(self):
        self.assertEqual(
            verdict("methotrexate 15 mg subcutaneous injection", self.ad550.medications),
            "match",
        )

    def test_route_trap_still_caught(self):
        self.assertEqual(
            verdict("tacrolimus 0.1 % ointment topical", self.ad550.medications),
            "route-mismatch",
        )

    def test_no_exception_raised(self):
        try:
            medications.summarize(
                [med("Xeljanz XR 5 mg oral tablet")], self.ad550.medications
            )
        except Exception as exc:  # noqa: BLE001
            self.fail(f"offline matching raised {exc!r}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
