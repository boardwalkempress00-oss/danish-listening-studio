variable "account_id" {
  description = "Cloudflare account ID that owns every resource of this environment."
  type        = string

  validation {
    condition     = can(regex("^[0-9a-f]{32}$", var.account_id))
    error_message = "account_id must be a 32-character lowercase hexadecimal Cloudflare account ID."
  }
}

variable "environment" {
  description = "Environment name. Each environment has its own root module and state (ADR 0004)."
  type        = string

  validation {
    condition     = contains(["dev", "test", "prod"], var.environment)
    error_message = "environment must be one of: dev, test, prod."
  }
}

variable "name_prefix" {
  description = "Prefix for every resource name. Names are <prefix>-<environment>[-suffix], so environments cannot collide."
  type        = string
  default     = "dls"

  validation {
    condition     = can(regex("^[a-z][a-z0-9]{1,15}$", var.name_prefix))
    error_message = "name_prefix must be 2-16 lowercase alphanumeric characters starting with a letter."
  }
}

variable "r2_location_hint" {
  description = "R2 bucket location hint (e.g. weur, eeur, wnam, enam, apac, oc)."
  type        = string
  default     = "weur"

  validation {
    condition     = contains(["apac", "eeur", "enam", "weur", "wnam", "oc"], var.r2_location_hint)
    error_message = "r2_location_hint must be one of: apac, eeur, enam, weur, wnam, oc."
  }
}

variable "app_hostname" {
  description = "Hostname protected by the Access application (the environment's app/API hostname), e.g. dls-dev.example.com."
  type        = string

  validation {
    condition     = can(regex("^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\\.)+[a-z]{2,63}$", var.app_hostname))
    error_message = "app_hostname must be a lowercase fully qualified hostname without scheme, port or path."
  }
}

variable "access_team_domain" {
  description = "Zero Trust team domain (e.g. example.cloudflareaccess.com). Created manually; passed through to outputs for Wrangler/Worker JWT validation."
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9-]+\\.cloudflareaccess\\.com$", var.access_team_domain))
    error_message = "access_team_domain must look like <team>.cloudflareaccess.com."
  }
}

variable "access_session_duration" {
  description = "Access session duration for the owner (Go duration format, e.g. 24h)."
  type        = string
  default     = "24h"

  validation {
    condition     = can(regex("^[0-9]+(m|h)$", var.access_session_duration))
    error_message = "access_session_duration must be a whole number of minutes or hours, e.g. 30m or 24h."
  }
}

variable "allowed_emails" {
  description = "Email addresses allowed through the owner Access policy."
  type        = list(string)

  validation {
    condition     = length(var.allowed_emails) > 0
    error_message = "allowed_emails must contain at least one email address."
  }

  validation {
    condition     = alltrue([for e in var.allowed_emails : can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", e))])
    error_message = "Every entry of allowed_emails must be an email address."
  }
}

variable "uploader_service_token_duration" {
  description = "Validity of the local uploader service token (e.g. 8760h = 1 year, or forever)."
  type        = string
  default     = "8760h"

  validation {
    condition     = can(regex("^([0-9]+h|forever)$", var.uploader_service_token_duration))
    error_message = "uploader_service_token_duration must be a number of hours (e.g. 8760h) or forever."
  }
}
