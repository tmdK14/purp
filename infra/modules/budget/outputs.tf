output "budget_id" {
  description = "The billing budget resource id."
  value       = google_billing_budget.budget.id
}

output "monthly_amount" {
  description = "Configured monthly budget amount."
  value       = var.monthly_amount
}
