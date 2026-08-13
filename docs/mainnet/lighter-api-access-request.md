# Lighter API access request (draft)

Draft message requesting server-side API access for programmatic trading on
Robinhood-Chain Lighter mainnet. Fill in the two `[...]` placeholders before
sending. Send to Lighter support / the RH-Lighter integrations contact.

**Status:** static outbound IPs are ENABLED and verified for the signing service
(egress confirmed as `208.77.246.242`). If you also enable them for the
emergency/monitoring service, add its addresses to the list below — otherwise
delete that line, since only the signing service submits transactions.

---

**Subject:** API trading access for mainnet account 1221 — server egress currently blocked (code 20558)

Hello,

I operate a single-account automated trading setup on Robinhood-Chain Lighter
mainnet and I'm requesting that my server egress IPs be permitted to submit
transactions, or guidance on the correct process for programmatic API access.

**Account details**

- Lighter mainnet account index: **1221**
- L1 owner address: **0xeCd32B979dB39B450e6aE21f4741C7a94488Fb4D**
- Collateral: 24.60 USDG, deposited successfully via the CCTP intent-address
  bridge on chain 4663 (both deposits completed and credited)
- Market of interest: ETH (market_id 0)
- Integration: the official `lighter-sdk` 1.1.2 with the native signer

**What works and what doesn't**

All read endpoints succeed from my servers (HTTP 200): `accountsByL1Address`,
`account`, `accountActiveOrders`, `nextNonce`, `apikeys`, `orderBooks`,
`orderBookOrders`.

`POST /api/v1/sendTx` is rejected:

```
HTTP 400
{"code": 20558, "message": "You are accessing Lighter from a restricted jurisdiction."}
```

I want to be transparent about how I diagnosed this: the identical request
submitted from my own residential connection is processed normally (it returns
`21120 invalid signature` for a deliberately malformed test payload, rather than
20558). That indicates the rejection is triggered by the datacenter origin of
the traffic rather than by my own jurisdiction. I am located in and operating
from **[YOUR JURISDICTION]**, which I understand is not on your restricted list.

I have not attempted to work around this — no VPN, proxy, or relaying — because
I'd rather have properly sanctioned access than an arrangement that puts my
account at risk.

**What I'm asking for**

Permission for my server egress IPs to submit transactions for account 1221, or
whatever your standard process is for API/institutional access.

I have enabled static outbound IPs so I can give you a fixed set rather than
rotating addresses. All transaction submission originates from this pool
(Singapore region):

- `208.77.246.240`
- `208.77.246.241`
- `208.77.246.242`

One point I want to be upfront about: my host provisions these as *shared*
static IPs, so they are not exclusively mine. If you need addresses attributable
solely to my account I can look into a dedicated allocation — or, if you'd
rather scope access at the account level (account index 1221) instead of by IP,
that works equally well for me. Please tell me which you prefer.

**Scope of the integration**, in case it's useful for review:

- One dedicated account and one dedicated API key
- Order types limited to marketable limit orders and reduce-only exits
- No withdrawal or transfer capability — those operations are structurally
  denied at my signing boundary and cannot be invoked
- An independent controller that cancels and flattens positions if the platform
  becomes unhealthy

Happy to provide any further verification you need — signed message from the
owner address, KYC, or a call.

Thank you,
[YOUR NAME]
