terraform {
  required_version = ">= 1.15.0, < 2.0.0"

  required_providers {
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "= 5.29.0"
    }
  }

  # Remote state in a private R2 bucket (ADR 0010). The settings, apart from credentials, are
  # in backend.hcl (copy backend.hcl.example): terraform init -backend-config=backend.hcl.
  # The R2 credentials come from AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY (a bucket-scoped
  # R2 token). State contains service token secrets: it never leaves that bucket and is never
  # committed (*.tfstate is git-ignored).
  backend "s3" {}
}

# The API token is read from the CLOUDFLARE_API_TOKEN environment variable.
# Never pass it as a Terraform variable or store it in a file.
provider "cloudflare" {}
