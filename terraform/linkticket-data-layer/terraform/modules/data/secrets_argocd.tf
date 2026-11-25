# Argo CD 저장소 인증(SSH Deploy Key) 보관용 시크릿
#
# 이력: 2026-11-25 성민 님이 콘솔/CLI로 먼저 생성(AWS 관리형 키 aws/secretsmanager)
#       → terraform import로 데이터 계층 관리로 가져오고, 데이터 KMS 키로 전환
#
# 왜 여기에 두나
#   - EKS(dev/eks)는 매일 밤 destroy되므로 argocd 네임스페이스의 Secret도 함께 사라진다.
#     영구 계층(dev/data)의 Secrets Manager에 두고, 재구축 때 External Secrets가 다시 만들게 한다.
#   - 앱 시크릿과 같은 데이터 KMS 키로 암호화하고, 접근은 ESO IRSA 역할로만 허용한다.
#
# 값(secret_version)은 Terraform으로 만들지 않는다
#   - 개인키가 tfstate·git에 남지 않도록, 키 소유자(성민)가 자기 PC에서 put-secret-value로 직접 넣는다.
#   - ExternalSecret: gitops/argocd/repository-externalsecret.yaml (성민)

resource "aws_secretsmanager_secret" "argocd_repo" {
  name                    = "${var.secret_prefix}/argocd-repo-key"
  description             = "Argo CD repository credential (read-only SSH deploy key for linkticket/linkticket)"
  kms_key_id              = aws_kms_key.data.arn
  recovery_window_in_days = var.secret_recovery_window_days
}

output "argocd_repo_secret_arn" {
  description = "ESO IRSA 정책(secretsmanager:GetSecretValue)에 추가할 ARN (태환 님 전달)"
  value       = aws_secretsmanager_secret.argocd_repo.arn
}

output "argocd_repo_secret_name" {
  description = "ExternalSecret dataFrom.extract.key 값"
  value       = aws_secretsmanager_secret.argocd_repo.name
}
