import copy, json, sqlite3, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ledger

FIX = json.loads((Path(__file__).parent / "fixtures" / "tx_sample.json").read_text())

class TestLedger(unittest.TestCase):
    def setUp(self):
        self.con = ledger.connect(":memory:")
        self.row = ledger.parse_transaction(FIX["wallet"], FIX["sig_info"], FIX["tx"])

    def test_parse(self):
        self.assertEqual(self.row["fee_lamports"], 5000)
        self.assertEqual(self.row["success"], 1)
        self.assertIn("JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4", self.row["programs"])
        self.assertEqual(len(self.row["token_transfers"]), 1)
        self.assertEqual(self.row["token_transfers"][0]["amount"], "1000000")
        self.assertEqual(self.row["sol_transfers"][0]["lamports"], 2000000)

    def test_idempotent_upsert(self):
        ledger.upsert_transaction(self.con, self.row)
        tables = ("transactions", "programs_touched", "token_transfers", "sol_transfers")
        before = {t: self.con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}
        ledger.upsert_transaction(self.con, self.row)  # re-ingest must not duplicate
        after = {t: self.con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}
        self.assertEqual(after, before)
        self.assertEqual(after["transactions"], 1)
        self.assertEqual(after["programs_touched"], len(self.row["programs"]))
        self.assertEqual(after["token_transfers"], len(self.row["token_transfers"]))
        self.assertEqual(after["sol_transfers"], len(self.row["sol_transfers"]))

    def test_failed_and_report(self):
        ledger.upsert_transaction(self.con, self.row)
        failed = ledger.parse_transaction(FIX["wallet"], FIX["failed_sig_info"], FIX["failed_tx"])
        self.assertEqual(failed["success"], 0)
        ledger.upsert_transaction(self.con, failed)
        rep = ledger.report(self.con, FIX["wallet"])
        self.assertEqual(rep["failed"][0]["failed_txs"], 1)
        self.assertEqual(rep["fees"][0]["fee_success_lamports"], 5000)
        self.assertEqual(rep["failed_fees"][0]["fee_failed_lamports"], 5000)
        self.assertTrue(rep["top_programs"])
        self.assertIn("Solana Activity Ledger", ledger.dashboard_html(rep))

    def _failed_with_transfers(self):
        tx = copy.deepcopy(FIX["tx"])
        tx["meta"]["err"] = copy.deepcopy(FIX["failed_sig_info"]["err"])
        tx["meta"]["fee"] = 7000
        return ledger.parse_transaction(FIX["wallet"], FIX["failed_sig_info"], tx)

    def test_failed_fee_isolation(self):
        failed = self._failed_with_transfers()
        self.assertEqual(failed["success"], 0)
        self.assertEqual(failed["fee_lamports"], 7000)
        self.assertEqual(failed["programs"], [])
        self.assertEqual(failed["token_transfers"], [])
        self.assertEqual(failed["sol_transfers"], [])

        for _ in range(2):  # re-sync must not duplicate either fee bucket
            ledger.upsert_transaction(self.con, self.row)
            ledger.upsert_transaction(self.con, failed)

        rep = ledger.report(self.con, FIX["wallet"])
        self.assertEqual(rep["fees"], [{"success_txs": 1, "fee_success_lamports": 5000,
                                        "avg_fee_success_lamports": 5000.0}])
        self.assertEqual(rep["failed_fees"], [{"failed_txs": 1, "fee_failed_lamports": 7000,
                                               "avg_fee_failed_lamports": 7000.0}])

        for table in ("programs_touched", "token_transfers", "sol_transfers"):
            failed_count = self.con.execute(
                f"SELECT COUNT(*) FROM {table} WHERE signature=?", (failed["signature"],)
            ).fetchone()[0]
            self.assertEqual(failed_count, 0, table)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM programs_touched").fetchone()[0], 3)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM token_transfers").fetchone()[0], 1)

        stored = self.con.execute(
            "SELECT fee_lamports, success FROM transactions WHERE signature=?", (failed["signature"],)
        ).fetchone()
        self.assertEqual(tuple(stored), (7000, 0))
        self.assertEqual(sum(day["fee_success_lamports"] for day in rep["daily_activity"]), 5000)
        self.assertEqual(sum(day["fee_failed_lamports"] for day in rep["daily_activity"]), 7000)
        self.assertEqual(sum(day["fee_total_lamports"] for day in rep["daily_activity"]), 12000)
        self.assertIn("<h2>Failed Fees</h2>", ledger.dashboard_html(rep))

    def test_existing_database_removes_failed_activity(self):
        failed = self._failed_with_transfers()
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "ledger.db")
            con = ledger.connect(db)
            ledger.upsert_transaction(con, self.row)
            ledger.upsert_transaction(con, failed)
            # Simulate activity written for a failed transaction by an earlier version.
            sig = failed["signature"]
            con.execute("INSERT INTO programs_touched VALUES (?,?)", (sig, FIX["wallet"]))
            con.execute("INSERT INTO token_transfers VALUES (?,?,?,?,?,?)",
                        (sig, "mint", "source", "destination", "1", 6))
            con.execute("INSERT INTO sol_transfers VALUES (?,?,?,?)", (sig, "source", "destination", 1))
            con.commit()
            con.close()

            con = ledger.connect(db)
            try:
                for table in ("programs_touched", "token_transfers", "sol_transfers"):
                    sigs = [r[0] for r in con.execute(f"SELECT signature FROM {table}")]
                    self.assertNotIn(sig, sigs, table)
                    self.assertIn(self.row["signature"], sigs, table)
                rep = ledger.report(con, FIX["wallet"])
                self.assertEqual(rep["failed"][0]["failed_txs"], 1)
                self.assertEqual(rep["fees"][0]["fee_success_lamports"], 5000)
                self.assertEqual(rep["failed_fees"][0]["fee_failed_lamports"], 7000)
                raw = con.execute("SELECT raw_json FROM transactions WHERE signature=?", (sig,)).fetchone()[0]
                self.assertEqual(raw, failed["raw_json"])
            finally:
                con.close()

    # --- V2 review conditions -------------------------------------------------

    def _seed_success_and_failed(self):
        """One successful tx (fee 5000) and one failed tx (fee 7000)."""
        failed = self._failed_with_transfers()
        ledger.upsert_transaction(self.con, self.row)
        ledger.upsert_transaction(self.con, failed)
        return failed

    def test_daily_activity_splits_success_failed_total_fees(self):
        """Review (a): daily_activity labels success, failed and total fees separately."""
        self._seed_success_and_failed()
        rep = ledger.report(self.con, FIX["wallet"])
        self.assertEqual(len(rep["daily_activity"]), 1)
        day = rep["daily_activity"][0]
        self.assertEqual(
            list(day.keys()),
            ["day", "txs", "succeeded", "failed",
             "fee_success_lamports", "fee_failed_lamports", "fee_total_lamports"])
        self.assertNotIn("fees_lamports", day)  # the old lumped column is gone
        self.assertEqual((day["txs"], day["succeeded"], day["failed"]), (2, 1, 1))
        self.assertEqual(day["fee_success_lamports"], 5000)
        self.assertEqual(day["fee_failed_lamports"], 7000)
        self.assertEqual(day["fee_total_lamports"], 12000)
        self.assertEqual(day["fee_total_lamports"],
                         day["fee_success_lamports"] + day["fee_failed_lamports"])
        page = ledger.dashboard_html(rep)
        for col in ("fee_success_lamports", "fee_failed_lamports", "fee_total_lamports"):
            self.assertIn(f"<th>{col}</th>", page)

    def test_fee_semantics_are_explicit(self):
        """Review (b): every fee column names success-only, failed-only or total."""
        self._seed_success_and_failed()
        rep = ledger.report(self.con, FIX["wallet"])
        self.assertEqual(rep["fees"], [{"success_txs": 1, "fee_success_lamports": 5000,
                                        "avg_fee_success_lamports": 5000.0}])
        self.assertEqual(rep["failed_fees"], [{"failed_txs": 1, "fee_failed_lamports": 7000,
                                               "avg_fee_failed_lamports": 7000.0}])
        self.assertEqual(rep["fee_totals"], [{
            "txs": 2, "success_txs": 1, "failed_txs": 1,
            "fee_success_lamports": 5000, "fee_failed_lamports": 7000,
            "fee_total_lamports": 12000}])
        # No report column may carry an unlabelled fee name.
        ambiguous = {"fees_lamports", "total_fees_lamports", "avg_fee_lamports", "failed_fees_lamports"}
        for name, rows in rep.items():
            if isinstance(rows, list):
                for row in rows:
                    self.assertFalse(ambiguous & set(row), f"{name}: {sorted(row)}")
        page = ledger.dashboard_html(rep)
        self.assertIn("<h2>Fee Totals</h2>", page)
        self.assertNotIn("total_fees_lamports", page)

    def test_failed_transaction_reupsert_is_idempotent(self):
        """Review (c): re-upserting a FAILED tx duplicates neither its row nor its fee."""
        failed = self._seed_success_and_failed()
        sig = failed["signature"]
        tables = ("transactions", "programs_touched", "token_transfers", "sol_transfers")

        def snapshot():
            counts = {t: self.con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}
            counts["failed_tx_rows"] = self.con.execute(
                "SELECT COUNT(*) FROM transactions WHERE signature=?", (sig,)).fetchone()[0]
            rep = ledger.report(self.con, FIX["wallet"])
            fees = rep["fee_totals"][0]
            daily = rep["daily_activity"][0]
            return counts, (fees["fee_success_lamports"], fees["fee_failed_lamports"],
                            fees["fee_total_lamports"]), \
                (daily["fee_success_lamports"], daily["fee_failed_lamports"], daily["fee_total_lamports"])

        before = snapshot()
        self.assertEqual(before[0]["failed_tx_rows"], 1)
        self.assertEqual(before[1], (5000, 7000, 12000))
        for _ in range(3):  # re-upsert the same failed transaction
            ledger.upsert_transaction(self.con, ledger.parse_transaction(
                FIX["wallet"], FIX["failed_sig_info"], self._failed_tx_payload()))
        after = snapshot()
        self.assertEqual(after, before)
        self.assertEqual(after[0]["transactions"], 2)
        self.assertEqual(after[0]["failed_tx_rows"], 1)
        self.assertEqual(after[1], (5000, 7000, 12000))
        self.assertEqual(after[2], (5000, 7000, 12000))
        stored = self.con.execute(
            "SELECT fee_lamports, success FROM transactions WHERE signature=?", (sig,)).fetchone()
        self.assertEqual(tuple(stored), (7000, 0))
        for table in ("programs_touched", "token_transfers", "sol_transfers"):
            self.assertEqual(self.con.execute(
                f"SELECT COUNT(*) FROM {table} WHERE signature=?", (sig,)).fetchone()[0], 0, table)

    def _failed_tx_payload(self):
        tx = copy.deepcopy(FIX["tx"])
        tx["meta"]["err"] = copy.deepcopy(FIX["failed_sig_info"]["err"])
        tx["meta"]["fee"] = 7000
        return tx

if __name__ == "__main__":
    unittest.main()
