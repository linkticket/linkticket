output "eks_cluster_name" {
  value = aws_eks_cluster.this.name
}

output "eks_cluster_endpoint" {
  value = aws_eks_cluster.this.endpoint
}

output "eks_cluster_security_group_id" {
  value = aws_eks_cluster.this.vpc_config[0].cluster_security_group_id
}

output "oidc_issuer_url" {
  description = "추후 IAM 단계에서 OIDC Provider 및 IRSA 연결 시 사용"
  value       = aws_eks_cluster.this.identity[0].oidc[0].issuer
}
