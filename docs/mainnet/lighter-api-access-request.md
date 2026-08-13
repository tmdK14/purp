# Lighter API access request (Discord support ticket)

Short, informal version for a Discord ticket. Fill in `[JURISDICTION]` and send.

Facts it relies on (all verified):

- account index 1221, owner `0xeCd32B979dB39B450e6aE21f4741C7a94488Fb4D`, 24.60 USDG
- reads return 200 from the servers; only `POST /api/v1/sendTx` returns `20558`
- the same payload from a residential connection returns `21120 invalid signature`
  (i.e. processed, not jurisdiction-blocked) — this is the load-bearing evidence
- static egress pool `208.77.246.240-242` (Singapore), **shared** not dedicated

---

Hey — I'm running an automated trading setup on mainnet and my server can't submit transactions.

Account index 1221 (owner `0xeCd32B979dB39B450e6aE21f4741C7a94488Fb4D`), funded with 24.60 USDG through the CCTP bridge, trading ETH.

Reads all work fine from my servers — `account`, `orderBooks`, `nextNonce`, `apikeys`, `accountActiveOrders` all return 200. But `POST /api/v1/sendTx` gives me:

```
{"code": 20558, "message": "You are accessing Lighter from a restricted jurisdiction."}
```

The same request from my home connection goes through normally (I get `21120 invalid signature` on a deliberately bad test payload instead of `20558`), so it looks like it's the datacenter IP triggering it rather than where I actually am. I'm in [JURISDICTION], which I don't think is on your restricted list. I haven't tried a VPN or proxy or anything — figured I'd just ask.

Can you allowlist my server IPs, or scope access to the account instead?

Static egress IPs (Singapore): `208.77.246.240`, `208.77.246.241`, `208.77.246.242`. Heads up that these are shared static IPs from my host rather than dedicated — if you need ones that are only mine I can look into that, or account-level access works just as well.

Setup is one account, one API key, marketable limit and reduce-only orders only, no withdrawal or transfer capability at all. Happy to verify however you need — I can sign a message from the owner address.

Thanks!
