import json, sqlite3, sys, unittest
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
        self.assertEqual(rep["fees"][0]["total_fees_lamports"], 10000)
        self.assertTrue(rep["top_programs"])
        self.assertIn("Solana Activity Ledger", ledger.dashboard_html(rep))

if __name__ == "__main__":
    unittest.main()
