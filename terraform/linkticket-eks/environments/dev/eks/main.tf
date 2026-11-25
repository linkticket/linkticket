data "terraform_remote_state" "network" {
  backend = "s3"

  config = {
    bucket = "linkticket-tfstate-2026-dev"
    key    = "dev/network/terraform.tfstate"
    region = "ap-northeast-2"
  }
}

module "eks" {
  source = "../../../modules/eks"

  project_name           = "linkticket"
  env                    = "dev"
  cluster_name           = "linkticket-dev-eks"
  kubernetes_version     = "1.35"
  vpc_id                 = data.terraform_remote_state.network.outputs.vpc_id
  private_eks_subnet_ids = data.terraform_remote_state.network.outputs.private_eks_subnet_ids
  node_desired_size      = 2
}

output "eks_cluster_name" {
  value = module.eks.eks_cluster_name
}

output "eks_cluster_endpoint" {
  value = module.eks.eks_cluster_endpoint
}

output "eks_cluster_security_group_id" {
  value = module.eks.eks_cluster_security_group_id
}

output "oidc_issuer_url" {
  value = module.eks.oidc_issuer_url
}
