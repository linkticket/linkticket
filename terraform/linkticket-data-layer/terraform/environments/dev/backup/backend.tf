terraform {
  required_version = ">= 1.10.0"

  # 데이터 계층과 state를 분리: 백업 설정 변경이 RDS·Redis·시크릿 state를 건드리지 않게 한다
  backend "s3" {
    bucket       = "linkticket-tfstate-2026-dev"
    key          = "dev/backup/terraform.tfstate"
    region       = "ap-northeast-2"
    encrypt      = true
    use_lockfile = true
  }

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.70"
    }
  }
}
