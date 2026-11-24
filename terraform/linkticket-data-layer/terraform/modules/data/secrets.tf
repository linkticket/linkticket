# External Secrets가 읽어 갈 앱 시크릿 3종 (경로는 인터페이스 규약서와 일치시킬 것)
#   {prefix}/db-app  : 앱 파드용 최소 권한 계정 (ticket_app)
#   {prefix}/redis   : booking 전용 rediss:// 접속 URL
#   {prefix}/django  : DJANGO_SECRET_KEY
# 마이그레이션 Job과 계정 생성은 RDS가 관리하는 마스터 시크릿(output: rds_master_secret_arn)을 사용한다.
#
# 주의: random_password 값은 tfstate에 저장된다. State 버킷은 SSE·버전 관리·퍼블릭 차단이 적용되어 있으며,
#       버킷 접근 권한은 팀원 IAM으로 제한한다.

resource "random_password" "db_app" {
  length           = 32
  special          = true
  override_special = "-_=+" # URL·셸·SQL 따옴표 문제를 피하는 문자만 사용
}

resource "random_password" "django_secret_key" {
  length           = 64
  special          = true
  override_special = "!#%*-_=+"
}

resource "aws_secretsmanager_secret" "db_app" {
  name                    = "${var.secret_prefix}/db-app"
  description             = "LINKTICKET app DB account (DML only)"
  kms_key_id              = aws_kms_key.data.arn
  recovery_window_in_days = var.secret_recovery_window_days
}

resource "aws_secretsmanager_secret_version" "db_app" {
  secret_id = aws_secretsmanager_secret.db_app.id
  secret_string = jsonencode({
    DB_HOST     = aws_db_instance.this.address
    DB_PORT     = tostring(aws_db_instance.this.port)
    DB_NAME     = var.db_name
    DB_USER     = var.db_app_username
    DB_PASSWORD = random_password.db_app.result
  })
}

resource "aws_secretsmanager_secret" "redis" {
  name                    = "${var.secret_prefix}/redis"
  description             = "LINKTICKET booking Redis (TLS + AUTH)"
  kms_key_id              = aws_kms_key.data.arn
  recovery_window_in_days = var.secret_recovery_window_days
}

resource "aws_secretsmanager_secret_version" "redis" {
  secret_id = aws_secretsmanager_secret.redis.id
  secret_string = jsonencode({
    REDIS_URL = "rediss://:${random_password.redis_auth.result}@${aws_elasticache_replication_group.this.primary_endpoint_address}:6379/0"
  })
}

resource "aws_secretsmanager_secret" "django" {
  name                    = "${var.secret_prefix}/django"
  description             = "LINKTICKET Django SECRET_KEY"
  kms_key_id              = aws_kms_key.data.arn
  recovery_window_in_days = var.secret_recovery_window_days
}

resource "aws_secretsmanager_secret_version" "django" {
  secret_id = aws_secretsmanager_secret.django.id
  secret_string = jsonencode({
    DJANGO_SECRET_KEY = random_password.django_secret_key.result
  })
}
