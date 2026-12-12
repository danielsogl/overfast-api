# overfast-api infrastructure: the Hetzner Cloud server overfast-api-prod and what hangs off it.
# Applied only by .github/workflows/infra.yml; nothing is changed by hand in the Hetzner console.
terraform {
  required_version = ">= 1.13"

  required_providers {
    hcloud = {
      source  = "hetznercloud/hcloud"
      version = "~> 1.71"
    }
  }

  # State in Hetzner Object Storage (S3 API), locked by a lock file next to it, encrypted below.
  backend "s3" {
    bucket                      = "overfast-tofu-state"
    key                         = "infra.tfstate"
    region                      = "fsn1"
    endpoints                   = { s3 = "https://fsn1.your-objectstorage.com" }
    use_lockfile                = true
    use_path_style              = true
    skip_credentials_validation = true
    skip_region_validation      = true
    skip_requesting_account_id  = true
    skip_metadata_api_check     = true
    skip_s3_checksum            = true
  }

  # The state holds API-created IDs and the server's IPs: encrypted at rest with a passphrase from the CI secrets.
  encryption {
    key_provider "pbkdf2" "state" {
      passphrase = var.state_passphrase
    }
    method "aes_gcm" "state" {
      keys = key_provider.pbkdf2.state
    }
    state {
      method   = method.aes_gcm.state
      enforced = true
    }
    plan {
      method   = method.aes_gcm.state
      enforced = true
    }
  }
}

# Tokens come from the environment: HCLOUD_TOKEN (state bucket: AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY).
provider "hcloud" {}
