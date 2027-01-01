#!/usr/bin/env python3
"""Solana Activity Ledger M1 — read-only public RPC -> SQLite (Postgres-compatible schema).

Stdlib only. No keys, no wallet connect, no signing. Public data only.
"""
import argparse, html, http.client, json, sqlite3, sys, time, urllib.error, urllib.request
from pathlib import Path

DEFAULT_RPC = "https://api.mainnet-beta.solana.com"
# Jupiter aggregator program account: a well-known public program, used only as a
# read-only sample so the demo never exposes a personal wallet's history.
SAMPLE_ADDRESS = "JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4"

SCHEMA = """
CREATE TABLE IF NOT EXISTS wallets (
  address TEXT PRIMARY KEY,
  label TEXT,
  first_seen_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS transactions (
  signature TEXT PRIMARY KEY,
  wallet_address TEXT NOT NULL REFERENCES wallets(address),
  slot INTEGER,
  block_time INTEGER,
  fee_lamports INTEGER,
  success INTEGER NOT NULL DEFAULT 1,
  err_json TEXT,
  raw_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tx_wallet_time ON transactions(wallet_address, block_time);
CREATE TABLE IF NOT EXISTS programs_touched (
  signature TEXT NOT NULL REFERENCES transactions(signature),
  program_id TEXT NOT NULL,
  PRIMARY KEY (signature, program_id)
);
CREATE TABLE IF NOT EXISTS token_transfers (
  signature TEXT NOT NULL REFERENCES transactions(signature),
  mint TEXT,
  source TEXT,
  destination TEXT,
  amount TEXT,
  decimals INTEGER,
  PRIMARY KEY (signature, mint, source, destination, amount)
);
CREATE TABLE IF NOT EXISTS sol_transfers (
  signature TEXT NOT NULL REFERENCES transactions(signature),
  source TEXT,
  destination TEXT,
  lamports INTEGER,
  PRIMARY KEY (signature, source, destination, lamports)
);
CREATE TABLE IF NOT EXISTS checkpoints (
  wallet_address TEXT PRIMARY KEY REFERENCES wallets(address),
  oldest_signature TEXT,
  newest_signature TEXT,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""

def connect(db_path):
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    # Earlier versions stored activity for failed transactions. Remove only those
    # derived rows; transactions retains the original raw JSON, error, and fee.
    with con:
        for table in ("programs_touched", "token_transfers", "sol_transfers"):
            con.execute(f"DELETE FROM {table} WHERE signature IN "
                        "(SELECT signature FROM transactions WHERE NOT success)")
    return con

def rpc_call(rpc_url, method, params, timeout=30):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    for attempt in range(6):  # public RPC: 429 / dropped connections are normal
        req = urllib.request.Request(rpc_url, data=body, headers={
            "Content-Type": "application/json", "Accept": "application/json",
            "Accept-Encoding": "identity", "Connection": "close",
            "User-Agent": "solana-activity-ledger/0.1"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode())
            break
        except (urllib.error.HTTPError, ConnectionError, TimeoutError, http.client.HTTPException) as e:
            code = getattr(e, "code", None)
            if attempt == 5 or (code is not None and code not in (429, 500, 502, 503)):
                raise
            time.sleep(min(2 ** attempt, 16))
    if "error" in payload:
        raise RuntimeError(f"RPC {method} error: {payload['error']}")
    return payload["result"]

def _walk_instructions(instructions):
    for ix in instructions or []:
        yield ix
        yield from _walk_instructions(ix.get("innerInstructions") or [])

def parse_transaction(wallet, sig_info, tx):
    """Return dict of rows. sig_info from getSignaturesForAddress; tx from getTransaction."""
    meta = (tx or {}).get("meta") or {}
    message = ((tx or {}).get("transaction") or {}).get("message") or {}
    err = meta.get("err", sig_info.get("err"))
    programs, token_xfers, sol_xfers = set(), [], []
    # Failed transactions roll back: retain their record and fee, but derive no
    # program rows, token transfers, or SOL transfers from their instructions.
    instructions = []
    if not err:
        instructions = list(message.get("instructions") or [])
        for group in meta.get("innerInstructions") or []:
            instructions.extend(group.get("instructions") or [])
    for ix in instructions:
        pid = ix.get("programId")
        if pid:
            programs.add(pid)
        parsed = ix.get("parsed")
        if isinstance(parsed, dict):
            info = parsed.get("info") or {}
            if parsed.get("type") in ("transferChecked", "transfer") and ix.get("program") in ("spl-token", "spl-token-2022"):
                amt = info.get("tokenAmount") or {}
                token_xfers.append({
                    "mint": info.get("mint"), "source": info.get("source"),
                    "destination": info.get("destination"),
                    "amount": amt.get("amount", info.get("amount")),
                    "decimals": amt.get("decimals"),
                })
            elif parsed.get("type") == "transfer" and ix.get("program") == "system":
                sol_xfers.append({"source": info.get("source"),
                                  "destination": info.get("destination"),
                                  "lamports": info.get("lamports")})
    return {
        "signature": sig_info["signature"], "wallet_address": wallet,
        "slot": sig_info.get("slot", (tx or {}).get("slot")),
        "block_time": sig_info.get("blockTime", (tx or {}).get("blockTime")),
        "fee_lamports": meta.get("fee"), "success": 0 if err else 1,
        "err_json": json.dumps(err) if err else None,
        "raw_json": json.dumps(tx or {}),
        "programs": sorted(programs), "token_transfers": token_xfers, "sol_transfers": sol_xfers,
    }

def upsert_transaction(con, row):
    """Idempotent: re-ingesting the same signature replaces, never duplicates."""
    con.execute("INSERT OR IGNORE INTO wallets(address) VALUES (?)", (row["wallet_address"],))
    con.execute(
        """INSERT INTO transactions(signature,wallet_address,slot,block_time,fee_lamports,success,err_json,raw_json)
           VALUES (?,?,?,?,?,?,?,?)
           ON CONFLICT(signature) DO UPDATE SET slot=excluded.slot, block_time=excluded.block_time,
             fee_lamports=excluded.fee_lamports, success=excluded.success,
             err_json=excluded.err_json, raw_json=excluded.raw_json""",
        (row["signature"], row["wallet_address"], row["slot"], row["block_time"],
         row["fee_lamports"], row["success"], row["err_json"], row["raw_json"]))
    for table in ("programs_touched", "token_transfers", "sol_transfers"):
        con.execute(f"DELETE FROM {table} WHERE signature=?", (row["signature"],))
    con.executemany("INSERT OR IGNORE INTO programs_touched VALUES (?,?)",
                    [(row["signature"], p) for p in row["programs"]])
    con.executemany("INSERT OR IGNORE INTO token_transfers VALUES (?,?,?,?,?,?)",
                    [(row["signature"], t["mint"], t["source"], t["destination"],
                      None if t["amount"] is None else str(t["amount"]), t["decimals"])
                     for t in row["token_transfers"]])
    con.executemany("INSERT OR IGNORE INTO sol_transfers VALUES (?,?,?,?)",
                    [(row["signature"], s["source"], s["destination"], s["lamports"])
                     for s in row["sol_transfers"]])

def ingest(con, rpc_url, address, limit=20, label=None, sleep_s=0.5):
    con.execute("INSERT INTO wallets(address,label) VALUES (?,?) "
                "ON CONFLICT(address) DO UPDATE SET label=COALESCE(excluded.label,wallets.label)",
                (address, label))
    sigs = rpc_call(rpc_url, "getSignaturesForAddress", [address, {"limit": limit}])
    stored = 0
    for sig_info in sigs:
        try:
            tx = rpc_call(rpc_url, "getTransaction",
                          [sig_info["signature"], {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 1}])
        except RuntimeError:
            continue  # unsupported tx version on this endpoint: skip, checkpoint still advances
        if tx is None:
            continue
        upsert_transaction(con, parse_transaction(address, sig_info, tx))
        stored += 1
        con.commit()  # partial progress survives a later 429
        if sleep_s:
            time.sleep(sleep_s)  # be polite to public RPC rate limits
    if sigs:
        con.execute("""INSERT INTO checkpoints(wallet_address,oldest_signature,newest_signature,updated_at)
                       VALUES (?,?,?,CURRENT_TIMESTAMP)
                       ON CONFLICT(wallet_address) DO UPDATE SET
                         oldest_signature=excluded.oldest_signature,
                         newest_signature=excluded.newest_signature, updated_at=CURRENT_TIMESTAMP""",
                    (address, sigs[-1]["signature"], sigs[0]["signature"]))
    con.commit()
    return {"signatures_seen": len(sigs), "transactions_stored": stored}

# Fee semantics (explicit, no schema change). Every fee is stored once, in
# transactions.fee_lamports, next to transactions.success. Reports never show a
# lumped fee without saying which transactions it covers:
#   fee_success_lamports = fees of successful transactions only (success = 1)
#   fee_failed_lamports  = fees of failed transactions only     (success = 0)
#   fee_total_lamports   = fee_success_lamports + fee_failed_lamports
# daily_activity reports all three per day. The "fees" report keeps its old name
# but now covers successful transactions only, so its columns are labelled
# fee_success_lamports; "failed_fees" is labelled fee_failed_lamports; the new
# "fee_totals" report shows all three side by side.
# Daily activity still counts failed transactions so the failure rate remains visible.
QUERIES = {
    "daily_activity": """SELECT date(block_time,'unixepoch') AS day, COUNT(*) AS txs,
        SUM(success) AS succeeded, COUNT(*)-SUM(success) AS failed,
        COALESCE(SUM(CASE WHEN success THEN fee_lamports ELSE 0 END),0) AS fee_success_lamports,
        COALESCE(SUM(CASE WHEN NOT success THEN fee_lamports ELSE 0 END),0) AS fee_failed_lamports,
        COALESCE(SUM(fee_lamports),0) AS fee_total_lamports
        FROM transactions WHERE wallet_address=? GROUP BY day ORDER BY day DESC""",
    "top_programs": """SELECT p.program_id, COUNT(DISTINCT p.signature) AS txs
        FROM programs_touched p JOIN transactions t ON t.signature=p.signature
        WHERE t.wallet_address=? GROUP BY p.program_id ORDER BY txs DESC LIMIT 10""",
    "fees": """SELECT COUNT(*) AS success_txs, COALESCE(SUM(fee_lamports),0) AS fee_success_lamports,
        COALESCE(AVG(fee_lamports),0) AS avg_fee_success_lamports
        FROM transactions WHERE wallet_address=? AND success""",
    "failed_fees": """SELECT COUNT(*) AS failed_txs, COALESCE(SUM(fee_lamports),0) AS fee_failed_lamports,
        COALESCE(AVG(fee_lamports),0) AS avg_fee_failed_lamports
        FROM transactions WHERE wallet_address=? AND NOT success""",
    "fee_totals": """SELECT COUNT(*) AS txs, SUM(success) AS success_txs,
        COUNT(*)-SUM(success) AS failed_txs,
        COALESCE(SUM(CASE WHEN success THEN fee_lamports ELSE 0 END),0) AS fee_success_lamports,
        COALESCE(SUM(CASE WHEN NOT success THEN fee_lamports ELSE 0 END),0) AS fee_failed_lamports,
        COALESCE(SUM(fee_lamports),0) AS fee_total_lamports
        FROM transactions WHERE wallet_address=?""",
    "failed": """SELECT COUNT(*) AS failed_txs FROM transactions WHERE wallet_address=? AND success=0""",
    "token_transfers": """SELECT tt.mint, COUNT(*) AS transfers FROM token_transfers tt
        JOIN transactions t ON t.signature=tt.signature WHERE t.wallet_address=?
        GROUP BY tt.mint ORDER BY transfers DESC LIMIT 10""",
}

def report(con, address):
    out = {"address": address}
    for name, sql in QUERIES.items():
        out[name] = [dict(r) for r in con.execute(sql, (address,))]
    return out

def dashboard_html(rep):
    def table(rows):
        if not rows:
            return "<p>No rows yet.</p>"
        cols = list(rows[0].keys())
        head = "".join(f"<th>{html.escape(c)}</th>" for c in cols)
        body = "".join("<tr>" + "".join(f"<td>{html.escape(str(r[c]))}</td>" for c in cols) + "</tr>" for r in rows)
        return f"<table><tr>{head}</tr>{body}</table>"
    sections = "".join(f"<h2>{html.escape(k.replace('_',' ').title())}</h2>{table(v)}"
                       for k, v in rep.items() if isinstance(v, list))
    return (f"<!doctype html><meta charset=utf-8><title>Solana Activity Ledger</title>"
            f"<style>body{{font-family:system-ui;margin:2rem}}table{{border-collapse:collapse}}"
            f"td,th{{border:1px solid #ccc;padding:.3rem .6rem}}</style>"
            f"<h1>Solana Activity Ledger</h1><p>Read-only public data for <code>{html.escape(rep['address'])}</code></p>{sections}")

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default="ledger.db")
    sub = ap.add_subparsers(dest="cmd", required=True)
    ing = sub.add_parser("ingest"); ing.add_argument("--address", default=SAMPLE_ADDRESS)
    ing.add_argument("--limit", type=int, default=20); ing.add_argument("--rpc", default=DEFAULT_RPC)
    ing.add_argument("--label")
    rep = sub.add_parser("report"); rep.add_argument("--address", default=SAMPLE_ADDRESS)
    dash = sub.add_parser("dashboard"); dash.add_argument("--address", default=SAMPLE_ADDRESS)
    dash.add_argument("--out", default="dashboard.html")
    args = ap.parse_args(argv)
    con = connect(args.db)
    if args.cmd == "ingest":
        print(json.dumps(ingest(con, args.rpc, args.address, args.limit, args.label), indent=2))
    elif args.cmd == "report":
        print(json.dumps(report(con, args.address), indent=2))
    else:
        Path(args.out).write_text(dashboard_html(report(con, args.address)))
        print(f"wrote {args.out}")
    return 0

if __name__ == "__main__":
    sys.exit(main())
