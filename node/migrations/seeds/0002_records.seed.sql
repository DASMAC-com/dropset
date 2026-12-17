-- The seed for migration 2: a small manifest as it stands at version 1, with
-- each created_at off its default so a lost column cannot hide behind it.

INSERT INTO manifest_asset (symbol, created_at) VALUES
('ETH', '2026-01-01T00:00:00Z'),
('USDC', '2026-01-01T00:00:00Z');

INSERT INTO manifest_venue (name, exchange, created_at)
VALUES ('kraken', 'kraken', '2026-01-02T00:00:00Z');

INSERT INTO manifest_market (id, venue, base, quote, created_at)
VALUES ('kraken:ETH-USDC', 'kraken', 'ETH', 'USDC', '2026-01-03T00:00:00Z');
