#!/usr/bin/env sh
# Lighter mainnet geoblock probe.
#
# Run this on a candidate host BEFORE migrating anything to it. It reports where
# the host's egress IP appears to be, confirms the public read API is reachable,
# and then sends ONE deliberately-malformed transaction to /api/v1/sendTx.
#
# The payload is intentionally invalid ({} is not a signed transaction), so it
# cannot place an order, move funds, or change any account state. We only care
# WHICH refusal comes back:
#
#   code 21120 "invalid signature"        -> NOT geoblocked. The write path is
#                                            reachable; it rejected our junk
#                                            payload on its merits.
#   code 20558 "restricted jurisdiction"  -> geoblocked. The host is treated as
#                                            being in a restricted country.
#
# Usage:  sh lighter_geoblock_probe.sh
set -u

API="https://api.rh.lighter.xyz"

echo "== egress identity =="
curl -s -m 15 "https://ipinfo.io/json" 2>/dev/null \
  | tr -d '{}"' | tr ',' '\n' | grep -E '^\s*(ip|city|region|country|org)' \
  || echo "  (could not resolve egress identity)"

echo
echo "== read path (expect code 200) =="
curl -s -m 15 "$API/api/v1/orderBooks" 2>/dev/null | cut -c1-80
echo

echo "== write path (malformed payload on purpose; changes nothing) =="
RESP=$(curl -s -m 20 -X POST "$API/api/v1/sendTx" \
  -H "Content-Type: application/x-www-form-urlencoded" \
  --data "tx_type=8&tx_info={}" 2>/dev/null)
echo "$RESP" | tr -d '\n' | cut -c1-200
echo
echo

case "$RESP" in
  *20558*)
    echo "RESULT: GEOBLOCKED -- this host is treated as a restricted jurisdiction."
    echo "        Do not migrate here."
    ;;
  *21120*|*invalid\ signature*)
    echo "RESULT: NOT GEOBLOCKED -- the write path accepted the request and"
    echo "        rejected it on signature grounds, which is the expected"
    echo "        response for a junk payload. This host is viable."
    ;;
  *)
    echo "RESULT: INCONCLUSIVE -- unexpected response above. Do not assume it is"
    echo "        viable; re-run, and check the read path succeeded first."
    ;;
esac
