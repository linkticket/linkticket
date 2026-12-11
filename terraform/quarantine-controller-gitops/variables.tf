variable "aws_region" {
  description = "AWS region containing the EKS cluster."
  type        = string
  default     = "ap-northeast-2"
}

variable "aws_profile" {
  description = "AWS CLI profile used by Terraform."
  type        = string
  default     = "linkticket-d"
}

variable "cluster_name" {
  description = "Target EKS cluster name."
  type        = string
  default     = "linkticket-dev-eks"
}

variable "argocd_namespace" {
  description = "Namespace where ArgoCD is installed."
  type        = string
  default     = "argocd"
}

variable "security_namespace" {
  description = "Namespace for the Quarantine Controller and its ServiceAccount."
  type        = string
  default     = "linkticket-security"
}

variable "application_namespace" {
  description = "Existing application namespace where the controller Role and RoleBinding are created."
  type        = string
  default     = "linkticket"
}

variable "argocd_project_name" {
  description = "Dedicated ArgoCD AppProject name."
  type        = string
  default     = "linkticket-security"
}

variable "argocd_application_name" {
  description = "Dedicated ArgoCD Application name."
  type        = string
  default     = "linkticket-security"
}

variable "repository_url" {
  description = "Git URL registered in ArgoCD; matches the existing Application."
  type        = string
  default     = "git@github.com:linkticket/linkticket.git"
}

variable "target_revision" {
  description = "Remote Git branch containing the Controller manifests. Push this branch before syncing the ArgoCD Application."
  type        = string
  default     = "feature/subin-platform-sync"
}

variable "manifest_path" {
  description = "Repository-relative directory containing deployment.yaml and rbac.yaml."
  type        = string
  default     = "platform/quarantine-controller"
}
