terraform {
  required_version = ">= 1.15.0, < 2.0.0"

  required_providers {
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "= 5.29.0"
    }
  }

  # Local state (default backend). State contains the uploader service token
  # secret: it is git-ignored (*.tfstate) and must never be committed.
}

# The API token is read from the CLOUDFLARE_API_TOKEN environment variable.
# Never pass it as a Terraform variable or store it in a file.
provider "cloudflare" {}
