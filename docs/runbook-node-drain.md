# 노드 drain·장애 테스트 절차서

- 계획서: 6.1 P1 "PDB · Topology Spread · 노드 drain 테스트" (선웅, 12/08), 4막 "워커 노드 1대 중단 → 자가 치유"
- 목표 (계획서 6.2 가용성): **drain 중 에러율 < 1%, 가용 파드 ≥ PDB minAvailable**
- 함께 하는 사람: 태환 (노드·Karpenter 담당). B 시나리오(인스턴스 강제 종료)는 태환님 동의 후에만 진행
- 모든 명령은 PowerShell, `linkticket-app-eks` 폴더 기준
- 실행 기록: **A 시나리오 11/27 통과** (에러 0%, 47초, 증적 `2026-11-27_eks/32~33`). 결과는 6절, 그때 나온 문제는 8절에 반영했다.

## 0. 무엇을 검증하나

| 시나리오 | 상황 | 막아 주는 장치 | 기대 |
|---|---|---|---|
| **A. 계획된 drain** | 노드 점검·교체, Karpenter 통합(consolidation) | PDB(booking 2, main 1), preStop 10초, readiness, ALB 등록 해제 지연 15초 | 에러율 < 1%, booking Ready 2개 이상 유지 |
| **B. 갑작스러운 노드 장애** | EC2 인스턴스가 예고 없이 사라짐 (4막) | 여러 노드에 분산 배치(Topology Spread), ALB 헬스체크(10초 × 2회), Karpenter 노드 보충 | 순간 에러 후 자동 회복, 회복 시간 측정 |

A는 PDB가 **지켜 주는** 상황이고, B는 PDB가 **소용없는** 상황이다(축출이 아니라 노드가 사라짐). 두 결과를 나란히 두면 "PDB로 막는 장애"와 "분산 배치로 견디는 장애"를 구분해 설명할 수 있다.

현재 차트 값

| 항목 | main | booking |
|---|---|---|
| HPA 최소 / 최대 | 2 / 5 | 3 / 50 |
| PDB minAvailable | 1 | 2 |
| 분산 | AZ·노드 기준 `ScheduleAnyway` → **노드 기준 `DoNotSchedule` 변경 예정** (11/27 drain 때 main 2개가 한 노드에 몰림) | AZ·노드 기준 `ScheduleAnyway` |
| 종료 | preStop 10초 → SIGTERM, 유예 30초 | 같음 |
| ALB | `/ready` 10초 간격, 비정상 판정 2회, 등록 해제 지연 15초 | 같음 |

## 1. 사전 확인 (5분)

```powershell
$env:AWS_PROFILE = "linkticket-c"
kubectl config current-context                         # ...cluster/linkticket-dev-eks
kubectl get nodes -L karpenter.sh/nodepool,topology.kubernetes.io/zone,node.kubernetes.io/instance-type
kubectl -n linkticket get pods -l "app in (main,booking)" -o wide
kubectl -n linkticket get pdb,hpa
```

진행 조건 (하나라도 아니면 멈춘다)

- [ ] 노드 2대 이상, booking 파드가 **2대 이상의 노드**에 나뉘어 있다 (한 노드에 몰려 있으면 B에서 전부 사라진다)
- [ ] main 파드 2개가 **서로 다른 노드**에 있다. 같은 노드면 A는 PDB가 막아 주지만(축출 대기), B에서는 main이 잠깐 0개가 된다
- [ ] booking이 HPA 최소값(3개)으로 돌아와 있다 (이전 부하 테스트 직후면 5분쯤 기다린다)
- [ ] PDB `ALLOWED DISRUPTIONS`가 booking 1 이상, main 1 이상 (0이면 drain이 영원히 멈춘다)
- [ ] DB 초기화 Job이 실행 중이 아니다
- [ ] 다른 팀원 작업(배포·부하 테스트)과 겹치지 않는다

drain 대상 노드: booking 파드가 가장 많이 올라간 노드를 고른다.

```powershell
$NODE = "<위 목록에서 고른 노드 이름>"
kubectl -n linkticket get pods -o wide --field-selector spec.nodeName=$NODE
```

## 2. 관찰 창 띄우기 (창 4개)

```powershell
kubectl -n linkticket get pods -l "app in (main,booking)" -o wide -w     # 창 1: 파드 이동
kubectl -n linkticket get pdb -w                                         # 창 2: PDB 여유
kubectl get nodes -w                                                     # 창 3: 노드 상태·추가
kubectl -n linkticket get events -w --field-selector reason!=Pulled      # 창 4: 축출·스케줄 이벤트
```

