output "channel_ids" {
  description = "Map of channel display_name -> channel id."
  value       = { for k, c in google_monitoring_notification_channel.channel : k => c.id }
}

output "policy_ids" {
  description = "Map of policy display_name -> policy id."
  value       = { for k, p in google_monitoring_alert_policy.policy : k => p.id }
}
