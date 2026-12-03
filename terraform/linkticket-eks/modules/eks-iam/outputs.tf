output "oidc_provider_arn" {
  value = aws_iam_openid_connect_provider.eks.arn
}

output "eso_role_arn" {
  value = aws_iam_role.eso.arn
}

output "alb_controller_role_arn" {
  value = aws_iam_role.alb.arn
}

output "karpenter_controller_role_arn" {
  value = aws_iam_role.karpenter.arn
}

output "karpenter_node_role_name" {
  value = aws_iam_role.karpenter_node.name
}

output "loki_role_arn" {
  value = aws_iam_role.loki.arn # (dev/eks/iam.tf에서는 module.eks_iam.loki_role_arn)
}

output "soar_role_arn" {
  value = aws_iam_role.soar.arn # (dev/eks/iam.tf에서는 module.eks_iam.soar_role_arn)
}
output "efs_csi_role_arn" {
  value = aws_iam_role.efs_csi.arn
}

output "quarantine_controller_role_arn" {
  value = aws_iam_role.quarantine_controller.arn
}