# ElastiCache Redis: booking-service 좌석 선점 락 전용
# 2차는 EC2에 직접 설치한 평문 Redis였음 → 3차는 관리형 + 전송 중 TLS + AUTH 토큰 + 저장 시 KMS 암호화

resource "random_password" "redis_auth" {
  length  = 48
  special = false # AUTH 토큰은 @ " / 등 일부 문자를 허용하지 않음
}

resource "aws_elasticache_subnet_group" "this" {
  name        = "${local.name_prefix}-cache-subnet-group"
  description = "Private cache subnets (no internet route)"
  subnet_ids  = var.private_cache_subnet_ids
}

resource "aws_elasticache_replication_group" "this" {
  replication_group_id = "${local.name_prefix}-redis"
  description          = "LINKTICKET booking seat-hold lock store"

  engine               = "redis"
  engine_version       = var.redis_engine_version
  node_type            = var.redis_node_type
  parameter_group_name = var.redis_parameter_group_name
  port                 = 6379

  # 비용 제약: 단일 노드 (자동 장애 조치 없음 → 노드 장애 시 선점 락 유실, DB Unique가 최종 방어선)
  num_cache_clusters         = 1
  automatic_failover_enabled = false
  multi_az_enabled           = false

  subnet_group_name  = aws_elasticache_subnet_group.this.name
  security_group_ids = [aws_security_group.redis.id]

  transit_encryption_enabled = true
  auth_token                 = random_password.redis_auth.result
  at_rest_encryption_enabled = true
  kms_key_id                 = aws_kms_key.data.arn

  snapshot_retention_limit = 0 # 락 데이터는 휘발성이므로 백업 불필요(비용 절감)
  apply_immediately        = true

  tags = {
    Name = "${local.name_prefix}-redis"
  }
}
