variable "enable_nat" {
  description = "NAT Gateway 생성 토글 (야간 비용 절감 시 false로 apply 가능)"
  type        = bool
  default     = true
}

module "vpc" {
  source = "../../../modules/vpc"

  project_name = "linkticket"
  env          = "dev"
  cluster_name = "linkticket-dev-eks"
  enable_nat   = var.enable_nat
}

output "vpc_id" {
  value = module.vpc.vpc_id
}

output "vpc_cidr" {
  value = module.vpc.vpc_cidr
}

output "public_subnet_ids" {
  value = module.vpc.public_subnet_ids
}

output "public_subnet_cidrs" {
  value = module.vpc.public_subnet_cidrs
}

output "private_eks_subnet_ids" {
  value = module.vpc.private_eks_subnet_ids
}

output "private_eks_subnet_cidrs" {
  value = module.vpc.private_eks_subnet_cidrs
}

output "private_db_subnet_ids" {
  value = module.vpc.private_db_subnet_ids
}

output "private_db_subnet_cidrs" {
  value = module.vpc.private_db_subnet_cidrs
}

output "private_cache_subnet_ids" {
  value = module.vpc.private_cache_subnet_ids
}

output "private_cache_subnet_cidrs" {
  value = module.vpc.private_cache_subnet_cidrs
}
