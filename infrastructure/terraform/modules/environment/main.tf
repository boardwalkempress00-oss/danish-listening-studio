locals {
  # All names carry the environment, so DEV, TEST and PROD can never share a resource (ADR 0004).
  base_name       = "${var.name_prefix}-${var.environment}"
  r2_bucket_name  = "${local.base_name}-media"
  d1_name         = local.base_name
  access_app_name = "${local.base_name}-app"
}

# -----------------------------------------------------------------------------
# R2: private media bucket (audio, transcripts, translations).
# No custom domain is declared; the r2.dev managed domain is explicitly disabled.
# Clients reach objects only through the authenticated Worker.
# -----------------------------------------------------------------------------
resource "cloudflare_r2_bucket" "media" {
  account_id    = var.account_id
  name          = local.r2_bucket_name
  location      = var.r2_location_hint
  storage_class = "Standard"

  # Holds the lessons: never destroyed or replaced by Terraform (remove this only deliberately).
  lifecycle {
    prevent_destroy = true
  }
}

resource "cloudflare_r2_managed_domain" "media" {
  account_id  = var.account_id
  bucket_name = cloudflare_r2_bucket.media.name
  enabled     = false
}

# -----------------------------------------------------------------------------
# D1: application database. Read replication is explicitly disabled.
# Schema migrations are applied by Wrangler, not Terraform.
# -----------------------------------------------------------------------------
resource "cloudflare_d1_database" "main" {
  account_id = var.account_id
  name       = local.d1_name

  read_replication = {
    mode = "disabled"
  }

  # Holds progress and vocabulary: never destroyed or replaced by Terraform.
  lifecycle {
    prevent_destroy = true
  }
}

# -----------------------------------------------------------------------------
# Zero Trust Access
# -----------------------------------------------------------------------------

# Service token used by the local Python uploader (machine-to-machine).
resource "cloudflare_zero_trust_access_service_token" "uploader" {
  account_id = var.account_id
  name       = "${local.base_name}-uploader"
  duration   = var.uploader_service_token_duration
}

# Service token for deployment smoke tests and monitoring. The Worker lets it read only
# /health, /usage and /me (MONITOR_CLIENT_IDS); it cannot read lessons or upload.
resource "cloudflare_zero_trust_access_service_token" "monitor" {
  account_id = var.account_id
  name       = "${local.base_name}-monitor"
  duration   = var.uploader_service_token_duration
}

# Interactive access for the owner, by email (identity provider configured manually, e.g. one-time PIN).
resource "cloudflare_zero_trust_access_policy" "owner" {
  account_id       = var.account_id
  name             = "${local.base_name}-owner"
  decision         = "allow"
  session_duration = var.access_session_duration

  include = [for email in var.allowed_emails : {
    email = {
      email = email
    }
  }]
}

# Non-interactive access for the uploader, matching only this environment's service token.
resource "cloudflare_zero_trust_access_policy" "uploader" {
  account_id = var.account_id
  name       = "${local.base_name}-uploader"
  decision   = "non_identity"

  include = [{
    service_token = {
      token_id = cloudflare_zero_trust_access_service_token.uploader.id
    }
  }]
}

resource "cloudflare_zero_trust_access_policy" "monitor" {
  account_id = var.account_id
  name       = "${local.base_name}-monitor"
  decision   = "non_identity"

  include = [{
    service_token = {
      token_id = cloudflare_zero_trust_access_service_token.monitor.id
    }
  }]
}

resource "cloudflare_zero_trust_access_application" "app" {
  account_id       = var.account_id
  name             = local.access_app_name
  type             = "self_hosted"
  domain           = var.app_hostname
  session_duration = var.access_session_duration

  destinations = [{
    type = "public"
    uri  = var.app_hostname
  }]

  app_launcher_visible       = false
  http_only_cookie_attribute = true
  same_site_cookie_attribute = "lax"
  # Return 401 instead of a login redirect when a service-token request is rejected.
  service_auth_401_redirect = true

  policies = [
    {
      id         = cloudflare_zero_trust_access_policy.owner.id
      precedence = 1
    },
    {
      id         = cloudflare_zero_trust_access_policy.uploader.id
      precedence = 2
    },
    {
      id         = cloudflare_zero_trust_access_policy.monitor.id
      precedence = 3
    },
  ]
}

# Guard against cross-environment naming mistakes.
check "environment_scoped_names" {
  assert {
    condition = alltrue([
      for n in [local.r2_bucket_name, local.d1_name, local.access_app_name] :
      startswith(n, "${var.name_prefix}-${var.environment}")
    ])
    error_message = "Every resource name must start with <name_prefix>-<environment>."
  }

  assert {
    condition     = strcontains(var.app_hostname, var.environment) || var.environment == "prod"
    error_message = "Non-production app_hostname should contain the environment name (dev/test) to avoid protecting the production hostname with a non-production Access app."
  }
}
