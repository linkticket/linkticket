
# LinkTicket Quarantine Controller

## 1. Overview

LinkTicket Quarantine Controller monitors Kubernetes Pods
marked for quarantine by Falco Talon.

It monitors Pods in the target namespace and processes
Pods with the following label:

- Label: `security.linkticket.io/quarantine`
- Value: `true`

When a quarantined Pod is detected, the controller:

- Preserves the original `app` label in an annotation.
- Changes the Pod's `app` label to `quarantined`.
- Records the exact Pod UID using a dedicated label.
- Logs quarantine detection and processing results.

The controller does not create or modify NetworkPolicies.
Network traffic isolation is handled separately by existing
Kubernetes NetworkPolicies.

## 2. Architecture

```text
Falco
  |
  v
Falcosidekick
  |
  v
Falco Talon
  |
  v
Pod quarantine label
  |
  v
Quarantine Controller
  |
  +-- Preserve original app label
  |
  +-- Set app=quarantined
  |
  +-- Record Pod UID
  |
  v
Existing Kubernetes NetworkPolicies
  |
  v
Network traffic restriction
```

## 3. Components

- `controller.py`: Kubernetes Pod monitoring and quarantine processing
- `requirements.txt`: Runtime Python dependencies
- `requirements-dev.txt`: Development and testing dependencies
- `Dockerfile`: Container image definition
- `rbac.yaml`: ServiceAccount, Role, and RoleBinding
- `deployment.yaml`: Kubernetes Deployment definition
- `test_controller.py`: Unit tests for quarantine detection and processing

## 4. Current Scope

### Implemented

- Kubernetes In-cluster configuration
- Local kubeconfig support for development
- Namespace-scoped Pod listing
- Quarantine label detection
- Exclusion of Pods being deleted
- Original app label preservation using an annotation
- Changing `app` label to `quarantined`
- Pod UID labeling for unique identification
- Skip unnecessary patch requests when Pod metadata is already correct
- Kubernetes API error handling
- Graceful shutdown handling
- Unit tests using mocked Kubernetes API calls
- EKS Deployment

### Not implemented

- NetworkPolicy creation or modification by the controller
- Automatic restoration of original Pod labels
- S3 evidence upload
- Automated quarantine recovery workflow

## 5. Configuration

| Environment Variable | Default | Description |
|---|---|---|
| `TARGET_NAMESPACE` | `linkticket` | Namespace monitored by the controller |
| `POLL_INTERVAL_SECONDS` | `10` | Pod inspection interval |
| `LOG_LEVEL` | `INFO` | Application log level |

## 6. Local Validation

Run commands from the repository root.

### Python syntax check

```powershell
python -m py_compile platform/quarantine-controller/controller.py
```

### Install development dependencies

```powershell
python -m pip install -r platform/quarantine-controller/requirements-dev.txt
```

### Unit tests

```powershell
python -m pytest platform/quarantine-controller/test_controller.py -v
```

### Docker build

```powershell
docker build -t linkticket-quarantine-controller:0.1.8 platform/quarantine-controller
```

### Container dependency check

```powershell
docker run --rm linkticket-quarantine-controller:0.1.8 python -c "import kubernetes; print(kubernetes.__version__)"
```

## 7. Kubernetes Deployment

The controller is deployed to the EKS cluster.

- Namespace: `linkticket-security`
- Deployment: `linkticket-quarantine-controller`
- Replicas: `1`
- Container image: `linkticket-quarantine-controller:0.1.8`
- Target namespace: `linkticket`
- Polling interval: `10` seconds

The controller uses a dedicated ServiceAccount and namespace-scoped
Role/RoleBinding.

The Role grants only the following Pod permissions:

- `list`
- `patch`

## 8. Security Considerations

- Runs as a non-root user (UID 10001).
- Uses a read-only root filesystem.
- Disables privilege escalation.
- Drops all Linux capabilities.
- Uses RuntimeDefault seccomp profile.
- Uses least-privilege Kubernetes RBAC permissions.
- Restricts Kubernetes API permissions to Pod list and patch.
- Uses namespace-scoped Pod monitoring.
- Preserves original application label information.
- Does not create or modify NetworkPolicies.

## 9. Testing

Unit tests cover:

- Quarantine label detection
- Missing and false quarantine labels
- Exclusion of deleting Pods
- Original app label preservation
- Quarantine label assignment
- Pod UID assignment
- Duplicate patch prevention
- Missing Pod UID handling
- Kubernetes API error handling
- Namespace-scoped Pod inspection

Unit tests use mocked Kubernetes API calls.
They do not replace end-to-end validation in EKS.

## 10. Future Work

- Quarantine lifecycle management
- Original application label restoration
- Evidence collection and S3 integration
- Operator-approved recovery workflow
- Additional integration and regression testing
