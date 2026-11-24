# LINKTICKET Helm Chart (담당: 선웅)

같은 이미지를 `LINKTICKET_ROLE`로 **main / booking** 두 Deployment로 배포한다.
Argo CD 기준으로 설계했다(sync wave·훅). 네임스페이스는 `linkticket`.

## 배포 순서 (Argo CD sync wave)
| wave | 리소스 | 비고 |
|---|---|---|
| -2 | ConfigMap, ServiceAccount, ExternalSecret 4종 | Secrets Manager → Secret 생성 |
| -1 | **Job `linkticket-db-bootstrap`** (Sync 훅) | 마스터 계정으로 `ticket_app` 생성/갱신 → `migrate`. **성공해야 다음 단계 진행** |
| 0 | Deployment·Service·HPA·PDB (main, booking) | Probe: startup·liveness `/health`, readiness `/ready` |
| 1 | Ingress(ALB), ServiceMonitor | ServiceMonitor는 `monitoring` 네임스페이스 |

Terraform 첫 apply로 Argo CD와 Application까지 만들면, **apply 한 번 → DB 초기화 → 앱 기동**이 사람 손 없이 이어진다.

## 생성 리소스
| 종류 | 이름 | 내용 |
|---|---|---|
| Deployment | `linkticket-main`, `linkticket-booking` | 라벨 `app=main|booking`, Non-root·읽기 전용 루트FS·capabilities drop, AZ/노드 분산, preStop 10초 |
| Service | 같은 이름 | `http` 8000, `metrics` 9102 / 라벨 `linkticket.io/metrics=enabled` |
| HPA | 같은 이름 | main 2~5 (CPU 70%), booking 3~50 (CPU 60%, 15초마다 최대 2배 또는 +10파드) |
| PDB | 같은 이름 | main minAvailable 1, booking 2 |
| ExternalSecret | `linkticket-django`, `-db-app`, `-redis`, `-db-master` | `-db-master`는 Job 전용 |
| Job | `linkticket-db-bootstrap` | 라벨 `app=db-bootstrap` |
| ServiceMonitor | `monitoring/linkticket-app` | `release: kube-prometheus-stack`, port `metrics`, `/metrics`, 15초, `targetLabels: [app]` |
| Ingress | `linkticket` | booking 경로 4개 → booking, 나머지 → main, 헬스체크 `/ready` (경로 기준표: `config/url_split.py`) |
| NetworkPolicy | `linkticket-allow-metrics` | 기본 off. monitoring → 9102 허용만 |

## 확인 명령
```bash
helm lint helm/linkticket -f helm/linkticket/values-dev.yaml
helm template linkticket helm/linkticket -n linkticket -f helm/linkticket/values-dev.yaml > /tmp/rendered.yaml
```
기본 `values.yaml`만으로는 렌더링이 실패한다(`dbMaster` ARN 필수). 반드시 `values-dev.yaml`을 함께 준다.

## Argo CD Application 예시 (태환·성민 님 Terraform/GitOps에 반영)
```yaml
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata: {name: linkticket, namespace: argocd}
spec:
  project: default            # AppProject를 쓰면 monitoring 네임스페이스(ServiceMonitor) 허용 필요
  source:
    repoURL: <GitOps 저장소>
    path: helm/linkticket
    helm: {valueFiles: [values-dev.yaml]}
  destination: {server: https://kubernetes.default.svc, namespace: linkticket}
  syncPolicy:
    automated: {prune: true, selfHeal: true}
    syncOptions: [CreateNamespace=true]
```

## 다른 팀원 작업에 필요한 전제
| 담당 | 필요 사항 |
|---|---|
| 태환 | External Secrets Operator + `ClusterSecretStore`(이름 `aws-secrets-manager` 가정), IRSA 정책: 시크릿 4개 `GetSecretValue` + 데이터 KMS 키 `kms:Decrypt`. **metrics-server**(HPA). AWS Load Balancer Controller |
| 태환·수빈 | NetworkPolicy: `app=db-bootstrap` 파드의 RDS(3306) egress 허용, monitoring → `app in (main,booking)` 9102 허용 |
| 성민 | ECR 저장소 이름, CI가 `values-dev.yaml`의 `image.tag` 갱신, Ingress annotation(인증서·WAF·listen-ports) |
| 수빈 | ServiceMonitor 값 반영 완료(namespace monitoring, release=kube-prometheus-stack, port metrics, /metrics, 9102) |

## 주요 메트릭
| 메트릭 | 의미 |
|---|---|
| `linkticket_seat_hold_total{result, app}` | 좌석 선점 결과 (success / conflict / already_reserved / rate_limited / error) |
| `linkticket_reservation_create_total{result}` | 예매 생성 (created / idempotent_replay / hold_missing / error) |
| `linkticket_payment_confirm_total{result}` | 결제 확정 (paid / idempotent_replay / seat_conflict / not_payable / failed / error) |
| `django_http_requests_latency_seconds_by_view_method_bucket` | 뷰별 지연 시간(p95 계산) |
| `django_http_responses_total_by_status_total` | 상태 코드별 응답 수(5xx 비율) |
| `django_db_execute_total`, `django_db_errors_total` | DB 쿼리 수·오류 |
