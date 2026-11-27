# EFS 미디어 저장소 구축·연동 Runbook (AWS EFS + CSI Driver)

* 대상: `linkticket-dev-media-efs` (EKS `ReadWriteMany` 공유 미디어 스토리지)
* 담당: 태환 (EFS·IRSA·CSI Driver·StorageClass), 선웅 (앱 Helm PVC 마운트 연동)
* Terraform:
  * `terraform/linkticket-eks/environments/dev/efs` (state `dev/efs`, 독립 수명주기)
  * `terraform/linkticket-eks/environments/dev/eks` (EFS CSI Driver IRSA)
  * `terraform/linkticket-eks/environments/dev/addons` (`aws-efs-csi-driver` Helm)
* 모든 명령은 PowerShell 기준

## 0. 구성 요약

| 항목 | 값 | 이유 |
| --- | --- | --- |
| EFS 파일시스템 | `linkticket-dev-media-efs` (AES-256 암호화, General Purpose, Bursting) | 다중 파드(`main` 등) 간 미디어 파일 실시간 공유(`RWX`) |
| 수명주기 분리 | 독립 State (`dev/efs/terraform.tfstate`) | 야간 `eks`/`addons` destroy 시에도 업로드된 미디어 데이터 보존 |
| 보안 그룹 | `linkticket-dev-efs-sg` (Inbound `TCP 2049` ← `private_eks_subnet_cidrs`) | 시스템 노드 및 Karpenter Spot 노드 모두 자동 허용 |
| Mount Target | `private_eks` 서브넷별 1개 | AZ 간 트래픽 비용 절감 및 고가용성 확보 |
| CSI Driver IRSA | `linkticket-dev-efs-csi-role` (`AmazonEFSCSIDriverPolicy`) | Access Point 동적 프로비저닝 및 최소 권한 인증 |
| StorageClass | `efs-sc` (`provisioningMode: efs-ap`, `uid/gid: 1000`, `reclaimPolicy: Retain`) | 비루트(non-root) 앱 파드 쓰기 권한 보장 및 PVC 삭제 시 데이터 보호 |

> EFS 마운트는 워커 노드의 `kube-system` CSI Node DaemonSet이 호스트 레벨에서 수행하므로, `linkticket` 네임스페이스의 `default-deny-all` NetworkPolicy와 충돌하지 않는다.

## 1. 최초 적용 (의존성 순서 준수)

### 1-1. EFS 파일시스템 및 Mount Target 생성 (`dev/efs`)

~~~powershell
cd D:\linkticket\terraform\linkticket-eks\environments\dev\efs
terraform init
terraform plan -out tfplan
terraform apply tfplan
Remove-Item tfplan

$EFS_ID = terraform output -raw efs_file_system_id
Write-Host "EFS_ID: $EFS_ID"
~~~

### 1-2. EFS CSI Driver IRSA 반영 (`dev/eks`)

~~~powershell
cd D:\linkticket\terraform\linkticket-eks\environments\dev\eks
terraform plan -out tfplan       # 예상: efs_csi IAM Role + Policy Attachment 추가
terraform apply tfplan
Remove-Item tfplan
~~~

### 1-3. AWS EFS CSI Driver 배포 (`dev/addons`)

~~~powershell
cd D:\linkticket\terraform\linkticket-eks\environments\dev\addons
terraform plan -out tfplan       # 예상: helm_release.aws_efs_csi_driver 추가
terraform apply tfplan
Remove-Item tfplan

kubectl get pods -n kube-system -l app.kubernetes.io/name=aws-efs-csi-driver
~~~

`efs-csi-controller`와 노드별 `efs-csi-node` 파드가 모두 `Running`인지 확인한다.

### 1-4. StorageClass 적용 (`efs-sc`)

`platform/efs-storageclass.yaml`의 `<REPLACE_WITH_EFS_FILE_SYSTEM_ID>`를 1-1에서 확인한 `$EFS_ID`로 치환한 뒤 적용한다.

~~~powershell
cd D:\linkticket
(Get-Content platform\efs-storageclass.yaml -Raw) -replace '<REPLACE_WITH_EFS_FILE_SYSTEM_ID>', $EFS_ID | Set-Content -NoNewline -Encoding utf8 platform\efs-storageclass.yaml
kubectl apply -f platform\efs-storageclass.yaml
kubectl get storageclass efs-sc
~~~

