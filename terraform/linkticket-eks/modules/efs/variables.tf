variable "project" {
  type = string
}

variable "env" {
  type = string
}

variable "vpc_id" {
  type = string
}

variable "private_eks_subnet_ids" {
  type = list(string)
}

variable "private_eks_subnet_cidrs" {
  type = list(string)
}

variable "kms_key_arn" {
  type = string
}
