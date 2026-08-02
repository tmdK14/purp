output "app_project" {
  description = "The purp-app Pages project name."
  value       = cloudflare_pages_project.app.name
}

output "web_project" {
  description = "The purp-win Pages project name."
  value       = cloudflare_pages_project.web.name
}

output "app_subdomain" {
  description = "Default pages.dev subdomain for the app project."
  value       = cloudflare_pages_project.app.subdomain
}

output "web_subdomain" {
  description = "Default pages.dev subdomain for the web project."
  value       = cloudflare_pages_project.web.subdomain
}
