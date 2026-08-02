# Plan 6A.1 — Verification toolchain provenance (Option B: pinned user-space)

Installed into gitignored `.tools/bin` from official release sources; SHA-256 verified
(no `curl|sh`, no root, no creds in args).

| Tool | Version | Source | SHA-256 (downloaded artifact) | Verified |
|---|---|---|---|---|
| Terraform | 1.9.8 | releases.hashicorp.com | 2667de56106bc6707968286357e29c20f8dbbb2f429ef57099b04994f82d9684 | ✅ vs SHA256SUMS |
| TFLint | 0.53.0 | github terraform-linters/tflint | 76c0fb7fcec89cfb3661fe5840736d74bacbfd89bf1829bd788cf47a1c9ee1ad | ✅ vs checksums.txt |
| Conftest | 0.56.0 | github open-policy-agent/conftest | 22806c17bcf7003139885526cd1df158a6d3a141d9d92ee461f9ad679f0baae2 | ✅ vs checksums.txt |
| Infracost | 0.10.39 | github infracost/infracost | 5a63fde2d8c3a34e97dba969fd7299bcd63be264ba59cd2564a423ba50eb7f2b | ✅ vs .sha256 |
| Checkov | 3.2.533 | PyPI (pip --user, >=3.2,<3.3) | (pip-resolved wheel) | ✅ import + --version |
| Trivy | — | github aquasecurity/trivy | — | ❌ v0.55.0 checksums URL 404; **Checkov used as the maintained IaC scanner** |
| Node/npm | 24.13.1 / 11.8.0 | preinstalled | — | in use |
| Python | 3.14 (`apps/api/.venv`) | preinstalled | — | in use |
