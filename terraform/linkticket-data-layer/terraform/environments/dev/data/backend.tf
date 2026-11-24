terraform {
  required_version = ">= 1.10.0"

  backend "s3" {
    bucket       = "linkticket-tfstate-2026-dev"
    key          = "dev/data/terraform.tfstate"
    region       = "ap-northeast-2"
    encrypt      = true
    use_lockfile = true
  }

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.70"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }
}
