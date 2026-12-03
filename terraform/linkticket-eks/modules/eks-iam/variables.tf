variable "project" {
  type = string
}

variable "env" {
  type = string
}

variable "cluster_name" {
  type = string
}

variable "oidc_issuer_url" {
  type = string
}

variable "team_admin_arns" {
  description = "kubectl 클러스터 관리자 권한을 부여할 팀원 IAM User/Role ARN 맵"
  type        = map(string)
  default     = {}
}

variable "loki_s3_bucket_arn" {
  description = "Loki 로그 저장용 S3 버킷 ARN"
  type        = string
  default     = "arn:aws:s3:::linkticket-dev-loki-logs"
}

variable "soar_lambda_arn" {
  description = "SOAR 자동 대응 Lambda 함수 ARN"
  type        = string
  default     = "arn:aws:lambda:ap-northeast-2:797260139437:function:linkticket-dev-soar-*"
}

variable "soar_waf_ip_set_arn" {
  description = "SOAR 차단용 WAF IP Set ARN"
  type        = string
  default     = "arn:aws:wafv2:ap-northeast-2:797260139437:regional/ipset/linkticket-dev-*"
}

variable "evidence_s3_bucket_arn" {
  description = "SOAR 포렌식 증거 저장용 S3 버킷 ARN"
  type        = string
  default     = "arn:aws:s3:::linkticket-security-evidence-797260139437"
}