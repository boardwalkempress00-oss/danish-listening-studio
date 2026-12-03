terraform {
  required_version = ">= 1.15.0, < 2.0.0"

  required_providers {
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "= 5.29.0"
    }
  }

  # Remote state in the private R2 bucket dls-terraform-state (ADR 0010). Nothing here is
  # secret. The endpoint (AWS_ENDPOINT_URL_S3) and the bucket-scoped R2 credentials
  # (AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY) are set by scripts/infra/terraform.sh from
  # ~/.config/danish-listening-studio/cloudflare.env. The state contains service token
  # secrets: it never leaves that bucket and is never committed (*.tfstate is git-ignored).
  backend "s3" {
    bucket                      = "dls-terraform-state"
    key                         = "prod/terraform.tfstate"
    region                      = "auto"
    use_lockfile                = true
    use_path_style              = true
    skip_credentials_validation = true
    skip_metadata_api_check     = true
    skip_region_validation      = true
    skip_requesting_account_id  = true
    skip_s3_checksum            = true
  }
}

# The API token is read from the CLOUDFLARE_API_TOKEN environment variable.
# Never pass it as a Terraform variable or store it in a file.
provider "cloudflare" {}
