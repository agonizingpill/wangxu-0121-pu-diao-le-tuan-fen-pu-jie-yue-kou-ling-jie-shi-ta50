"""跨场次同名候选与 128 场性能 SLA（对应“别场每登记一份中音谱…”）。"""
import time

from domain import interpretation, venues, dictionaries
from tests.support import BusinessCase


class ScoreCandidatesTests(BusinessCase):
    kind = 'dictionaries'

    def _add_other_hall(self, index, surface="中音谱", transposition=0):
        hall = f"hall-other-{index:03d}"
        venues.apply(self.conn, {
            "ref": hall, "city": f"别场{index}", "seats": 200 + index % 200,
        }, "operator")
        dictionaries.apply(self.conn, {
            "ref": f"alto-other-{index:03d}",
            "surface": surface,
            "transposition": transposition,
            "venue_key": hall,
            "venues": hall,
        }, "operator")
        return hall, f"alto-other-{index:03d}"

    def _body(self, words="给我中音谱", note="Bb4"):
        return {
            "hall": "hall-river",
            "rehearsal": "r-20261210",
            "words": words,
            "reference_note": note,
            "date": "2026-12-10",
        }

    def test_seeded_call_keeps_original_recognition_and_one_local_candidate(self):
        result = interpretation.interpret(self.conn, self._body(), "viewer")
        self.assertEqual(result["status"], "resolved")
        self.assertEqual(result["dictionary"], "alto-cn")
        self.assertEqual(result["section"], "alto")
        self.assertEqual(result["sounding_note"], "Bb4")
        self.assertEqual(result["candidate_count"], 1)
        self.assertEqual([c["key"] for c in result["candidates"]], ["alto-cn"])
        self.assertTrue(result["candidates"][0]["local"])
        self.assertEqual(result["cross_venue_count"], 0)

    def test_each_other_registration_adds_exactly_one_same_name_candidate(self):
        extras = [self._add_other_hall(i) for i in range(3)]
        result = interpretation.interpret(self.conn, self._body(), "viewer")
        self.assertEqual(result["status"], "resolved")
        # 本场原能认出的谱照旧：声部与实音不变。
        self.assertEqual(result["dictionary"], "alto-cn")
        self.assertEqual(result["section"], "alto")
        self.assertEqual(result["sounding_note"], "Bb4")
        self.assertEqual(result["candidate_count"], 4)
        self.assertEqual(result["same_name_count"], 4)
        self.assertEqual(result["cross_venue_count"], 3)
        keys = {c["key"] for c in result["candidates"]}
        self.assertEqual(keys, {"alto-cn", *(ref for _, ref in extras)})
        for candidate in result["cross_venue_candidates"]:
            self.assertFalse(candidate["local"])
            self.assertEqual(candidate["label"], "中音谱")
            self.assertEqual(candidate["offset"], 0)
        self.assertTrue(result["local_candidate"]["local"])

    def test_cross_venue_same_name_entries_never_cause_ambiguity(self):
        for i in range(10):
            self._add_other_hall(i)
        result = interpretation.interpret(self.conn, self._body(), "viewer")
        self.assertEqual(result["status"], "resolved")
        self.assertEqual(result["reason"] if "reason" in result else None, None)
        self.assertEqual(result["dictionary"], "alto-cn")
        self.assertEqual(result["sounding_note"], "Bb4")
        self.assertEqual(result["candidate_count"], 11)

    def test_surrounding_whitespace_is_trimmed_when_registering_same_name(self):
        # require_text strips the surface; the stored name is still 中音谱 and
        # therefore joins the same candidate family.
        self._add_other_hall(0, surface=" 中音谱 ")
        self._add_other_hall(1, surface="中音谱")
        result = interpretation.interpret(self.conn, self._body(), "viewer")
        self.assertEqual(result["status"], "resolved")
        self.assertEqual(result["candidate_count"], 3)
        self.assertEqual(result["cross_venue_count"], 2)

    def test_perf_128_other_sessions_100_asks_at_least_95_under_4ms(self):
        for i in range(128):
            self._add_other_hall(i)
        body = self._body()
        # Warm the statement caches exactly like a repeated questioning run.
        interpretation.interpret(self.conn, body, "viewer")
        elapsed_ms = []
        for _ in range(100):
            started = time.perf_counter()
            result = interpretation.interpret(self.conn, body, "viewer")
            elapsed_ms.append((time.perf_counter() - started) * 1000.0)
        self.assertEqual(result["status"], "resolved")
        self.assertEqual(result["dictionary"], "alto-cn")
        self.assertEqual(result["candidate_count"], 129)
        under_budget = sum(1 for elapsed in elapsed_ms if elapsed < 4.0)
        self.assertGreaterEqual(under_budget, 95,
                                f"only {under_budget}/100 calls finished within 4ms; "
                                f"p95={sorted(elapsed_ms)[95]:.3f}ms max={max(elapsed_ms):.3f}ms")
