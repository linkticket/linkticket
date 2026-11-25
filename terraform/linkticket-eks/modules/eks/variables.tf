variable "project_name" {
  type    = string
  default = "linkticket"
}

variable "env" {
  type    = string
  default = "dev"
}

variable "cluster_name" {
  type    = string
  default = "linkticket-dev-eks"
}

variable "kubernetes_version" {
  description = "EKS 표준 지원 버전 유지 (1.35 이상으로 연장 지원 요금 $0.60/h 방지)"
  type        = string
  default     = "1.35"
}

variable "vpc_id" {
  type = string
}

variable "private_eks_subnet_ids" {
  type = list(string)
}

variable "node_instance_types" {
  type    = list(string)
  default = ["t3.medium"]
}

variable "node_desired_size" {
  description = "비작업 시간 비용 절감 시 0으로 조정 가능"
  type        = number
  default     = 2
}

variable "node_min_size" {
  type    = number
  default = 0
}

variable "node_max_size" {
  type    = number
  default = 3
}
