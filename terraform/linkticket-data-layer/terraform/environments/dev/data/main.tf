# 데이터 계층 (dev/data) - 영구 유지, 야간 destroy 대상 아님
# network 계층 출력값만 참조한다. eks 계층은 매일 destroy되므로 절대 참조하지 않는다.

data "terraform_remote_state" "network" {
  backend = "s3"

  config = {
    bucket = "linkticket-tfstate-2026-dev"
    key    = "dev/network/terraform.tfstate"
    region = "ap-northeast-2"
  }
}

module "data" {
  source = "../../../modules/data"

  project_name = "linkticket"
  env          = "dev"

  vpc_id                   = data.terraform_remote_state.network.outputs.vpc_id
  private_db_subnet_ids    = data.terraform_remote_state.network.outputs.private_db_subnet_ids
  private_cache_subnet_ids = data.terraform_remote_state.network.outputs.private_cache_subnet_ids
  app_ingress_cidrs        = data.terraform_remote_state.network.outputs.private_eks_subnet_cidrs
}

output "rds_identifier" {
  value = module.data.rds_identifier
}

output "rds_endpoint" {
  value = module.data.rds_endpoint
}

output "rds_port" {
  value = module.data.rds_port
}

output "rds_db_name" {
  value = module.data.rds_db_name
}

output "rds_master_secret_arn" {
  value = module.data.rds_master_secret_arn
}

output "redis_primary_endpoint" {
  value = module.data.redis_primary_endpoint
}

output "app_secret_arns" {
  value = module.data.app_secret_arns
}

output "app_secret_names" {
  value = module.data.app_secret_names
}

output "data_kms_key_arn" {
  value = module.data.data_kms_key_arn
}

output "rds_security_group_id" {
  value = module.data.rds_security_group_id
}

output "redis_security_group_id" {
  value = module.data.redis_security_group_id
}

output "argocd_repo_secret_arn" {
  value = module.data.argocd_repo_secret_arn
}

output "argocd_repo_secret_name" {
  value = module.data.argocd_repo_secret_name
}
