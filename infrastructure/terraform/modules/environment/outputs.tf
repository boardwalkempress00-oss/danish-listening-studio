output "d1_database_id" {
  description = "D1 database ID (wrangler d1_databases.database_id)."
  value       = cloudflare_d1_database.main.id
}

output "d1_database_name" {
  description = "D1 database name (wrangler d1_databases.database_name)."
  value       = cloudflare_d1_database.main.name
}

output "r2_bucket_name" {
  description = "Private R2 bucket name (wrangler r2_buckets.bucket_name)."
  value       = cloudflare_r2_bucket.media.name
}

output "access_application_aud" {
  description = "Access application AUD tag, used by the Worker to validate Cf-Access-Jwt-Assertion."
  value       = cloudflare_zero_trust_access_application.app.aud
}

output "access_team_domain" {
  description = "Zero Trust team domain (passthrough), used by the Worker to fetch Access signing keys."
  value       = var.access_team_domain
}

output "uploader_service_token_client_id" {
  description = "Client ID of the uploader service token (CF-Access-Client-Id)."
  value       = cloudflare_zero_trust_access_service_token.uploader.client_id
}

output "uploader_service_token_client_secret" {
  description = "Client secret of the uploader service token (CF-Access-Client-Secret). Only available at creation time."
  value       = cloudflare_zero_trust_access_service_token.uploader.client_secret
  sensitive   = true
}

output "monitor_service_token_client_id" {
  description = "Client ID of the monitor service token (deployment smoke tests and monitoring)."
  value       = cloudflare_zero_trust_access_service_token.monitor.client_id
}

output "monitor_service_token_client_secret" {
  description = "Client secret of the monitor service token. Only available at creation time."
  value       = cloudflare_zero_trust_access_service_token.monitor.client_secret
  sensitive   = true
}

output "app_hostname" {
  description = "Hostname of the environment (passthrough), used for the Worker route and smoke tests."
  value       = var.app_hostname
}

output "account_id" {
  description = "Cloudflare account ID (passthrough), used by Wrangler."
  value       = var.account_id
}

output "allowed_emails" {
  description = "Owner email addresses (passthrough), for the Worker's ALLOWED_EMAILS."
  value       = var.allowed_emails
}
