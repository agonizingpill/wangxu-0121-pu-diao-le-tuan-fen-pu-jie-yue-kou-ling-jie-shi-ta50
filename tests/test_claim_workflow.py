"""两张本场取谱单争柜里最后一本：并发只发一本、重试不重复、凭单对账。"""
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from domain import claims, requests as requests_module
from domain.seed import seed
from runtime.dispatch import invoke, list_for
from runtime.errors import BusinessError
from runtime.storage import connect, transaction
from tests.support import BusinessCase

SESSION = "r-20261210"


class ClaimSlipTests(BusinessCase):
    kind = 'requests'

    def add_slip(self, ref, performer, urgency):
        requests_module.apply(self.conn, {
            "ref": ref,
            "performer": performer,
            "rehearsal_key": SESSION,
            "urgency": urgency,
            "rehearsals": SESSION,
        }, "operator")

    def test_seeded_dispatch_means_seeded_slip_is_already_collected(self):
        result = claims.status(self.conn, {"request": "take-001"}, "viewer")
        self.assertEqual(result["state"], "claimed")
        self.assertTrue(result["claimed"])
        self.assertEqual(result["dispatch_ref"], "dispatch-001")
        self.assertEqual(result["locker"], "B-17")

    def test_claim_issues_dispatch_and_retry_returns_same_receipt(self):
        self.add_slip("take-solo", "沈笛", 10)
        first = claims.claim(self.conn, {"request": "take-solo", "locker": "B-18"}, "operator")
        self.assertEqual(first["state"], "claimed")
        self.assertTrue(first["delivered"])
        self.assertEqual(first["locker"], "B-18")
        self.assertTrue(first["dispatch_ref"].startswith("dispatch-"))
        # 断线重试：同一张取谱单再领，回到原结果，不新增发谱回执。
        again = claims.claim(self.conn, {"request_key": "take-solo", "locker": "B-18"}, "operator")
        self.assertEqual(again, first)
        rows = self.conn.execute(
            "SELECT COUNT(*) AS n FROM dispatches_revisions WHERE request_key=?",
            ("take-solo",),
        ).fetchone()
        self.assertEqual(rows["n"], 1)
        claim_rows = self.conn.execute(
            "SELECT COUNT(*) AS n FROM score_claims WHERE request_ref=?", ("take-solo",)
        ).fetchone()
        self.assertEqual(claim_rows["n"], 1)

    def test_winner_and_waiter_reconcile_by_slip(self):
        self.add_slip("take-solo", "独奏者", 10)
        self.add_slip("take-band", "合练指挥", 4)
        winner = claims.claim(self.conn, {"request": "take-solo"}, "operator")
        self.assertEqual(winner["state"], "claimed")
        # 并发落败方（顺序调用下副本已被领走）得到 409，而不是第二本谱。
        with self.assertRaises(BusinessError) as failure:
            claims.claim(self.conn, {"request": "take-band"}, "operator")
        self.assertEqual(failure.exception.status, 409)
        self.assertEqual(failure.exception.code, "last_copy_claimed")
        # 凭取谱单查结果：谁已领、谁在等都对得上。
        solo = claims.status(self.conn, {"ref": "take-solo"}, "viewer")
        band = claims.status(self.conn, {"ref": "take-band"}, "viewer")
        self.assertEqual(solo["state"], "claimed")
        self.assertEqual(solo["dispatch_ref"], winner["dispatch_ref"])
        self.assertEqual(band["state"], "waiting")
        self.assertFalse(band["claimed"])
        self.assertEqual(band["queue_position"], 1)
        board = claims.board(self.conn, {"rehearsal": SESSION}, "viewer")
        self.assertIn("take-solo", board["claimed"])
        self.assertIn("take-band", board["waiting"])
        self.assertEqual(board["counts"]["waiting"], 1)
        self.assertEqual(board["queue"], ["take-band"])

    def test_waiting_call_can_opt_into_structured_waiting_result(self):
        self.add_slip("take-solo", "独奏者", 10)
        self.add_slip("take-band", "合练指挥", 4)
        claims.claim(self.conn, {"request": "take-solo"}, "operator")
        waiting = claims.claim(self.conn, {"request": "take-band",
                                           "on_unavailable": "waiting"}, "operator")
        self.assertEqual(waiting["state"], "waiting")
        self.assertFalse(waiting["claimed"])
        self.assertEqual(waiting["winner_request"], "take-solo")

    def test_unknown_slip_is_404(self):
        with self.assertRaises(BusinessError) as failure:
            claims.status(self.conn, {"request": "missing-slip"}, "viewer")
        self.assertEqual(failure.exception.status, 404)

    def test_ref_may_point_at_dispatch_or_claim_record(self):
        self.add_slip("take-solo", "独奏者", 10)
        won = claims.claim(self.conn, {"request": "take-solo"}, "operator")
        # 用发谱回执 ref 或领谱台账 ref 查，都能回到同一张取谱单的结果。
        by_dispatch = claims.status(self.conn, {"ref": won["dispatch_ref"]}, "viewer")
        by_claim = claims.status(self.conn, {"ref": won["claim_ref"]}, "viewer")
        self.assertEqual(by_dispatch["request_ref"], "take-solo")
        self.assertEqual(by_dispatch["state"], "claimed")
        self.assertEqual(by_claim["request_ref"], "take-solo")
        self.assertEqual(by_claim["dispatch_ref"], won["dispatch_ref"])
        self.assertEqual(by_dispatch["dispatch"]["status"], "current")

    def test_command_table_exposes_claim_and_query_entries(self):
        commands = list_for("viewer")
        for name in ("claim-score", "inspect-claim", "claim-status", "claim-board",
                     "list-claims", "reconcile-claims", "interpret-score-call"):
            self.assertIn(name, commands)


