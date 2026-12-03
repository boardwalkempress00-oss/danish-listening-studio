variable "account_id" {
  description = "Cloudflare account ID."
  type        = string
}

variable "app_hostname" {
  description = "Hostname of this environment's app/API, protected by Cloudflare Access."
  type        = string
}

variable "allowed_emails" {
  description = "Email addresses allowed through the owner Access policy."
  type        = list(string)
}

variable "access_team_domain" {
  description = "Zero Trust team domain, e.g. <team>.cloudflareaccess.com (created manually)."
  type        = string
}
