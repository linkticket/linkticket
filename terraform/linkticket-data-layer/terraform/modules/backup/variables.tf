variable "project_name" {
  type = string
}

variable "env" {
  type = string
}

variable "rds_arn" {
  description = "백업 대상 RDS 인스턴스 ARN"
  type        = string
}

variable "kms_key_arn" {
  description = "백업 볼트 암호화 키 (데이터 계층 KMS 키 재사용). RDS 스냅샷은 원본 DB의 키로 암호화된 상태를 유지한다"
  type        = string
}

variable "schedule_expression" {
  description = <<-EOT
    백업 시각 (UTC cron). 정지된 RDS는 백업할 수 없으므로 팀 작업 시간(RDS 가동 중)에 둔다.
    RDS 자동 백업 창(17:00-17:30 UTC)과 1시간 이상 떨어져야 충돌하지 않는다.
    기본값: 평일 14:00 KST = 05:00 UTC
  EOT
  type        = string
  default     = "cron(0 5 ? * MON-FRI *)"
}

variable "start_window_minutes" {
  type    = number
  default = 60
}

variable "completion_window_minutes" {
  type    = number
  default = 180
}

variable "retention_days" {
  description = "복구 지점 보관 일수 (dev 비용 기준 7일)"
  type        = number
  default     = 7
}

variable "efs_arn" {
  description = "백업 대상 EFS 파일시스템 ARN (미디어). 빈 값이면 EFS 백업 선택을 만들지 않는다"
  type        = string
  default     = ""
}