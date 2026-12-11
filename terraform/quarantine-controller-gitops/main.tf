terraform {
  required_version = ">= 1.5.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
    kubernetes = {
      source  = "hashicorp/kubernetes"
      version = "~> 2.35"
    }
  }
}

provider "aws" {
  region  = var.aws_region
  profile = var.aws_profile
}

data "aws_eks_cluster" "target" {
  name = var.cluster_name
}

data "aws_eks_cluster_auth" "target" {
  name = var.cluster_name
}

provider "kubernetes" {
  host                   = data.aws_eks_cluster.target.endpoint
  cluster_ca_certificate = base64decode(data.aws_eks_cluster.target.certificate_authority[0].data)
  token                  = data.aws_eks_cluster_auth.target.token
}

resource "kubernetes_namespace_v1" "security" {
  metadata {
    name = var.security_namespace
    labels = {
      "app.kubernetes.io/managed-by" = "terraform"
      "app.kubernetes.io/part-of"    = "linkticket-security"
    }
  }
}

resource "kubernetes_manifest" "security_appproject" {
  manifest = {
    apiVersion = "argoproj.io/v1alpha1"
    kind       = "AppProject"
    metadata = {
      name      = var.argocd_project_name
      namespace = var.argocd_namespace
    }
    spec = {
      description = "LINKTICKET Security Platform GitOps project"
      sourceRepos = [var.repository_url]
      destinations = [
        {
          namespace = var.security_namespace
          server    = "https://kubernetes.default.svc"
        },
        {
          # Controller RBAC creates a Role and RoleBinding in the app namespace.
          namespace = var.application_namespace
          server    = "https://kubernetes.default.svc"
        }
      ]
    }
  }
}

resource "kubernetes_manifest" "security_application" {
  manifest = {
    apiVersion = "argoproj.io/v1alpha1"
    kind       = "Application"
    metadata = {
      name      = var.argocd_application_name
      namespace = var.argocd_namespace
    }
    spec = {
      project = var.argocd_project_name
      source = {
        repoURL        = var.repository_url
        targetRevision = var.target_revision
        path           = var.manifest_path
        directory = {
          recurse = false
          include = "*.yaml"
          exclude = "linkticket-servicemonitor.yaml"
        }
      }
      destination = {
        server    = "https://kubernetes.default.svc"
        namespace = var.security_namespace
      }
      # Manual sync only. No automated sync policy is configured.
    }
  }

  depends_on = [
    kubernetes_namespace_v1.security,
    kubernetes_manifest.security_appproject
  ]
}
