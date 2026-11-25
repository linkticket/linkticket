# 로컬 HPA 실험 (Docker Desktop Kubernetes)

docker compose에는 HPA가 없다. Docker Desktop에 내장된 Kubernetes(단일 노드)에 **EKS와 같은 Helm 차트**를 올려 booking만 HPA로 확장한다.
DB·Redis는 이미 떠 있는 compose의 mariadb·redis를 그대로 쓴다(`host.docker.internal`).

```
k6 ──► localhost:8090 (LoadBalancer) ──► booking 파드 1~N개 (HPA)
                                            │
                     host.docker.internal ──┴──► compose mariadb:3306 / redis:6379
```

모든 명령은 PowerShell, `linkticket-app-eks` 폴더 기준.

## 0. 준비 확인

```powershell
docker compose -f docker-compose.local.yml ps          # mariadb·redis Up, migrate Exited(0)
docker images linkticket-app                            # TAG local 존재
docker info --format "{{.NCPU}}"                        # PC에 할당된 CPU 수 → 2-④ maxReplicas 결정
```

compose의 main·booking은 실험 중 CPU를 나눠 쓰지 않도록 멈춘다(DB·Redis는 유지).

```powershell
docker compose -f docker-compose.local.yml stop main booking router
```

## 1. Kubernetes 켜기 (최초 1회, 3~5분)

Docker Desktop → Settings(톱니) → **Kubernetes** → `Enable Kubernetes` 체크
→ 프로비저닝 방식이 보이면 **kubeadm** 선택 (kind는 로컬 이미지를 따로 넣어야 함) → `Apply & restart`

```powershell
kubectl config use-context docker-desktop
kubectl get nodes                                       # docker-desktop  Ready
```

## 2. 설치

① metrics-server (HPA가 CPU 사용률을 읽는 데 필요. 로컬 kubelet 인증서 때문에 `--kubelet-insecure-tls` 추가)

```powershell
kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml
kubectl -n kube-system patch deployment metrics-server --type=json -p '[{\"op\":\"add\",\"path\":\"/spec/template/spec/containers/0/args/-\",\"value\":\"--kubelet-insecure-tls\"}]'
kubectl -n kube-system rollout status deployment metrics-server
kubectl top nodes                                       # 1분쯤 뒤 CPU 값이 나오면 정상
```

② 네임스페이스와 Secret (EKS에서는 External Secrets가 만드는 것과 이름·키가 같다)
`DJANGO_SECRET_KEY`는 **compose와 같은 값**이어야 한다. seed로 만든 로그인 세션이 이 키로 검증되기 때문.

```powershell
kubectl create namespace linkticket
$KEY = (Select-String -Path deploy\local\app.env -Pattern '^DJANGO_SECRET_KEY=').Line.Split('=',2)[1]
kubectl -n linkticket create secret generic linkticket-django --from-literal=DJANGO_SECRET_KEY=$KEY
kubectl -n linkticket create secret generic linkticket-db-app --from-literal=DB_HOST=host.docker.internal --from-literal=DB_PORT=3306 --from-literal=DB_NAME=ticketing_db --from-literal=DB_USER=ticket_app --from-literal=DB_PASSWORD=local-app-password
kubectl -n linkticket create secret generic linkticket-redis --from-literal=REDIS_URL=redis://host.docker.internal:6379/0
```

③ Helm 차트 (EKS와 같은 차트, 값만 `values-local.yaml`)

```powershell
helm upgrade --install linkticket helm/linkticket -n linkticket -f helm/linkticket/values-local.yaml
kubectl apply -f deploy/local/k8s/booking-lb.yaml
```

④ maxReplicas는 PC 코어 수에 맞춘다: `(NCPU - 2) ÷ 2` (booking 파드 1개 = 워커 2개 ≈ 코어 2개, 2코어는 k6·DB 몫)
예) NCPU 8 → 3, NCPU 12 → 5

```powershell
helm upgrade linkticket helm/linkticket -n linkticket -f helm/linkticket/values-local.yaml --set components.booking.autoscaling.maxReplicas=3
```

## 3. 동작 확인

```powershell
kubectl -n linkticket get pods,svc,hpa
curl.exe -s -w " %{http_code}`n" http://localhost:8090/ready
```

정상: main 1개·booking 1개 `Running 1/1`, `/ready` → `{"role": "booking", "checks": {"db": "ok", "redis": "ok"}} 200`, HPA TARGETS가 `cpu: 2%/60%`처럼 숫자(1분 이내).

## 4. 실험: 같은 부하를 HPA 끔 / 켬으로 비교

좌석 초기화(실험마다):

```powershell
docker compose -f docker-compose.local.yml run --rm main python manage.py seed_loadtest --members 2000 --seats 500 --reset-seats --output loadtest/out/sessions.json
```

관찰용 창 2개를 따로 띄워 둔다.

```powershell
kubectl -n linkticket get hpa linkticket-booking -w      # 창 1: 목표/현재 복제본 변화
kubectl -n linkticket get pods -l app=booking -w         # 창 2: 파드 생성 시각
```

**A. HPA 끔 (booking 1개 고정) — 기준값**

```powershell
kubectl -n linkticket delete hpa linkticket-booking
kubectl -n linkticket scale deploy linkticket-booking --replicas=1
cd loadtest\k6
k6 run -e BASE_URL=http://localhost:8090 -e SESSIONS=../out/sessions.json -e PEAK_RPS=300 booking_sustained.js
```

**B. HPA 켬 (1 → maxReplicas)**

```powershell
cd ..\..
helm upgrade linkticket helm/linkticket -n linkticket -f helm/linkticket/values-local.yaml --set components.booking.autoscaling.maxReplicas=3
# 좌석 초기화(위 seed) 후
cd loadtest\k6
k6 run -e BASE_URL=http://localhost:8090 -e SESSIONS=../out/sessions.json -e PEAK_RPS=300 booking_sustained.js
```

비교할 것

| 지표 | 어디서 | 기대 |
|---|---|---|
| 선점·조회 p95 | k6 결과 | A는 기준 초과, B는 파드 증가 후 회복 |
| 복제본 1 → N 걸린 시간 | 창 1·2 | 부하 상승 후 1분 안팎 |
| 파드별 CPU | `kubectl top pods -n linkticket` | 각 파드가 부하를 나눠 받음 |
| 성공 수 ≤ 좌석 수 | k6 `hold_success` | 파드가 늘어도 초과 판매 0 |

> 한계: 모든 것이 PC 한 대 안에서 돈다. 파드를 늘려도 PC 코어가 다 차면 더 빨라지지 않는다.
> 이 실험은 "HPA가 반응해 파드가 늘고 부하가 나뉜다"를 보는 것이고, 절대 처리량은 EKS에서 잰다.

## 5. 정리

```powershell
helm uninstall linkticket -n linkticket
kubectl delete namespace linkticket
docker compose -f docker-compose.local.yml start main booking router   # compose 환경 복귀
```

Kubernetes를 계속 켜 두면 메모리를 쓰므로, 실험이 끝나면 Settings → Kubernetes에서 꺼도 된다.
