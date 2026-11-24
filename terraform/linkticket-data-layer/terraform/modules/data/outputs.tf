############################################
# RDS
############################################
output "rds_identifier" {
  description = "야간 Stop/Start 스크립트 및 CloudWatch 알람 dimension"
  value       = aws_db_instance.this.identifier
}

output "rds_endpoint" {
  value = aws_db_instance.this.address
}

output "rds_port" {
  value = aws_db_instance.this.port
}

output "rds_db_name" {
  value = aws_db_instance.this.db_name
}

output "rds_master_secret_arn" {
  description = "마이그레이션 Job·계정 생성 전용 (앱 파드에 주지 않는다)"
  value       = aws_db_instance.this.master_user_secret[0].secret_arn
}

############################################
# ElastiCache
############################################
output "redis_primary_endpoint" {
  value = aws_elasticache_replication_group.this.primary_endpoint_address
}

############################################
# Secrets (External Secrets · IRSA 정책 작성용 - 태환 님 전달)
############################################
output "app_secret_arns" {
  value = {
    db_app = aws_secretsmanager_secret.db_app.arn
    redis  = aws_secretsmanager_secret.redis.arn
    django = aws_secretsmanager_secret.django.arn
  }
}

output "app_secret_names" {
  description = "ExternalSecret remoteRef.key 값"
  value = {
    db_app = aws_secretsmanager_secret.db_app.name
    redis  = aws_secretsmanager_secret.redis.name
    django = aws_secretsmanager_secret.django.name
  }
}

output "data_kms_key_arn" {
  description = "External Secrets IRSA 정책에 kms:Decrypt 대상으로 추가"
  value       = aws_kms_key.data.arn
}

############################################
# Security Groups
############################################
output "rds_security_group_id" {
  value = aws_security_group.rds.id
}

output "redis_security_group_id" {
  value = aws_security_group.redis.id
}
