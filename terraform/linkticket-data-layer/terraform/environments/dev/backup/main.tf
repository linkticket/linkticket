# 백업 계층 (dev/backup) - 영구 유지. data 계층 출력값만 참조한다.

data "terraform_remote_state" "data" {
  backend = "s3"

  config = {
    bucket = "linkticket-tfstate-2026-dev"
    key    = "dev/data/terraform.tfstate"
    region = "ap-northeast-2"
  }
}

# data 계층은 RDS ARN을 출력하지 않으므로 식별자로 조회한다 (정지 상태여도 조회 가능)
data "aws_db_instance" "target" {
  db_instance_identifier = data.terraform_remote_state.data.outputs.rds_identifier
}

data "terraform_remote_state" "efs" {
  backend = "s3"

  config = {
    bucket = "linkticket-tfstate-2026-dev"
    key    = "dev/efs/terraform.tfstate"
    region = "ap-northeast-2"
  }

  defaults = {
    efs_file_system_arn = ""
  }
}

module "backup" {
  source = "../../../modules/backup"

  project_name = "linkticket"
  env          = "dev"

  rds_arn     = data.aws_db_instance.target.db_instance_arn
  kms_key_arn = data.terraform_remote_state.data.outputs.data_kms_key_arn
  efs_arn     = data.terraform_remote_state.efs.outputs.efs_file_system_arn
}

output "backup_vault_name" {
  value = module.backup.backup_vault_name
}

output "backup_plan_id" {
  value = module.backup.backup_plan_id
}

output "backup_role_arn" {
  value = module.backup.backup_role_arn
}

output "rds_arn" {
  value = data.aws_db_instance.target.db_instance_arn
}
