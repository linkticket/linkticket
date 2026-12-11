# Quarantine Controller GitOps bootstrap (Terraform)

This Terraform root module creates only:

1. Kubernetes namespace `linkticket-security`.
2. ArgoCD AppProject `linkticket-security`.
3. ArgoCD Application `linkticket-security` with manual sync only.

It does not modify the existing `linkticket-dev` Application or `linkticket` AppProject, and it does not deploy the Controller until the new ArgoCD Application is manually synced.

## Prerequisites

- Terraform >= 1.5 and AWS CLI installed.
- AWS profile `linkticket-d` can describe `linkticket-dev-eks` and authenticate to its Kubernetes API.
- ArgoCD is installed in namespace `argocd`.
- The Git repository `git@github.com:linkticket/linkticket.git` is already registered in ArgoCD.
- Branch `feature/subin-platform-sync` is pushed to the remote repository.
- `platform/quarantine-controller/deployment.yaml` and `rbac.yaml` are committed on that branch.

## Usage (PowerShell)

```powershell
Copy-Item .\terraform.tfvars.example .\terraform.tfvars
terraform init
terraform fmt
terraform validate
terraform plan -out quarantine-gitops.tfplan
```

Review the plan. It should create one namespace and two ArgoCD custom resources. It must not change the existing application or project.

Only after explicit review and approval:

```powershell
terraform apply quarantine-gitops.tfplan
```

Then verify:

```powershell
kubectl get namespace linkticket-security
kubectl get appproject linkticket-security -n argocd
kubectl get application linkticket-security -n argocd
```

The ArgoCD Application has no automated sync policy. Review its manifests and sync it manually only after confirming the remote branch and files.


## RBAC scope

The Controller `rbac.yaml` includes:

- A ServiceAccount in `linkticket-security`, annotated with the IRSA role.
- A namespaced Role and RoleBinding in `linkticket`.
- Pod permissions for evidence collection, evidence annotation, and UID-preconditioned deletion.
- Read-only permissions for events, services, and network policies.

No ClusterRole or ClusterRoleBinding is required. The AppProject allows the Controller Application to deploy namespaced resources into `linkticket-security` and `linkticket`.

The Controller Deployment is configured with `replicas: 0` and must remain inactive until the deployment and safety checks are explicitly approved.

## Not included

This module does not configure AWS IAM, IRSA, EKS Pod Identity, S3 bucket policy, S3 Object Lock, or evidence retention. Those must be reviewed separately before enabling evidence upload in the Controller.
