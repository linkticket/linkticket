variable "project_name" {
  type    = string
  default = "linkticket"
}

variable "env" {
  type    = string
  default = "dev"
}

variable "cluster_name" {
  description = "EKS 클러스터명 (ALB 및 Karpenter discovery 태그에 사용)"
  type        = string
}

variable "vpc_cidr" {
  type    = string
  default = "10.0.0.0/16"
}

variable "azs" {
  type    = list(string)
  default = ["ap-northeast-2a", "ap-northeast-2c"]
}

variable "public_subnet_cidrs" {
  type    = list(string)
  default = ["10.0.1.0/24", "10.0.2.0/24"]
}

variable "private_eks_subnet_cidrs" {
  description = "EKS 워커 노드 및 파드용 (IP 고갈 방지를 위해 /22 할당)"
  type        = list(string)
  default     = ["10.0.16.0/22", "10.0.20.0/22"]
}

variable "private_db_subnet_cidrs" {
  description = "RDS 전용 서브넷 (NetworkPolicy ipBlock 타겟)"
  type        = list(string)
  default     = ["10.0.31.0/24", "10.0.32.0/24"]
}

variable "private_cache_subnet_cidrs" {
  description = "ElastiCache Redis 전용 서브넷 (NetworkPolicy ipBlock 타겟)"
  type        = list(string)
  default     = ["10.0.41.0/24", "10.0.42.0/24"]
}

variable "enable_nat" {
  description = "NAT Gateway 생성 토글 (야간 비용 절감 시 false 전환)"
  type        = bool
  default     = true
}