## 2. 다중 파드 공유(RWX) 검증

Kyverno 보안 정책(`runAsNonRoot`, 리소스 requests/limits 필수)을 준수하는 테스트 파드 2개로 동시 읽기·쓰기를 검증한다.

~~~powershell
@"
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: efs-rwx-test-pvc
  namespace: linkticket
spec:
  accessModes:
    - ReadWriteMany
  storageClassName: efs-sc
  resources:
    requests:
      storage: 1Gi
---
apiVersion: v1
kind: Pod
metadata:
  name: efs-test-writer
  namespace: linkticket
spec:
  securityContext:
    runAsNonRoot: true
    runAsUser: 1000
    fsGroup: 1000
  containers:
  - name: app
    image: busybox:1.36
    command: ["sh", "-c", "echo 'efs-ok' > /data/test.txt && sleep 300"]
    resources:
      requests: { cpu: "50m", memory: "64Mi" }
      limits: { cpu: "100m", memory: "128Mi" }
    volumeMounts:
    - name: media
      mountPath: /data
  volumes:
  - name: media
    persistentVolumeClaim:
      claimName: efs-rwx-test-pvc
---
apiVersion: v1
kind: Pod
metadata:
  name: efs-test-reader
  namespace: linkticket
spec:
  securityContext:
    runAsNonRoot: true
    runAsUser: 1000
    fsGroup: 1000
  containers:
  - name: app
    image: busybox:1.36
    command: ["sleep", "300"]
    resources:
      requests: { cpu: "50m", memory: "64Mi" }
      limits: { cpu: "100m", memory: "128Mi" }
    volumeMounts:
    - name: media
      mountPath: /data
  volumes:
  - name: media
    persistentVolumeClaim:
      claimName: efs-rwx-test-pvc
"@ | kubectl apply -f -

kubectl wait --for=condition=Ready pod/efs-test-writer pod/efs-test-reader -n linkticket --timeout=90s
kubectl exec -n linkticket efs-test-reader -- cat /data/test.txt
~~~

정상: `efs-test-reader`에서 `efs-ok`가 출력되고, `kubectl get pvc -n linkticket efs-rwx-test-pvc` 상태가 `Bound`여야 한다.

## 3. 테스트 리소스 정리

검증 완료 후 임시 파드와 PVC만 삭제한다 (`reclaimPolicy: Retain`이므로 EFS 파일시스템 자체는 유지됨).

~~~powershell
kubectl delete pod efs-test-writer efs-test-reader -n linkticket --ignore-not-found
kubectl delete pvc efs-rwx-test-pvc -n linkticket --ignore-not-found
~~~

## 4. 결과 기록 (증적)

| 항목 | 측정값 / 상태 | 비고 |
| --- | --- | --- |
| EFS FileSystem ID | `fs-________` | 1-1 `terraform output` |
| CSI Driver 파드 상태 | Controller __ / Node __ Running | 1-3 `kube-system` |
| PVC 바인딩 상태 | `Bound` (AccessMode `RWX`) | 2절 `efs-rwx-test-pvc` |
| 다중 파드 공유 확인 | `efs-ok` 읽기 성공 / 실패 | 2절 writer → reader |

## 5. 장애 대응 메모

| 증상 | 원인 | 조치 |
| --- | --- | --- |
| PVC `Pending` 지속 | CSI Controller IRSA 권한 오류 또는 `fileSystemId` 오타 | `kubectl logs -n kube-system -l app=efs-csi-controller`에서 `AccessDenied` / `FileSystemNotFound` 확인 |
| 파드 `ContainerCreating` (Mount timeout) | EFS 보안그룹 `TCP 2049` 누락 또는 노드가 속한 AZ에 Mount Target 없음 | `linkticket-dev-efs-sg` 인바운드 CIDR 및 `private_eks` 서브넷별 Mount Target 상태 확인 |
| 컨테이너 내 파일 쓰기 `Permission denied` | 앱 컨테이너 UID와 `StorageClass`의 `uid`/`gid` 불일치 | 앱 컨테이너 실행 UID 확인 후 `efs-storageclass.yaml`의 `uid`/`gid`·`directoryPerms` 조정 |
| 파드 배포 차단 (Kyverno) | `runAsNonRoot` 또는 `resources` 누락 | 파드 스펙에 `securityContext` 및 `requests`/`limits` 명시 |
