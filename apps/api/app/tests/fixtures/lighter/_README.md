# Lighter API fixtures (Plan 2)

Sanitized official-response shapes for deterministic contract tests. Contains
NO real account ids, API keys, tokens, wallet addresses, or tx signatures —
every identifier is a synthetic placeholder.

- `order_book_details.json` — [LIVE] sanitized sample from api.rh-testnet.lighter.xyz (2026-08-01); real market shapes, public data only.
- All other files — [DOC] synthetic instances of the documented wire structs
  (see docs/live-trading/lighter-api-contract.md §4/§6/§7).

Placeholders: account_index 900001/900002, api_key_index 7, client_order_index
100001..., order_index 500001..., trade_id 700001..., L1 address
0x00000000000000000000000000000000deadbeef.
