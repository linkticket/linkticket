data "terraform_remote_state" "network" {
  backend = "s3"
  config = {
    bucket = "linkticket-tfstate-2026-dev"
    key    = "dev/network/terraform.tfstate"
    region = "ap-northeast-2"
  }
}

data "terraform_remote_state" "data" {
  backend = "s3"
  config = {
    bucket = "linkticket-tfstate-2026-dev"
    key    = "dev/data/terraform.tfstate"
    region = "ap-northeast-2"
  }
}

module "efs" {
  source = "../../../modules/efs"

  project                  = "linkticket"
  env                      = "dev"
  vpc_id                   = data.terraform_remote_state.network.outputs.vpc_id
  private_eks_subnet_ids   = data.terraform_remote_state.network.outputs.private_eks_subnet_ids
  private_eks_subnet_cidrs = data.terraform_remote_state.network.outputs.private_eks_subnet_cidrs
  kms_key_arn              = data.terraform_remote_state.data.outputs.data_kms_key_arn
}

output "efs_file_system_id" {
  value = module.efs.efs_file_system_id
}

output "efs_file_system_arn" {
  value = module.efs.efs_file_system_arn
}

output "efs_dns_name" {
  value = module.efs.efs_dns_name
}

output "efs_security_group_id" {
  value = module.efs.efs_security_group_id
}
