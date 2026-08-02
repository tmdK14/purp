# IaC toolchain — pinned versions + exact check commands (Plan 6A.1)

None of these tools are installed in the authoring environment. They run in a
tool-provisioned CI / reviewer environment. This file pins the **constraints**; the
exact patch is locked in the CI workflow (authoritative source = each tool's GitHub
releases). **STOP** if any tool cannot run the required policy set — do not weaken the
policy to make a tool pass.

## Pinned tool versions (constraints; exact patch pinned in CI)

| Tool       | Constraint   | Purpose                                                        |
|------------|--------------|----------------------------------------------------------------|
| terraform  | `~> 1.9`     | fmt / validate / plan (never apply in 6A.1)                     |
| tflint     | `~> 0.53`    | Terraform lint + provider rulesets (google)                    |
| trivy      | `~> 0.55`    | IaC misconfig scan (maintained replacement for archived tfsec) |
| checkov    | `~> 3.2`     | policy-as-code static analysis                                 |
| conftest   | `~> 0.56`    | OPA/rego policy gate (`infra/policy/*.rego`)                   |
| infracost  | `~> 0.10`    | cost breakdown / diff against `cost-model.md`                  |

> `trivy config` replaces `tfsec` (tfsec is archived and folded into trivy). The
> tfsec policy set is preserved by trivy's built-in Terraform checks plus the
> `infra/policy` rego bundle shared with conftest.

## Exact check commands (per environment; run from the env dir)

The canonical gate for the plan-validated target env (`infra/envs/testnet-staging`):

```bash
cd infra/envs/testnet-staging

# 1. Formatting (repo-wide, non-mutating check)
terraform fmt -check -recursive ../../

# 2. Init WITHOUT touching remote state (6A.1 rule)
terraform init -backend=false

# 3. Validate
terraform validate

# 4. Lint
tflint --init
tflint --recursive

# 5. Static misconfig scan (tfsec replacement)
trivy config --exit-code 1 --severity HIGH,CRITICAL ../../

# 6. Policy-as-code
checkov -d ../../ --quiet

# 7. Custom OPA/rego guardrails (signer-private, no-owner, prevent_destroy,
#    mainnet-disabled-by-default, pinned module sources, no secret_data)
conftest test --policy ../../policy ../../

# 8. Cost model
infracost breakdown --path .

# 9. Plan WITHOUT refresh, saved for review (NEVER applied in 6A.1)
terraform plan -refresh=false -out=plan.tfplan
```

## No-apply guard (CI must enforce)

CI fails the job if any of these appear in a 6A.1 workflow or saved plan pipeline:

```bash
grep -REn 'terraform[[:space:]]+(apply|import|state[[:space:]]+(rm|mv|push))' .github/ infra/ && exit 1 || true
```

`conftest` additionally rejects any `-backend=false`-omitted init and any workflow
step that mutates state. A saved plan is bound to
`{git_commit, terraform_lock_hash, tfvars_hash, module_source_hashes}`; a stale plan is
never eligible for a later apply (enforced at the 6A.2 gate, Group 23).

## Ordering / failure policy

- `fmt` and `validate` are blocking (syntax/format).
- `tflint`, `trivy`, `checkov`, `conftest` are all blocking (security/policy).
- `infracost` is advisory but must be diffed against `cost-model.md`; a >20% drift
  requires a cost-model update before merge.
- If a tool version bump breaks a rule, record a decision report; do not silence the
  rule to pass CI.