class ConcurrentClaimTests(unittest.TestCase):
    """Two threads claim the last copy through the real command transport."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "race.sqlite3"
        with transaction(self.path) as conn:
            seed(conn)
            requests_module.apply(conn, {
                "ref": "take-solo", "performer": "独奏者",
                "rehearsal_key": SESSION, "urgency": 10, "rehearsals": SESSION,
            }, "operator")
            requests_module.apply(conn, {
                "ref": "take-band", "performer": "合练指挥",
                "rehearsal_key": SESSION, "urgency": 4, "rehearsals": SESSION,
            }, "operator")

    def _claim(self, slip, key=None):
        try:
            outcome = invoke("claim-score", {"request": slip, "locker": "B-20"},
                              "operator", str(self.path), key)
            return "ok", outcome
        except BusinessError as error:
            return "blocked", error

    def test_concurrent_claims_issue_exactly_one_score(self):
        barrier = threading.Barrier(2)

        def race(slip):
            barrier.wait()
            return self._claim(slip)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(race, ("take-solo", "take-band")))
        outcomes = [status for status, _ in results]
        self.assertEqual(sorted(outcomes), ["blocked", "ok"])
        ok = next(payload for status, payload in results if status == "ok")
        blocked = next(payload for status, payload in results if status == "blocked")
        self.assertEqual(blocked.code, "last_copy_claimed")
        winner = ok["request_ref"]
        self.assertIn(winner, ("take-solo", "take-band"))
        self.assertEqual(ok["state"], "claimed")
        self.assertEqual(ok["locker"], "B-20")

        with connect(self.path) as conn:
            issued = conn.execute(
                """
                SELECT request_key, COUNT(*) AS n
                FROM dispatches_revisions
                WHERE delivered=1 AND request_key IN ('take-solo','take-band')
                GROUP BY request_key
                """
            ).fetchall()
            self.assertEqual(len(issued), 1)
            self.assertEqual(issued[0]["request_key"], winner)
            self.assertEqual(issued[0]["n"], 1)
            winners = conn.execute(
                "SELECT COUNT(*) AS n FROM score_claims WHERE state='claimed'"
            ).fetchone()["n"]
            self.assertEqual(winners, 1)

        board = invoke("claim-board", {"rehearsal": SESSION}, "viewer", str(self.path))
        self.assertEqual(board["counts"]["claimed"], 2)  # 含种子 take-001/dispatch-001
        self.assertEqual(board["counts"]["waiting"], 1)
        self.assertIn(winner, board["claimed"])
        loser = "take-band" if winner == "take-solo" else "take-solo"
        self.assertIn(loser, board["waiting"])
        for slip, expected in ((winner, "claimed"), (loser, "waiting")):
            view = invoke("inspect-claim", {"request": slip}, "viewer", str(self.path))
            self.assertEqual(view["state"], expected)

    def test_winner_retry_over_transport_key_does_not_duplicate(self):
        status, first = self._claim("take-solo", "claim-retry-key")
        self.assertEqual(status, "ok")
        # 断线后用同一个幂等键重试：传输层直接回放原结果。
        status2, second = self._claim("take-solo", "claim-retry-key")
        self.assertEqual(status2, "ok")
        self.assertEqual(second, first)
        # 不带键、只凭取谱单重试：领域层同样去重。
        status3, third = self._claim("take-solo")
        self.assertEqual(status3, "ok")
        self.assertEqual(third["dispatch_ref"], first["dispatch_ref"])
        with connect(self.path) as conn:
            n = conn.execute(
                "SELECT COUNT(*) AS n FROM dispatches_revisions WHERE request_key='take-solo'"
            ).fetchone()["n"]
            self.assertEqual(n, 1)

    def test_same_idempotency_key_different_body_is_rejected(self):
        self._claim("take-solo", "key-body")
        with self.assertRaises(BusinessError) as failure:
            invoke("claim-score", {"request": "take-band", "locker": "B-20"},
                   "operator", str(self.path), "key-body")
        self.assertEqual(failure.exception.status, 409)
        self.assertIn("different body", str(failure.exception))


if __name__ == "__main__":
    unittest.main()
