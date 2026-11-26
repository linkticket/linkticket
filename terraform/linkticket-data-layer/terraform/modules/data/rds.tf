# 2차 terraform/database/rds.tf 이식본
# 변경점: Single-AZ, db.t3.medium, 백업 7일, KMS 1개 통합, SG를 이 모듈에서 생성, PI 토글
locals {
  db_major_version = join(".", slice(split(".", var.db_engine_version), 0, 2))
  db_family        = "mariadb${local.db_major_version}"
  db_identifier    = "${local.name_prefix}-mariadb"
}

resource "aws_db_subnet_group" "this" {
  name        = "${local.name_prefix}-db-subnet-group"
  description = "Private DB subnets (no internet route)"
  subnet_ids  = var.private_db_subnet_ids

  tags = {
    Name = "${local.name_prefix}-db-subnet-group"
  }
}

resource "aws_db_parameter_group" "this" {
  name_prefix = "${local.name_prefix}-mariadb-"
  family      = local.db_family
  description = "LINKTICKET MariaDB parameters"

  parameter {
    name  = "character_set_server"
    value = "utf8mb4"
  }

  parameter {
    name  = "collation_server"
    value = "utf8mb4_unicode_ci"
  }

  parameter {
    name  = "time_zone"
    value = var.db_time_zone
  }

  # LOAD DATA LOCAL 차단 (CIS DB-RDS-14)
  parameter {
    name  = "local_infile"
    value = "0"
  }

  # 평문 접속 거부 → 앱은 RDS CA 번들로 TLS 접속해야 함 (DATABASES OPTIONS ssl)
  parameter {
    name  = "require_secure_transport"
    value = "1"
  }

  parameter {
    name  = "log_output"
    value = "FILE"
  }

  # 6.2절 Connection 산정: 앱 최대 165(booking 50×3 + main 5×3), 앱 계정 상한 200
  # MariaDB 기본값(메모리/24MB → t3.medium 약 152)으로는 HPA 최대치에서 거부 → 300, 앱 계정은 200으로 묶음
  # 동적 파라미터라 재부팅 없이 즉시 적용
  parameter {
    name         = "max_connections"
    value        = tostring(var.db_max_connections)
    apply_method = "immediate"
  }
  
  # 슬로우 쿼리 로그 (부하 테스트 중 병목 쿼리 확인용)
  # parameter {
  #   name  = "slow_query_log"
  #   value = "1"
  # }

  # parameter {
  #   name  = "long_query_time"
  #   value = "1"
  # }

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_db_instance" "this" {
  identifier = local.db_identifier

  engine         = "mariadb"
  engine_version = var.db_engine_version
  instance_class = var.db_instance_class
  port           = 3306

  db_name  = var.db_name
  username = var.db_master_username

  # 마스터 비밀번호는 코드·state에 두지 않고 RDS가 Secrets Manager에서 관리(자동 교체됨)
  # → 앱 파드는 마스터 계정이 아닌 ticket_app 계정을 사용한다
  manage_master_user_password   = true
  master_user_secret_kms_key_id = aws_kms_key.data.arn

  allocated_storage     = var.db_allocated_storage
  max_allocated_storage = var.db_max_allocated_storage
  storage_type          = "gp3"
  storage_encrypted     = true
  kms_key_id            = aws_kms_key.data.arn

  multi_az               = var.db_multi_az
  availability_zone      = var.db_multi_az ? null : var.db_availability_zone
  db_subnet_group_name   = aws_db_subnet_group.this.name
  vpc_security_group_ids = [aws_security_group.rds.id]
  publicly_accessible    = false

  parameter_group_name = aws_db_parameter_group.this.name

  # 백업 02:00~02:30 KST, 점검 일요일 03:00~04:00 KST
  backup_retention_period = var.db_backup_retention_days
  backup_window           = "17:00-17:30"
  maintenance_window      = "sat:18:00-sat:19:00"
  copy_tags_to_snapshot   = true

  auto_minor_version_upgrade = true
  apply_immediately          = true # dev: 파라미터 변경을 바로 반영

  performance_insights_enabled = var.db_performance_insights

  deletion_protection       = var.db_deletion_protection
  skip_final_snapshot       = false
  final_snapshot_identifier = "${local.db_identifier}-final"

  enabled_cloudwatch_logs_exports = ["error", "slowquery"]

  tags = {
    Name = local.db_identifier
  }

  lifecycle {
    # 데이터 계층은 야간에도 destroy하지 않는다 (Stop/Start는 scripts/rds-power.sh로 Terraform 밖에서 수행)
    prevent_destroy = true
  }
}
