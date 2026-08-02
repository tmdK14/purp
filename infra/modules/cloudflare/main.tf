# Module: cloudflare
# Purpose: Declare the two Cloudflare Pages projects (purp-app at app.purp.win,
# purp-win the marketing/market-data site) and their DNS records. Matches the
# existing wrangler.toml projects (apps/app -> "purp-app", apps/web -> "purp-win").
#
# NO secret values: the Cloudflare API token is provided to the provider via an
# environment variable at plan/apply time (CLOUDFLARE_API_TOKEN), NEVER hardcoded
# here and NEVER stored as a resource attribute.

resource "cloudflare_pages_project" "app" {
  account_id        = var.account_id
  name              = var.app_project_name # "purp-app"
  production_branch = var.production_branch

  build_config {
    build_command   = "npm run build"
    destination_dir = "out" # pages_build_output_dir in apps/app/wrangler.toml
  }

  deployment_configs {
    production {
      compatibility_date = var.compatibility_date
      # NON-secret build/runtime vars only. Secrets are set out-of-band in the
      # Cloudflare dashboard / wrangler, never in Terraform state.
      environment_variables = var.app_plain_vars
    }
  }
}

resource "cloudflare_pages_project" "web" {
  account_id        = var.account_id
  name              = var.web_project_name # "purp-win"
  production_branch = var.production_branch

  build_config {
    build_command   = "npm run build"
    destination_dir = "out"
  }

  deployment_configs {
    production {
      compatibility_date    = var.compatibility_date
      environment_variables = var.web_plain_vars
    }
  }
}

# Custom-domain DNS records (CNAME to the Pages projects).
resource "cloudflare_record" "app_domain" {
  count   = var.app_hostname == null ? 0 : 1
  zone_id = var.zone_id
  name    = var.app_hostname
  type    = "CNAME"
  content = "${var.app_project_name}.pages.dev"
  proxied = true
}

resource "cloudflare_record" "web_domain" {
  count   = var.web_hostname == null ? 0 : 1
  zone_id = var.zone_id
  name    = var.web_hostname
  type    = "CNAME"
  content = "${var.web_project_name}.pages.dev"
  proxied = true
}

# Attach custom domains to the Pages projects.
resource "cloudflare_pages_domain" "app" {
  count        = var.app_hostname == null ? 0 : 1
  account_id   = var.account_id
  project_name = cloudflare_pages_project.app.name
  domain       = var.app_hostname
}

resource "cloudflare_pages_domain" "web" {
  count        = var.web_hostname == null ? 0 : 1
  account_id   = var.account_id
  project_name = cloudflare_pages_project.web.name
  domain       = var.web_hostname
}