## 3. 부하 걸기 (A·B 공통)

drain은 **부하가 걸린 상태**에서 해야 의미가 있다. HPA 확장과 섞이지 않게 중간 정도 부하로 유지한다.

- booking: 좌석 조회만(`HOLD_RATIO=0`) **초당 50건**. 11/27에는 100건으로 했는데, 좌석 목록(500석 JSON)이 무거워 HPA가 3 → 6개로 늘면서 지연(seat_list p95 4.33초)이 섞였다. 에러는 0이었지만 drain 영향과 부하 영향을 구분하기 어려웠다.
- main: `main_probe.js`를 함께 돌려 main 쪽 영향도 따로 잰다.

```powershell
# 창 5: booking 부하
cd loadtest\k6
$ALB = kubectl -n linkticket get ingress linkticket -o jsonpath="{.status.loadBalancer.ingress[0].hostname}"
k6 run -e BASE_URL=http://$ALB -e SESSIONS=../out/sessions.json -e PEAK_RPS=50 -e HOLD_RATIO=0 -e HOLD_MIN=6 booking_sustained.js 2>&1 | Tee-Object -FilePath <증적 폴더>\drain_load.txt

# 창 6: main 프로브
cd loadtest\k6
$ALB = kubectl -n linkticket get ingress linkticket -o jsonpath="{.status.loadBalancer.ingress[0].hostname}"
k6 run -e BASE_URL=http://$ALB -e RATE=20 -e DURATION=8m main_probe.js 2>&1 | Tee-Object -FilePath <증적 폴더>\drain_main_probe.txt
```

k6 시작 후 **2분** 기다려 지연시간이 안정된 뒤 4절을 시작한다. 시각을 기록한다(`Get-Date`).

## 4. 시나리오 A: 계획된 drain

```powershell
Get-Date
kubectl drain $NODE --ignore-daemonsets --delete-emptydir-data --timeout=5m
Get-Date
```

- `--delete-emptydir-data`: 앱 파드는 `/tmp`(메트릭 파일)에 emptyDir를 쓴다. 이 옵션이 없으면 drain이 거부된다. 내용은 다시 만들어지는 임시 파일이다.
- 진행 중 `Cannot evict pod as it would violate the pod's disruption budget`가 반복되면 **정상**이다. PDB가 축출을 막고, 새 파드가 Ready가 되면 다음 축출이 진행된다. 이 메시지가 증적의 핵심이다.

관찰할 것

| 창 | 볼 것 |
|---|---|
| 1 | 대상 노드의 파드가 Terminating → 다른 노드에 새 파드 Pending → Running 1/1 |
| 2 | booking `ALLOWED DISRUPTIONS`가 0이 되는 순간이 있어도 **음수가 되지 않음**, Ready 수가 2 아래로 내려가지 않음 |
| 3 | 대상 노드 `SchedulingDisabled`, 자리가 부족하면 Karpenter가 새 노드 추가 |
| 4 | `Evicted`/`Killing`, `Scheduled`, PDB 거부 메시지 |

drain 완료 후

```powershell
kubectl -n linkticket get pods -l "app in (main,booking)" -o wide     # 모두 다른 노드에서 Running 1/1
kubectl uncordon $NODE                                                # 노드를 다시 쓰게 한다. NotFound면 Karpenter가 빈 노드를 이미 정리한 것(정상)
```

k6가 끝나면 결과의 `http_req_failed`, `http_reqs{status:0}`, `{status:502}`, `{status:503}`을 기록한다.

## 5. 시나리오 B: 노드 갑작스러운 장애 (태환님 동의 후)

A가 끝나고 파드가 고르게 퍼진 상태에서, 3절의 부하를 다시 걸고 2분 뒤 진행한다.

```powershell
$NODE = "<booking 파드가 있는 다른 노드>"
$IID = (kubectl get node $NODE -o jsonpath="{.spec.providerID}").Split("/")[-1]
$IID                                                                   # i-로 시작하는지 확인
Get-Date
aws ec2 terminate-instances --instance-ids $IID --query "TerminatingInstances[0].CurrentState.Name"
```

예상 흐름

| 경과 | 일어나는 일 |
|---|---|
| 0초 | 인스턴스 종료. 그 노드의 파드로 가던 요청 실패 시작 |
| ~20초 | ALB 헬스체크 2회 실패 → 해당 타깃 제외 (이후 요청은 다른 파드로) |
| ~40초~1분 | 노드 NotReady → 노드 객체 삭제 → 파드 다른 노드에 재생성 |
| 1~3분 | Karpenter가 새 노드 추가(필요 시), 복제본 수 회복 |

