output "security_namespace" {
  description = "Namespace created for the Quarantine Controller."
  value       = kubernetes_namespace_v1.security.metadata[0].name
}

output "argocd_project" {
  description = "Dedicated ArgoCD AppProject name."
  value       = var.argocd_project_name
}

output "argocd_application" {
  description = "Dedicated ArgoCD Application name. Manual sync is required."
  value       = var.argocd_application_name
}
