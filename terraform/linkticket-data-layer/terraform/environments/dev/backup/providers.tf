provider "aws" {
  region = "ap-northeast-2"

  default_tags {
    tags = {
      Project   = "linkticket"
      Env       = "dev"
      Layer     = "backup"
      ManagedBy = "terraform"
    }
  }
}
