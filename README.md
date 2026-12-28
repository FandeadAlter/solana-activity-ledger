# Solana Activity Ledger

Turn one public Solana address's raw history into queryable tables.
Explorers show transactions; this answers questions: daily activity,
top programs touched, fee spend, failed-transaction rate, token transfers.

Built for Build Station: Winter Challenge (Race Updates) with Superteam Vietnam.
Read-only, public data only. No keys, no wallet connect, no signing.

## Sample address

The default sample is the Jupiter aggregator program account
(`JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4`) — a well-known public
program, chosen so the demo never exposes a personal wallet's history.
Pass any public address with `--address`.

## Run (Python 3 stdlib only, zero dependencies)

```bash
python3 ledger.py ingest --limit 20          # public RPC -> ledger.db (SQLite)
python3 ledger.py report                     # JSON: activity/programs/fees/failed/tokens
python3 ledger.py dashboard --out dashboard.html
python3 -m unittest discover -s tests -v     # fixture tests, no network
```

Use your own RPC endpoint (e.g. a local Lantern node) with `--rpc URL`.
Public RPC is rate-limited; ingest sleeps between calls on purpose.

## Design

- Ingest: `getSignaturesForAddress` → `getTransaction` (`jsonParsed`).
- Schema: `wallets`, `transactions` (signature PK, raw JSON kept),
  `programs_touched`, `token_transfers`, `sol_transfers`, `checkpoints`.
  SQLite by default; `schema_postgres.sql` is the Postgres version
  (JSONB + BOOLEAN), same `ON CONFLICT (signature)` upsert pattern.
- Idempotent: re-ingesting a signature replaces its rows, never duplicates.
  Checkpoints record oldest/newest signature for resumable backfill.

## Roadmap

- M1 (done): schema + ingest + queries + dashboard + tests.
- M2: paginated backfill with before-cursor, token in/out netting.
- M3: charts, multi-wallet compare, CSV export.
