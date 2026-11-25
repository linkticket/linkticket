terraform {
  required_version = ">= 1.10.0"

  backend "s3" {
    bucket       = "linkticket-tfstate-2026-dev"
    key          = "dev/addons/terraform.tfstate"
    region       = "ap-northeast-2"
    encrypt      = true
    use_lockfile = true
  }
}