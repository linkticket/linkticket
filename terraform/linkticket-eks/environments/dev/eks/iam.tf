variable "project" {
  type    = string
  default = "linkticket"
}

variable "env" {
  type    = string
  default = "dev"
}

variable "team_admin_arns" {
  type    = map(string)
  default = {}
}

variable "loki_s3_bucket_arn" {
  type    = string
  default = "arn:aws:s3:::linkticket-dev-loki-logs"
}

variable "soar_lambda_arn" {
  type    = string
  default = "arn:aws:lambda:ap-northeast-2:797260139437:function:linkticket-dev-soar-*"
}

variable "soar_waf_ip_set_arn" {
  type    = string
  default = "arn:aws:wafv2:ap-northeast-2:797260139437:regional/ipset/linkticket-dev-*"
}

module "eks_iam" {
  source = "../../../modules/eks-iam"

  project             = var.project
  env                 = var.env
  cluster_name        = module.eks.eks_cluster_name
  oidc_issuer_url     = module.eks.oidc_issuer_url
  team_admin_arns     = var.team_admin_arns
  loki_s3_bucket_arn  = var.loki_s3_bucket_arn
  soar_lambda_arn     = var.soar_lambda_arn
  soar_waf_ip_set_arn = var.soar_waf_ip_set_arn
}

output "eso_role_arn" {
  value = module.eks_iam.eso_role_arn
}

output "alb_controller_role_arn" {
  value = module.eks_iam.alb_controller_role_arn
}

output "karpenter_controller_role_arn" {
  value = module.eks_iam.karpenter_controller_role_arn
}

output "karpenter_node_role_name" {
  value = module.eks_iam.karpenter_node_role_name
}

output "loki_role_arn" {
  value = module.eks_iam.loki_role_arn
}

output "soar_role_arn" {
  value = module.eks_iam.soar_role_arn
}
output "efs_csi_role_arn" {
  value = module.eks_iam.efs_csi_role_arn
}

output "quarantine_controller_role_arn" {
  value = module.eks_iam.quarantine_controller_role_arn
}