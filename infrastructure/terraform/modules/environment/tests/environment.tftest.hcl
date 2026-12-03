# Offline tests: the provider is mocked, so no Cloudflare credentials or API calls are used.
mock_provider "cloudflare" {}

variables {
  account_id         = "00000000000000000000000000000000"
  environment        = "dev"
  app_hostname       = "dls-dev.example.com"
  allowed_emails     = ["owner@example.com"]
  access_team_domain = "example.cloudflareaccess.com"
}

run "names_are_environment_scoped" {
  command = plan

  assert {
    condition     = cloudflare_r2_bucket.media.name == "dls-dev-media"
    error_message = "Unexpected R2 bucket name."
  }

  assert {
    condition     = cloudflare_d1_database.main.name == "dls-dev"
    error_message = "Unexpected D1 database name."
  }

  assert {
    condition     = cloudflare_r2_managed_domain.media.enabled == false
    error_message = "The r2.dev managed domain must stay disabled."
  }

  assert {
    condition     = cloudflare_zero_trust_access_policy.uploader.decision == "non_identity"
    error_message = "The uploader policy must be non_identity."
  }

  assert {
    condition     = cloudflare_zero_trust_access_policy.monitor.decision == "non_identity"
    error_message = "The monitor policy must be non_identity."
  }

  assert {
    condition     = length(cloudflare_zero_trust_access_application.app.policies) == 3
    error_message = "The Access application must use exactly the owner, uploader and monitor policies."
  }
}

run "rejects_empty_allowed_emails" {
  command = plan

  variables {
    allowed_emails = []
  }

  expect_failures = [var.allowed_emails]
}

run "rejects_invalid_hostname" {
  command = plan

  variables {
    app_hostname = "https://DLS.example.com/"
  }

  expect_failures = [var.app_hostname]
}

run "rejects_unknown_environment" {
  command = plan

  variables {
    environment = "staging"
  }

  expect_failures = [var.environment]
}
