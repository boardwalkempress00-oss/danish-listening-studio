module "environment" {
  source = "../../modules/environment"

  # Fixed per root module so this state can only ever manage prod resources.
  environment = "prod"

  account_id         = var.account_id
  app_hostname       = var.app_hostname
  allowed_emails     = var.allowed_emails
  access_team_domain = var.access_team_domain
}
