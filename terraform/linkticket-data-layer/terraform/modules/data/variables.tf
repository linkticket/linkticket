############################################
# 공통
############################################
variable "project_name" {
  type    = string
  default = "linkticket"
}

variable "env" {
  type    = string
  default = "dev"
}

############################################
# network 계층(dev/network)에서 받아 오는 값
############################################
variable "vpc_id" {
  type = string
}

variable "private_db_subnet_ids" {
  description = "RDS 서브넷 그룹용 Private DB 서브넷 ID (2개 AZ)"
  type        = list(string)
}

variable "private_cache_subnet_ids" {
  description = "ElastiCache 서브넷 그룹용 Private Cache 서브넷 ID (2개 AZ)"
  type        = list(string)
}

variable "app_ingress_cidrs" {
  description = "3306/6379 접근을 허용할 CIDR = Private EKS 서브넷(노드·파드). 클러스터 SG를 참조하지 않는 이유: 야간 EKS destroy 시 SG가 사라지고 Karpenter 노드는 다른 SG를 쓸 수 있음"
  type        = list(string)
}

############################################
# RDS (MariaDB - 2차 앱 마이그레이션과 호환)
############################################
variable "db_engine_version" {
  description = "MariaDB 버전 (2차와 동일 10.11 LTS)"
  type        = string
  default     = "10.11"
}

variable "db_instance_class" {
  description = "6.2절 Connection 산정. MariaDB 기본 max_connections = 메모리/24MB → t3.medium 약 152라서 db_max_connections로 별도 지정"
  type        = string
  default     = "db.t3.medium"
}

variable "db_max_connections" {
  description = "앱 최대 연결(165) + 앱 계정 상한(200) + 관리·모니터링 여유. 메모리 대비 과하면 FreeableMemory 확인"
  type        = number
  default     = 300
}

variable "db_allocated_storage" {
  type    = number
  default = 20
}

variable "db_max_allocated_storage" {
  type    = number
  default = 50
}

variable "db_name" {
  description = "2차와 동일한 DB 이름"
  type        = string
  default     = "ticketing_db"
}

variable "db_master_username" {
  description = "마스터 계정(마이그레이션 Job·계정 생성 전용). 비밀번호는 RDS가 Secrets Manager에서 관리"
  type        = string
  default     = "linkticket_admin"
}

variable "db_app_username" {
  description = "앱 파드 전용 최소 권한 계정 (DML만 허용, sql/create_app_user.sql로 생성)"
  type        = string
  default     = "ticket_app"
}

variable "db_multi_az" {
  description = "비용 제약으로 Single-AZ (계획서 6.4절)"
  type        = bool
  default     = false
}

variable "db_availability_zone" {
  description = "Single-AZ 배치 AZ (null이면 AWS가 선택)"
  type        = string
  default     = "ap-northeast-2a"
}

variable "db_backup_retention_days" {
  description = "PITR 보존 기간 (RPO ≤ 5분 실증용)"
  type        = number
  default     = 7
}

variable "db_deletion_protection" {
  type    = bool
  default = true
}

variable "db_time_zone" {
  type    = string
  default = "Asia/Seoul"
}

variable "db_performance_insights" {
  description = "인스턴스 클래스·엔진 버전별 지원 여부를 확인한 뒤 켤 것. 연결 수는 CloudWatch DatabaseConnections 지표로도 측정 가능"
  type        = bool
  default     = false
}

############################################
# ElastiCache (booking 좌석 선점 락 전용)
############################################
variable "redis_engine_version" {
  type    = string
  default = "7.1"
}

variable "redis_node_type" {
  type    = string
  default = "cache.t3.micro"
}

variable "redis_parameter_group_name" {
  type    = string
  default = "default.redis7"
}

############################################
# Secrets Manager
############################################
variable "secret_prefix" {
  description = "External Secrets가 참조할 경로 접두어 (인터페이스 규약서와 일치시킬 것)"
  type        = string
  default     = "linkticket/dev"
}

variable "secret_recovery_window_days" {
  description = "dev 재생성 시 이름 충돌을 피하려고 0(즉시 삭제). 운영이면 7 이상"
  type        = number
  default     = 0
}
