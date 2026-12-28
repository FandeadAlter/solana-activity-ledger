-- Postgres version of the M1 schema (SQLite is the zero-setup default in ledger.py).
-- Differences: raw_json/err_json become JSONB, success becomes BOOLEAN,
-- upserts use the same ON CONFLICT (signature) DO UPDATE pattern.
CREATE TABLE IF NOT EXISTS wallets (
  address TEXT PRIMARY KEY, label TEXT,
  first_seen_at TIMESTAMPTZ DEFAULT now()
);
CREATE TABLE IF NOT EXISTS transactions (
  signature TEXT PRIMARY KEY,
  wallet_address TEXT NOT NULL REFERENCES wallets(address),
  slot BIGINT, block_time BIGINT, fee_lamports BIGINT,
  success BOOLEAN NOT NULL DEFAULT TRUE,
  err_json JSONB, raw_json JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tx_wallet_time ON transactions(wallet_address, block_time);
CREATE TABLE IF NOT EXISTS programs_touched (
  signature TEXT NOT NULL REFERENCES transactions(signature),
  program_id TEXT NOT NULL, PRIMARY KEY (signature, program_id)
);
CREATE TABLE IF NOT EXISTS token_transfers (
  signature TEXT NOT NULL REFERENCES transactions(signature),
  mint TEXT, source TEXT, destination TEXT, amount TEXT, decimals INT,
  PRIMARY KEY (signature, mint, source, destination, amount)
);
CREATE TABLE IF NOT EXISTS sol_transfers (
  signature TEXT NOT NULL REFERENCES transactions(signature),
  source TEXT, destination TEXT, lamports BIGINT,
  PRIMARY KEY (signature, source, destination, lamports)
);
CREATE TABLE IF NOT EXISTS checkpoints (
  wallet_address TEXT PRIMARY KEY REFERENCES wallets(address),
  oldest_signature TEXT, newest_signature TEXT, updated_at TIMESTAMPTZ DEFAULT now()
);
