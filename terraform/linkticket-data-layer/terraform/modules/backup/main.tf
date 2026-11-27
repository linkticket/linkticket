# AWS Backup: RDS(MariaDB) 일일 백업 + 복원 테스트용 권한
#
# 왜 RDS 자동 백업만으로 부족한가
#   - dev RDS는 비용 때문에 대부분 정지 상태이고, 정지 중에는 RDS 자동 백업(02:00 KST 창)이 만들어지지 않는다.
#   - AWS Backup은 백업 시각·보관 기간·복원 이력을 한곳에서 관리하고, 복원 작업(Restore Job)의 소요 시간이 기록되어
#     RTO 증적으로 쓸 수 있다.
# 한계
#   - 정지된 RDS는 AWS Backup도 백업할 수 없다 → 스케줄을 팀 작업 시간(RDS 가동 중)에 둔다.

locals {
  name_prefix = "${var.project_name}-${var.env}"
}

resource "aws_backup_vault" "this" {
  name        = "${local.name_prefix}-backup-vault"
  kms_key_arn = var.kms_key_arn
  # force_destroy 기본값(false) 유지: 복구 지점이 남아 있으면 볼트 삭제가 실패해 백업이 실수로 지워지지 않는다
}

resource "aws_backup_plan" "this" {
  name = "${local.name_prefix}-rds-daily"

  rule {
    rule_name         = "weekday-daytime"
    target_vault_name = aws_backup_vault.this.name
    schedule          = var.schedule_expression
    start_window      = var.start_window_minutes
    completion_window = var.completion_window_minutes

    lifecycle {
      delete_after = var.retention_days
    }

    recovery_point_tags = {
      Project = var.project_name
      Env     = var.env
      Backup  = "aws-backup"
    }
  }
}

# AWS Backup이 백업·복원을 수행할 때 쓰는 서비스 역할 (AWS 관리형 정책만 사용)
data "aws_iam_policy_document" "backup_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["backup.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "backup" {
  name               = "${local.name_prefix}-backup-role"
  assume_role_policy = data.aws_iam_policy_document.backup_assume.json
}

resource "aws_iam_role_policy_attachment" "backup" {
  role       = aws_iam_role.backup.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSBackupServiceRolePolicyForBackup"
}

resource "aws_iam_role_policy_attachment" "restore" {
  role       = aws_iam_role.backup.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSBackupServiceRolePolicyForRestores"
}

# 대상: ARN으로 RDS 1개만 지정 (태그 기반 선택은 다른 리소스가 섞일 수 있어 쓰지 않는다)
resource "aws_backup_selection" "rds" {
  name         = "${local.name_prefix}-rds"
  plan_id      = aws_backup_plan.this.id
  iam_role_arn = aws_iam_role.backup.arn
  resources    = [var.rds_arn]
}

# 대상: EFS 미디어 저장소 (태환님 dev/efs 계층). RDS와 같은 플랜·볼트·보관 기간을 쓴다.
# EFS는 항상 켜져 있어 RDS처럼 정지 시간대를 피할 필요는 없다.
resource "aws_backup_selection" "efs" {
  count        = var.efs_arn == "" ? 0 : 1
  name         = "${local.name_prefix}-efs"
  plan_id      = aws_backup_plan.this.id
  iam_role_arn = aws_iam_role.backup.arn
  resources    = [var.efs_arn]
}