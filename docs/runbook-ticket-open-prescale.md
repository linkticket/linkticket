# 런북: 티켓 오픈 사전 확장 (booking)

- 담당: 선웅 (플랫폼 패키징) / 노드 용량: 태환님 (Karpenter)
- 근거: 11/27 순간 폭주 테스트 (`docs/evidence/2026-11-27_eks/24~26`)

## 0. 왜 필요한가

| 조건 (2000명이 10초 안에 몰림, 좌석 500석) | booking 파드 | 선점 p95 | 선점 p99 | 에러 |
| --- | --- | --- | --- | --- |
| 반응형 HPA만 | 3 → (반응 전에 스파이크 종료) | 11.3초 | 11.9초 | 0.01% |
| **오픈 전 사전 확장** | **10 (미리)** | **301ms** | **507ms** | **0%** |

- HPA는 CPU 지표 수집(15초) + 판단 + 파드 기동(+ 노드가 없으면 Karpenter 1~2분)이 걸린다. 10초짜리 스파이크에는 반응하기 전에 끝난다.
- 두 경우 모두 main p95는 기준 범위(22~30ms)를 유지했다 → 사전 확장은 booking만 하면 된다.

## 1. 언제, 얼마나

| 항목 | 값 | 근거 |
| --- | --- | --- |
| 시작 | 오픈 **15분 전** | Spot 노드 기동 1~2분 + 파드 Ready + 여유. 오픈 직전에 문제가 생기면 대응할 시간 |
| minReplicas | 예상 동시 접속 2000명 기준 **10** | 파드당 약 35~50 rps, 오픈 첫 10초 요청 약 300 rps |
| 원복 | 오픈 **30분 후** (요청이 평시로 내려온 뒤) | 원복 후에도 HPA 축소 안정화 5분이 추가로 걸린다 |
| 상한 | maxReplicas 16 그대로 | 계정 vCPU 한도·비용. 16개 한계는 약 550~600 rps |

예상 접속자가 다르면 `minReplicas ≈ 예상 오픈 첫 10초 rps ÷ 30` 으로 잡고 10~16 사이에서 고른다.

## 2. 사전 확장 (오픈 15분 전)

```powershell
cd "C:\Users\401-19\Desktop\3차프로젝트\git"
@'
{"spec":{"minReplicas":10}}
'@ | Out-File -Encoding ascii hpa-patch.json
kubectl -n linkticket patch hpa linkticket-booking --type merge --patch-file hpa-patch.json
Remove-Item hpa-patch.json
kubectl -n linkticket get pods -l app=booking -w
```

- 10개가 모두 `Running 1/1`이 될 때까지 본다. Pending이 2분 넘게 남으면 `kubectl get nodeclaim`, 파드 Events 확인 후 태환님 호출.
- Argo CD에서 HPA가 OutOfSync로 보인다. `selfHeal: false`라 되돌아가지 않는다. 오픈 중에는 sync하지 않는다.

## 3. 오픈 직전 확인 (오픈 5분 전)

```powershell
kubectl -n linkticket get hpa linkticket-booking
kubectl -n linkticket get pods -l app=booking
$ALB = kubectl -n linkticket get ingress linkticket -o jsonpath="{.status.loadBalancer.ingress[0].hostname}"
curl.exe -s -o NUL -w "%{http_code}`n" http://$ALB/ready
```

- REPLICAS 10, Ready 10, `/ready` 200

## 4. 오픈 중 관찰

```powershell
kubectl -n linkticket get hpa linkticket-booking -w
```

- CPU가 목표(60%)를 넘으면 HPA가 16까지 추가로 늘린다. 16에서도 넘으면 한계 → 대기열(가상 대기실) 같은 앱 단 대책이 필요하다(현재 미구현).

## 5. 원복 (오픈 30분 후)

```powershell
@'
{"spec":{"minReplicas":3}}
'@ | Out-File -Encoding ascii hpa-patch.json
kubectl -n linkticket patch hpa linkticket-booking --type merge --patch-file hpa-patch.json
Remove-Item hpa-patch.json
kubectl -n linkticket get hpa linkticket-booking
```

- Git 값(3)과 같아지므로 Argo CD도 Synced로 돌아온다.
- 파드는 축소 안정화 5분 뒤부터 분당 20%씩 줄어든다. 빈 노드는 Karpenter가 30초 뒤 회수한다.

## 6. 자동화 (향후 과제)

수동 절차가 반복되면 오픈 일정에 맞춰 minReplicas를 바꾸는 방식으로 자동화한다.
- KEDA `cron` 스케일러 (오픈 시각 기준 시작·종료) 또는
- CronJob이 HPA를 패치 (서비스 계정에 해당 HPA patch 권한만)

어느 방식이든 Git(values)에 일정을 두어 GitOps와 충돌하지 않게 한다.
