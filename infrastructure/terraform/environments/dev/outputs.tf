output "d1_database_id" {
  value = module.environment.d1_database_id
}

output "d1_database_name" {
  value = module.environment.d1_database_name
}

output "r2_bucket_name" {
  value = module.environment.r2_bucket_name
}

output "access_application_aud" {
  value = module.environment.access_application_aud
}

output "access_team_domain" {
  value = module.environment.access_team_domain
}

output "uploader_service_token_client_id" {
  value = module.environment.uploader_service_token_client_id
}

output "uploader_service_token_client_secret" {
  value     = module.environment.uploader_service_token_client_secret
  sensitive = true
}
