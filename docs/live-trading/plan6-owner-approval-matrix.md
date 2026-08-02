# Human Owner + Approval Matrix (fillable)

Names are intentionally **blank** — they are not invented. Each role is
**BLOCKED_REQUIRED** until a real human is named with an approval artifact. An automated
agent cannot fill or approve any of these.

| Role | Name | Organization | Contact | Authority | Required approvals | Approval artifact | Current status |
|---|---|---|---|---|---|---|---|
| Product owner |  |  |  | Product scope, feature gating, launch staging | 6A.1 scope; staged-launch controls; disclosures wording | signed doc / PR approval | **BLOCKED_REQUIRED** |
| Qualified legal counsel |  |  |  | Legal adequacy, disclosures, jurisdictions, ToS, DPAs | autonomous-trading + financial-risk disclosures; jurisdiction/eligibility rules; provider DPAs; fee disclosure | signed legal memo | **BLOCKED_REQUIRED** |
| Compliance owner |  |  |  | Eligibility + sanctions/wallet-screening policy | screening policy + match handling; eligibility ruleset; audit-trail review | signed policy | **BLOCKED_REQUIRED** |
| Security owner |  |  |  | Signer custody, secrets, IAM, network, CSP, pentest | custody model post-compatibility-proof; IAM/state design; CSP; deployed-system assessment | signed security review | **BLOCKED_REQUIRED** |
| Operations owner |  |  |  | Infra provisioning, deploy/rollback, on-call, drills | 6A.2 provisioning; deploy/rollback; runbook rehearsals | signed runbook + apply approval | **BLOCKED_REQUIRED** |
| Launch authority |  |  |  | Go/no-go for each gate + public launch | Gate 1/2/3/4 approvals; public-launch authorization | signed go/no-go | **BLOCKED_REQUIRED** |
| Mainnet approver 1 |  |  |  | One half of the two-person mainnet rule | mainnet enablement; canary go | co-signed approval | **BLOCKED_REQUIRED** |
| Mainnet approver 2 |  |  |  | Second half of the two-person mainnet rule | mainnet enablement; canary go | co-signed approval | **BLOCKED_REQUIRED** |

## Approvals that unlock the next step

| Approval | Approver(s) | Unlocks |
|---|---|---|
| Plan 6A.1 review package + Terraform plan + resource inventory + cost + destructive-action inventory + security review | Ops + Security + Launch | 6A.2 provisioning |
| 6A.2 verified (managed PG, deploy, drills, staging CSP) | Ops + Security | Gate-1 order/deposit tasks |
| Gate 1 package | Launch | Gate 2 (private mainnet canary) |
| Mainnet enablement + caps | Mainnet approver 1 **and** 2 (two-person) | canary execution |
| Successful independently-reviewed canary | Security (external) + Launch | Gate 3 (staged public launch) |
| Fee-collection architecture | Product + Legal + Security | Gate 4 (fee collection) |