기록: 종료 시각, 실패가 멈춘 시각, booking Ready 수가 원래대로 돌아온 시각, 새 노드 Ready 시각.

## 6. 판정 기준과 기록표

| 항목 | 목표 | A 결과 | B 결과 |
|---|---|---|---|
| 요청 실패율 (`http_req_failed`) | A < 1% | **0%** (booking 29,424건, main 5,992건) ✅ | (측정) |
| 5xx / status 0 건수 | A 0에 가까움 | **0** ✅ | |
| booking Ready 최소값 | ≥ 2 (PDB) | **2 이상 유지** ✅ | |
| main Ready 최소값 | ≥ 1 (PDB) | **1 이상 유지** ✅ (두 번째 축출을 PDB가 7회 거절, 대체 파드 Ready 후 축출) | |
| drain 소요 | 측정 | **47초** (15:27:46 → 15:28:33) | |
| 파드 재배치 완료 시간 | 측정 | main 대체 파드 Ready 약 33초 | |
| 새 노드 Ready 시간 (Karpenter) | 측정 | drain·HPA 확장 중 노드 2대 추가, 비워진 노드는 Karpenter가 자동 정리 | |
| p95 변화 (drain 전 → 중) | 측정 | main 25.88ms (평소 범위). booking seat_list 4.33초는 부하 설정 영향(3절) | |

A 실행 조건 (11/27): booking 100rps 좌석 조회(`HOLD_RATIO=0`) + main 20rps, 대상 노드 `ip-10-0-21-166` (booking 1, main 2).

## 7. 증적

`docs/evidence/<날짜>_eks/`에 번호를 이어서 저장한다(11/27은 32~33번). 텍스트는 `| Out-File -Encoding utf8`로 저장한다(GitHub에서 열람 가능).

- [ ] 사전 상태: 노드·파드 배치·PDB·HPA (1절 출력)
- [ ] A: drain 출력(PDB 거부 메시지 포함), 창 1·2 흐름, k6 결과
- [ ] B: 종료 명령·시각, 창 1·3 흐름, k6 결과
- [ ] Grafana: 요청 수·에러율·booking 복제본 수 그래프 (ServiceMonitor가 켜져 있을 때)
- [ ] 기록표(6절) 채운 버전

## 8. 문제 대응

| 증상 | 원인 | 조치 |
|---|---|---|
| drain이 5분 넘게 멈춤 | PDB 여유 0이 계속됨 (복제본 = minAvailable, 또는 새 파드가 Ready가 안 됨) | 창 1에서 새 파드 상태 확인. Pending이면 노드 자원 부족 → Karpenter 이벤트 확인 (태환). 급하면 `Ctrl+C` 후 `kubectl uncordon $NODE` |
| `cannot delete Pods with local storage` | `--delete-emptydir-data` 누락 | 옵션 추가 후 재실행 |
| drain 중 502/503이 짧게 다수 | 새 파드가 k8s에서는 Ready지만 ALB 등록 전 | 개선안: 태환님께 linkticket 네임스페이스에 `elbv2.k8s.aws/pod-readiness-gate-inject=enabled` 라벨 요청 (ALB에 등록·정상 확인 후에만 다음 축출 진행) |
| B에서 booking이 전부 사라짐 | 파드가 한 노드에 몰려 있었음 | 1절 조건 위반. 분산 규칙을 `DoNotSchedule`로 강화할지 검토 |
| main 2개가 한 노드에 있음 (11/27 실제 발생) | 노드 기준 분산이 `ScheduleAnyway`(가능하면 분산)라 자리가 그 노드에만 있으면 몰림 | A는 PDB가 막아 줘서 영향 없음. B 전에는 한 개를 재시작해 다른 노드로 옮긴다. 근본 조치: main 노드 기준 `DoNotSchedule` + `nodeTaintsPolicy: Honor` |
| drain 중 지연이 크게 늘어남 (11/27 seat_list p95 4.33초) | 부하가 커서 HPA 확장과 겹침 | 3절대로 50rps로 낮춘다. 에러가 0이면 drain 판정에는 영향 없음 |
| Karpenter가 drain한 노드를 바로 지움 | 빈 노드 통합(consolidation) 동작 | 정상. 기록에 남긴다 |

## 9. 정리

```powershell
kubectl get nodes                                                   # cordon된 노드 남아 있지 않은지 (SchedulingDisabled)
kubectl -n linkticket get pods -l "app in (main,booking)" -o wide   # 모두 Running 1/1
kubectl -n linkticket get pdb                                       # ALLOWED DISRUPTIONS 정상
```
