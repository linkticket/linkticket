# LINKTICKET 3차 트러블슈팅 기록

- 작성: 선웅 (플랫폼 패키징 & 데이터 보안)
- 기간: 2026-11-24 (1단계 설계 · 데이터 계층 구축 · 앱 EKS 전환)
- 형식: 증상 → 원인 → 해결 → 검증/증적 → 교훈

| # | 분류 | 제목 | 상태 |
|---|---|---|---|
| 1 | Terraform | RDS 파라미터 그룹 `slow_query_log` 오류로 apply 중단 | ✅ 해결 |
| 2 | 앱(2차 코드) | ALB 뒤에서 좌석 선점 레이트리밋이 전원에게 걸릴 위험 | ✅ 해결 |
| 3 | 앱(2차 코드) | 좌석 선점 락 해제 경쟁 조건 | ✅ 해결 |
| 4 | 앱(2차 코드) | Probe·ALB 헬스체크 실패 예상 | ✅ 해결 |
| 5 | DB 스키마 | 2차 마이그레이션 파일과 모델 불일치 | ✅ 해결 |
| 6 | 아키텍처 | 세션 Redis 저장으로 NetworkPolicy 설계와 충돌 | ✅ 해결 (팀 합의) |
| 7 | EKS | Kubernetes 1.31 연장 지원 요금 위험 | ✅ 해결 (태환) |
| 8 | 로컬 환경 | Docker Desktop 엔진 시작 불가 (가상화) | ⏸ 진행 중 |
| 9 | 협업 | 팀원 GitHub push 403 | ✅ 해결 |
| 10 | 보안(CI) | Trivy HIGH/CRITICAL로 CI 실패 (Django 4.2 지원 종료 등) | ✅ 해결 (CI 재검증 통과) |
| 11 | 배포 설정 | ESO 0.12.1 ↔ ExternalSecret apiVersion 불일치 (배포 전 발견) | ✅ 해결 |

---

## 1. RDS 파라미터 그룹 `slow_query_log` 오류로 apply 중단

**증상**
`terraform apply` 중 RDS 인스턴스 생성 전 단계에서 실패. KMS·보안그룹·ElastiCache·시크릿 일부는 생성되고 RDS는 생성되지 않은 부분 적용 상태가 됨.
```
Error: modifying RDS DB Parameter Group (linkticket-dev-mariadb-...):
api error InvalidParameterValue: Could not find parameter with name: slow_query_log
```

**원인**
MariaDB 10.11용 RDS 파라미터 그룹(`mariadb10.11` 패밀리)에는 `slow_query_log`라는 이름이 없다. MySQL 기준 파라미터 이름을 그대로 사용한 것이 원인.

**해결**
1. `modules/data/rds.tf`에서 `slow_query_log`, `long_query_time` 파라미터 블록 제거 (슬로우 쿼리 로그는 계획서 필수 항목 아님)
2. 기존 `tfplan` 삭제 후 `terraform plan` 재실행
3. 실패로 tainted 상태가 된 빈 파라미터 그룹은 교체(create → destroy)되고, RDS 인스턴스·`db-app` 시크릿만 추가 생성되는 것을 plan에서 확인 후 apply

**검증/증적**
- 재실행 plan: `3 to add, 0 to change, 1 to destroy` (destroy는 tainted 파라미터 그룹 1개뿐)
- apply 완료: `Resources: 3 added, 0 changed, 1 destroyed`
- 이후 `terraform plan` → `No changes`

**교훈**
- 엔진 계열이 같아도(MySQL/MariaDB) 파라미터 이름은 다를 수 있다. 추가 전에 실제 목록을 조회한다.
  ```powershell
  aws rds describe-engine-default-parameters --db-parameter-group-family mariadb10.11 `
    --query "EngineDefaults.Parameters[?contains(ParameterName,'slow')].[ParameterName,IsModifiable]" --output table
  ```
- apply가 중간에 실패해도 이미 만든 리소스는 State에 남는다. 처음부터 다시 만들지 말고, 고친 뒤 **plan을 새로 떠서** destroy 대상이 의도한 것뿐인지 확인한다.
- 이전 `tfplan`은 코드가 바뀌면 쓸 수 없다. plan 파일에는 비밀번호가 평문으로 들어 있으므로 apply 후 즉시 삭제한다.

---

## 2. ALB 뒤에서 좌석 선점 레이트리밋이 전원에게 걸릴 위험 (2차 코드)

**증상 (EKS 이전 전 코드 리뷰에서 발견)**
2차 코드는 좌석 선점 요청을 IP당 분당 10회로 제한하는데, IP를 `request.META["REMOTE_ADDR"]`로 판별하고 있었다.

**원인**
EKS에서는 모든 요청이 ALB를 거쳐 들어오므로 `REMOTE_ADDR` = ALB 노드 IP다. 이대로 배포하면 전체 사용자가 ALB IP 하나로 묶여 티켓 오픈 직후 바로 429(Too Many Requests)가 발생한다. k6 부하 테스트도 409 대신 429만 받게 된다.

**해결**
- `common/client_ip.py` 신설: `X-Forwarded-For`의 **오른쪽에서 신뢰 프록시 수(`NUM_PROXIES`)만큼 센 값**을 클라이언트 IP로 사용. 왼쪽 값은 클라이언트가 위조할 수 있으므로 쓰지 않는다. (ALB 1단 → `NUM_PROXIES=1`)
- 레이트리밋 횟수를 환경 변수(`HOLD_RATE_LIMIT_MAX_ATTEMPTS`)로 분리해, 출발지 IP가 하나인 k6 정합성 테스트 때만 완화

**검증/증적**
- `ClientIpTests`: 위조 값이 앞에 있어도 ALB가 덧붙인 맨 뒤 값 사용, 직접 접속 시 `REMOTE_ADDR` 사용

**교훈**
- 온프레미스/EC2에서 EKS+ALB로 옮기면 "요청이 어디서 왔는지"를 판단하는 모든 코드(레이트리밋, 감사 로그, WAF 상관 분석)를 다시 봐야 한다.

---

## 3. 좌석 선점 락 해제 경쟁 조건 (2차 코드)

**증상 (코드 리뷰에서 발견)**
락 해제가 `GET`으로 소유자 확인 → `DELETE` 두 번의 Redis 호출로 나뉘어 있었다. 레이트리밋도 `INCR` → `EXPIRE` 두 번으로 나뉘어 있었다.

**원인**
- 해제: `GET`과 `DELETE` 사이에 TTL이 만료되고 다른 회원이 같은 좌석을 선점하면, 첫 회원의 `DELETE`가 **다른 회원의 락을 지운다.**
- 레이트리밋: `INCR` 직후 프로세스가 죽으면 TTL 없는 키가 남아 해당 IP가 영구 차단된다.

**해결**
두 동작을 모두 **Lua 스크립트 1회 호출**로 바꿔 Redis가 원자적으로 실행하게 했다 (`catalog/services.py`).
```lua
-- 내 락일 때만 삭제
if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end
return 0
```
선점 자체는 기존대로 `SET key member_id NX EX 300` 단일 명령(원자적)을 유지.

**검증/증적**
- `SeatHoldAtomicityTests`: 스레드 100개가 같은 좌석을 동시에 선점 시도 → 정확히 1건만 성공
- 다른 회원은 남의 락을 지울 수 없음, 레이트리밋 키에 항상 TTL 존재
- 로컬 시뮬레이션: CSRF 검사를 켠 상태에서 같은 좌석 선점 요청 100건 → 200 1건, 409 99건

**교훈**
- "확인 후 처리"를 두 번의 호출로 나누면 그 사이에 상태가 바뀔 수 있다. 분산 락은 획득과 해제 모두 원자적이어야 한다.
- 정합성은 Redis 락 하나에 의존하지 않고 3단계로 막았다: ① Redis 락 → ② 결제 시 예매 행 잠금(중복 결제 요청은 기존 결제 반환) → ③ 확정 좌석 `active_seat_id` UNIQUE (취소 시 NULL로 재판매 허용).

---

## 4. Probe·ALB 헬스체크 실패 예상 (2차 코드)

**증상 (코드 리뷰에서 발견)**
2차 코드에는 헬스체크 엔드포인트가 없었고, 그대로 두면 EKS에서 헬스체크가 모두 실패할 구조였다.

**원인**
- kubelet Probe와 ALB 헬스체크는 **평문 HTTP**로 호출 → `SECURE_SSL_REDIRECT=True`이면 301 응답 → ALB는 200만 정상으로 판단
- Probe·ALB의 `Host` 헤더는 **파드 IP** → `ALLOWED_HOSTS`에 없어서 400 응답

**해결**
`common/health.py`의 `HealthCheckMiddleware`를 MIDDLEWARE **맨 앞**에 두어, 리다이렉트·Host 검사보다 먼저 응답하게 했다.
- `/health` (liveness): 프로세스 생존만 확인. DB 장애로 파드가 재시작 루프에 빠지지 않게 외부 의존성은 보지 않음
- `/ready` (readiness·ALB): DB 연결 + booking 역할이면 Redis PING까지 확인, 실패 시 503

**검증/증적**
- `HealthCheckTests`: `Host=10.0.16.25:8000` + SSL 리다이렉트 켠 상태에서 `/health` 200, Redis 장애 시 booking `/ready` 503, main `/ready`는 Redis를 호출하지 않음
- gunicorn(EKS 설정)으로 실제 기동 후 `/health`, `/ready` 응답 확인

**교훈**
- liveness와 readiness는 목적이 다르다. liveness에 DB 확인을 넣으면 DB 장애가 전체 파드 재시작으로 번진다.

---

## 5. 2차 마이그레이션 파일과 모델 불일치

**증상**
`python manage.py makemigrations --check` 결과 accounts·catalog·events 등 6개 앱에서 모델과 마이그레이션 파일이 달랐다. tickets·coupons·events·notices 일부는 마이그레이션 자체가 부족했다.

**원인**
2차는 온프레미스 DB를 덤프로 옮겨서 운영했기 때문에 Django 마이그레이션을 실제로 사용하지 않았던 것으로 보인다. 빈 DB에서 `migrate`를 하면 오래된 스키마가 만들어진다.

**해결**
3차 RDS는 빈 DB에서 시작하므로(팀 합의 5번), 현재 모델 기준으로 앱별 `0001_initial` **기준선을 재생성**했다. 같은 작업에서 3차 변경(확정 좌석 `active_seat_id` UNIQUE, 예매 `idempotency_key`)도 반영.

**검증/증적**
- 재생성 후 `makemigrations --check` 변경 없음, SQLite에서 `migrate` 성공
- 실제 MariaDB 적용은 DB 초기화 Job(`bootstrap_db`)으로 수행 예정

**교훈**
- "코드가 있다"와 "그 코드로 DB를 만들 수 있다"는 다르다. 이관 전에 빈 DB에서 처음부터 만들어 보는 검증이 필요하다.
- 2차 데이터 이관이 필요해지면 이 방식은 맞지 않으므로 그때 다시 설계한다.

---

## 6. 세션 Redis 저장으로 NetworkPolicy 설계와 충돌

**증상**
계획서 6.3절은 "main 파드 → Redis 차단"(booking만 Redis 사용)을 목표로 했지만, 2차 코드는 로그인 세션을 Redis(`cached_db`)에 저장하고 있었다.

**원인**
세션이 Redis에 있으면 main도 로그인 처리를 위해 Redis가 필요하다. 이대로 NetworkPolicy를 적용하면 로그인이 깨진다.

**해결**
- 팀 합의 1번: **세션을 DB에 저장** (`SESSION_BACKEND=db`)
- main 파드는 Redis를 전혀 사용하지 않게 되어 6.3절 2번 정책이 성립. Redis는 booking의 좌석 선점 락 전용
- 함께 main/booking URL을 역할별로 분리(팀 합의 2번): ALB가 booking 경로를 main으로 잘못 보내도 main은 Redis에 접근하지 않고 404

**검증/증적**
- `HealthCheckTests.test_main_readiness_does_not_touch_redis`
- `RoutingConsistencyTests`: Django 역할별 URL·Helm Ingress·로컬 nginx 경로 일치 (Ingress에서 경로 하나를 일부러 지우면 테스트 실패 확인)

**교훈**
- 네트워크 정책은 "애플리케이션이 실제로 어디에 접속하는가"를 알아야 설계할 수 있다. 인프라 설계 전에 앱 의존성을 먼저 확인한다.

---

## 7. Kubernetes 1.31 연장 지원 요금 위험

**증상**
초기 EKS 코드가 `kubernetes_version = "1.31"`로 되어 있었다.

**원인**
EKS 1.31은 2025-11-26에 표준 지원이 끝나 연장 지원 구간이며, 연장 지원도 2026-11-26에 종료된다. 연장 지원 버전은 컨트롤 플레인 요금이 시간당 $0.60로 표준($0.10)의 6배다. 1.34도 2026-12-02에 표준 지원이 끝나 프로젝트 도중 연장 지원으로 넘어간다.

**해결**
EKS 1.35로 변경 (태환 v2 반영). 계획서 6.4절 예산 원칙에 "표준 지원 버전 유지" 추가.

**교훈**
- 관리형 서비스는 "버전 = 비용"이다. 예제 코드의 버전을 그대로 쓰지 말고 지원 일정을 확인한다.
- 참고: kubectl은 클러스터와 마이너 버전 ±1까지만 공식 지원한다(클라이언트 1.37 ↔ 클러스터 1.35는 범위 밖).

---

## 8. Docker Desktop 엔진 시작 불가 (진행 중)

**증상**
Docker Desktop 실행 시 `Virtualization support not detected`, 엔진 정지. `docker version`의 Server 항목은 500 오류.

**확인한 내용**
| 확인 | 결과 |
|---|---|
| 작업 관리자 CPU "가상화" | 사용 |
| `HypervisorPresent` | True |
| `bcdedit` `hypervisorlaunchtype` | 처음엔 항목 없음 → `auto` 설정 |
| `VirtualMachinePlatform` 기능 | `EnablePending` (재부팅 후에도 유지) |
| `wsl --status` | "가상화가 활성화되지 않은 컴퓨터에서는 WSL2를 시작할 수 없습니다" |

**추정 원인**
Windows 기능 "가상 머신 플랫폼" 설치가 재부팅 중 마무리되지 않음. 빠른 시작(종료 후 켜기) 때문이거나, 교육장 PC 복원 프로그램이 재부팅 시 설정을 되돌리는 것으로 추정.

**시도한 조치**
`wsl --install`, `wsl --install --no-distribution`, `dism /enable-feature VirtualMachinePlatform`, `bcdedit /set hypervisorlaunchtype auto`, 재부팅

**다음 단계**
- `shutdown /r /t 0`으로 완전 재시작 후 재확인
- 해결 안 되면 담당자에게 복원 프로그램 해제·관리자 처리 요청
- 그동안 Docker 없이 진행: 단위 테스트(25개 통과), `helm lint` 통과, 이미지 빌드는 CI(GitHub Actions)에서, 통합 확인은 EKS에서

**교훈**
- 공용 PC에서는 개발 환경 전제(가상화, 관리자 권한)를 프로젝트 초기에 확인해야 한다.
- 로컬 실행 환경에만 의존하지 않도록, 핵심 로직은 Docker 없이 도는 단위 테스트로 검증해 두는 것이 안전하다.

---

## 9. 팀원 GitHub push 403

**증상**
팀원이 `linkticket/linkticket` 저장소를 clone은 되는데, 작업 브랜치 push 시 403 Write access 오류.

**원인**
Organization 초대만 하면 기본 저장소 권한(Base permissions)이 **Read**다.

**해결**
Organization Settings → Member privileges → Base permissions를 **Write**로 변경. (Owner 권한은 부여하지 않음)
권한을 줬는데도 403이면 PC에 다른 GitHub 계정이 로그인된 경우이므로, Windows 자격 증명 관리자에서 `git:https://github.com` 항목 삭제 후 재로그인.

**교훈**
- 저장소를 만들 때 팀원 권한까지 한 번에 설정한다.
- 무료 플랜 Private 저장소는 main 브랜치 보호 규칙이 강제되지 않으므로 "브랜치 → PR → merge"를 팀 규칙으로 운영한다.

---

## 10. Trivy HIGH/CRITICAL로 CI 실패 (의존성 취약점)

**증상**
GitHub Actions에서 Django 테스트와 이미지 빌드는 성공했지만, Trivy 이미지 검사에서 HIGH/CRITICAL 취약점이 탐지되어 CI가 실패 처리됨. (성민 보고)

**원인** (pip-audit로 확인, 총 54건)
| 패키지 | 사용 버전 | 취약점 | 수정 버전 | 비고 |
|---|---|---|---|---|
| Django | 4.2.30 | 9건 | 5.2.15~5.2.17 | **4.2 LTS는 2026-04 지원 종료** → 앞으로도 패치 없음 |
| djangorestframework | 3.17.2 | 3건 | 3.18.2 | 3.18은 Django 5.2 이상 필요 (4.2에 묶여 못 올라가던 상태) |
| Pillow | 12.3.0 | 42건 | 13.0.0 | 요구사항 상한 `<13` 때문에 수정판 설치 불가 |

**해결**
- `requirements.txt`: `Django>=5.2.19,<6.0` (5.2 LTS, 2028-04까지 지원), `djangorestframework>=3.18.3,<3.19`, `Pillow>=13.0.0,<14`
- `Dockerfile`: 런타임 이미지에 `apt-get upgrade -y`(Debian 보안 패치 반영), 런타임에 불필요한 `pip`·`setuptools`·`wheel` 제거
- 함께 쓰는 라이브러리 호환성 확인: django-prometheus 2.5.0(Django 4.2~6.0), whitenoise 6.12.0(~6.0), DRF 3.18.3(5.2~6.1)

**검증/증적**
- 업그레이드 후 pip-audit: 직접·간접 의존성 전체 **0건**
- 전체 테스트 79개: 실패 6건은 업그레이드 전과 **동일한 2차 NFT 테스트**(신규 실패 없음), 3차 핵심 25개 통과
- `makemigrations --check` 변경 없음, Deprecation 경고 없음, EKS 설정(main/booking) 로드 정상, collectstatic 정상
- 좌석 선점 100건 흐름(200 1건·409 99건), gunicorn + 메트릭 9102 정상
- GitHub Actions 재검증 (성민, PR #4): Django EKS 핵심 테스트 PASS(13초) · Docker 이미지 빌드 PASS(26초) · **Trivy HIGH/CRITICAL PASS**(21초) · Build Job SUCCESS(1분 5초)

**교훈**
- "LTS"도 끝이 있다. 프레임워크 지원 종료일을 프로젝트 시작 시점에 확인한다.
- 버전 상한(`<13`)은 호환성을 지키지만 보안 수정판까지 막는다. 상한은 메이저 버전 단위로 두고, 정기적으로 pip-audit/Trivy로 확인한다.

---

## 11. ESO 0.12.1 ↔ ExternalSecret apiVersion 불일치 (배포 전 발견)

**증상 (팀원 간 설정 대조 중 발견)**
태환 님 클러스터의 External Secrets Operator는 차트 `0.12.1`(API `external-secrets.io/v1beta1`)인데, 앱 Helm Chart의 ExternalSecret 기본 apiVersion은 `external-secrets.io/v1`이었다.

**원인**
ESO의 `v1` API는 0.16 이후 버전에만 있다. 그대로 배포했다면 `no matches for kind "ExternalSecret" in version "external-secrets.io/v1"`로 ExternalSecret 생성이 실패하고, sync wave 순서상 뒤에 오는 DB 초기화 Job(wave -1)과 앱 Deployment(wave 0)까지 모두 멈췄을 것이다.

**해결**
- `helm/linkticket/values-dev.yaml`: `externalSecrets.apiVersion: external-secrets.io/v1beta1` (ESO를 0.16 이상으로 올리면 `v1`로 변경)
- 같은 대조 과정에서 플랫폼 YAML(`k8s/platform/`)에 같은 이름의 ExternalSecret이 중복 정의된 것도 발견 → 플랫폼 쪽 삭제, ExternalSecret은 앱 차트만 관리(ClusterSecretStore·ESO·IRSA는 플랫폼)
- NetworkPolicy 대조: `default-deny-all`이 linkticket 네임스페이스에만 적용되는지, 앱 파드의 RDS 3306·DNS 53 허용이 있는지 확인 완료 (태환)

**교훈**
- 서로 다른 사람이 만든 차트·애드온은 "버전과 API"를 맞춰 봐야 한다. 클러스터가 뜨기 전에 인터페이스(이름·apiVersion·라벨·포트)를 문서로 대조하면 배포 당일 장애를 막을 수 있다.
- 같은 리소스를 두 곳(앱 차트·플랫폼 YAML)에서 만들지 않는다. 리소스마다 소유자를 하나로 정한다.

---

## 12. 로컬 통합 환경: `/ready` 503 → migrate 실패 (Docker 복구 후 첫 실행)

**증상**
`docker compose up` 후 `/health`는 200인데 `/ready`가 main·booking 모두 `{"checks": {"db": "fail"}}` 503. MariaDB 사용자 목록에 앱 계정 `ticket_app`이 없었다.

**원인 (2단계)**
1. **실행 순서 누락**: MariaDB는 root만 만들고 앱 계정(DML 전용)은 `migrate`(=`bootstrap_db`, EKS DB 초기화 Job과 같은 명령)가 만든다. `migrate`가 별도 프로필이라 건너뛰고 앱만 띄울 수 있었고, 앱은 계정 없이도 기동해 겉보기엔 정상이었다.
2. **migrate 자체 실패 (`exit 1`)**: `app.env`의 `PROMETHEUS_MULTIPROC_DIR=/tmp/prometheus` 때문에 migrate가 DB 쿼리 지표를 기록하려다 `FileNotFoundError`로 종료. 이 디렉터리는 gunicorn 시작 훅(`on_starting`)만 만들기 때문에 gunicorn 없이 도는 관리 명령에는 없었다. (EKS Job은 처음부터 `METRICS_ENABLED=False`라 영향 없음)

**해결**
- `docker-compose.local.yml`: main·booking이 `migrate: service_completed_successfully`를 기다리도록 변경 → `up -d --build` 한 번으로 DB 준비 → 계정·스키마 → 앱 순서 보장 (EKS sync wave -1 → 0과 동일)
- `docker-compose.local.yml`: migrate에 `METRICS_ENABLED=False`, `PROMETHEUS_MULTIPROC_DIR=""` (EKS Job과 동일)
- `config/settings_eks.py`: 메트릭이 켜진 상태로 관리 명령(seed_loadtest 등)을 실행해도 디렉터리를 먼저 만들도록 방어 코드 추가
- `common/health.py`: readiness 실패 로그에 DB 오류 코드 표시(`OperationalError(1045)` 등). 메시지 본문은 계정·호스트가 섞일 수 있어 남기지 않음

**검증**
- migrate `Exited (0)`, `ticket_app` 생성, `/ready` main 200(db ok)·booking 200(db ok, redis ok)
- `/metrics` 출력, 컨테이너 사용자 `uid=10001(app)` (Non-root)
- 테스트 27개 통과

**교훈**
- 초기화 작업과 앱 사이의 "순서"는 사람이 기억하게 두지 말고 설정(depends_on, sync wave)으로 강제한다.
- liveness(`/health`)만 보면 장애를 놓친다. 의존성까지 확인하는 readiness를 함께 본다.
- 같은 이미지를 웹 서버·일회성 명령 두 용도로 쓰면, 웹 서버 시작 훅에만 있는 준비 작업이 명령 쪽에서 빠질 수 있다.

---

## 13. 과부하 중 booking 파드 재시작 반복 → CrashLoopBackOff (로컬 HPA 실험에서 발견, 배포 전 수정)

**증상**
Docker Desktop Kubernetes에 EKS와 같은 차트를 올리고 booking 1개에 500 RPS를 걸자, 파드가 약 40~60초마다 재시작됐다. 5회 재시작 후 `CrashLoopBackOff`가 됐고, 요청 실패율은 55%, p95는 11초였다.

**원인**
- gunicorn sync 워커는 kubelet의 Probe 요청도 일반 요청과 **같은 대기열**에서 처리한다.
- 과부하로 워커 2개가 모두 바쁘면 HTTP liveness(`/health`, timeout 2초)가 3회 연속 실패하고, kubelet이 "죽었다"고 판단해 컨테이너를 재시작한다.
- 재시작하면 처리 중이던 요청이 모두 실패한다. 다시 떠도 여전히 과부하라 같은 일이 반복된다.
- 파드가 여러 개인 EKS에서는 한 파드의 부하가 다른 파드로 몰려 **연쇄 재시작**으로 번질 수 있다.

**해결** (`helm/linkticket/values.yaml`, `templates/deployments.yaml`)
- liveness를 `tcpSocket`으로 변경했다. 워커가 바빠도 커널이 연결을 받아 주므로, "바쁨"을 "죽음"으로 오판하지 않는다. 멈춘 워커는 gunicorn master가 timeout(30초)으로 직접 교체한다.
- readiness는 HTTP `/ready`(DB·Redis 확인)를 유지하고, timeout을 3초에서 5초로, 실패 허용을 2회에서 3회로 늘렸다.
- startup은 HTTP `/health`를 유지했다.

**검증**
같은 부하(300 RPS)에서 재시작 0회. 실패율 55% → 32%(남은 실패는 파드 1개의 readiness 일시 이탈과 14번). HPA를 켜면 readiness 흔들림도 없어졌다.

**교훈**
- liveness는 "재시작해야만 고쳐지는 상태"만 감지해야 한다. 외부 의존성이나 부하 때문에 실패할 수 있는 검사를 liveness에 두면, 장애를 오히려 키운다.
- 과부하 테스트는 성능 측정만이 아니라 **Probe 설계 검증**이기도 하다.

---

## 14. 로컬 부하 테스트 실패율 약 24% = PC 임시 포트 고갈 (앱 문제 아님)

**증상**
HPA를 켜서 지연시간은 정상(p95 23~44ms)인데 `http_req_failed`가 약 24%였다.

**원인 분석**
- k6에 상태 코드별 집계를 추가했더니, 실패 21,753건 중 **21,751건이 status 0**(응답 없이 연결 단계에서 실패)이었다. 500 응답은 2건뿐이었다.
- 테스트 중 `(Get-NetTCPConnection -State TimeWait).Count`는 **18,321**이었다. Windows 임시 포트 범위(약 16,384개)를 넘은 값이다.
- gunicorn sync 워커는 keep-alive를 지원하지 않는다. LoadBalancer를 통해 직결하면 요청마다 새 연결이 생기고(초당 약 250개), 닫힌 연결은 TIME_WAIT로 포트를 약 2분간 붙잡는다. 오전 compose 테스트는 nginx가 연결을 재사용했고 10초 만에 끝나서 이 문제가 드러나지 않았다.

**결론**
부하 발생기(PC) 쪽 한계다. A·B가 같은 조건이라 비교 결과는 유효하다. EKS에서는 k6와 ALB 사이 연결이 재사용되므로 재현 가능성은 낮다. 내일 같은 집계로 확인한다.

**교훈**
- 실패율만 보지 말고 **실패를 분류**해야 원인이 서버인지 클라이언트인지 가려진다.
- 부하 발생기 자체가 병목이 될 수 있다. 큰 부하는 별도 발생기(EC2·k6-operator)에서 만든다(계획서 6.2).

---

## 15. Kyverno 사전 검사가 "0건 적용"으로 통과처럼 보임 (CLI 버전 ≠ 정책 API 버전)

**증상**
앱 차트 렌더링 결과에 수빈 님 정책 3종을 Kyverno CLI로 돌렸더니 `Applying 0 policy rule(s) to 17 resource(s)`, `pass: 0, fail: 0`. 실패가 0이라 통과처럼 보였다.

**원인**
- 정책이 `policies.kyverno.io/v1` `ValidatingPolicy`(Kyverno 1.17 이상의 CEL 기반 새 형식)인데, 처음 쓴 CLI가 1.13이라 이 형식을 정책으로 인식하지 못했다.
- 추가로 PowerShell 5의 파이프(`helm template | Out-File`)가 한글 주석이 든 출력을 다시 인코딩해 `yaml: control characters are not allowed` 오류가 났다.
- CLI 1.17로 바꾼 뒤에는 ExternalSecret(CRD)을 몰라서 `no matches for kind "ExternalSecret"`로 중단됐다.

**해결**
- `helm template ... --output-dir rendered`로 helm이 UTF-8 파일을 직접 쓰게 함
- Docker로 CLI 실행: `ghcr.io/kyverno/kyverno-cli:v1.17.1`
- 정책 대상(Pod를 만드는 리소스)인 `deployments.yaml`, `job-db-bootstrap.yaml`만 `--resource`로 지정
- 결과 `pass: 9, fail: 0, skip: 0` (정책 3 × 리소스 3, autogen으로 Deployment·Job에도 적용됨) → `docs/evidence/20261125-kyverno-precheck.txt`
- 클러스터 Kyverno가 1.20.0(차트 3.10.0)으로 1.17 이상임을 수빈 님과 확인

**교훈**
- "fail 0"은 "검사함"이 아니다. **적용된 규칙 수와 skip 수**를 함께 본다.
- 정책 도구도 API 버전이 있다. 검사 도구 버전을 클러스터에 설치할 버전에 맞춘다 (11번 ESO apiVersion과 같은 유형).

---

## 16. Argo CD Deploy Key 등록 불가: "Disabled by linkticket" (조직 정책)

**증상**
저장소 Settings → Deploy keys에 "Disabled by linkticket"가 표시되고 키를 추가할 수 없었다. 성민 님(Write 권한)은 Deploy Key 조회 API에서 404를 받았다.

**원인**
- 조직(linkticket) 설정에서 저장소 Deploy Key 사용이 꺼져 있었다.
- Deploy Key 관리는 저장소 Admin 권한이 필요해서 Write 권한으로는 조회·등록이 모두 불가(404).

**해결**
- 조직 Owner(선웅)가 Organization Settings → Repository → General에서 Deploy keys 허용
- 성민 님이 자기 PC에서 ed25519 키 쌍 생성 → **공개키만** 전달 → 선웅이 `argocd-linkticket-dev`로 **Read-only**(write access 해제) 등록
- 지문(`SHA256:Da4MfRvJ/...`)으로 전달 중 변조 여부 대조 요청
- Deploy Key는 SSH라 Application·AppProject·repository Secret의 repoURL을 `git@github.com:linkticket/linkticket.git`으로 통일

**교훈**
- 개인키는 만든 사람의 PC를 떠나지 않게 한다. 등록자에게는 공개키만 넘긴다.
- 조직 정책을 풀면 조직 전체에 적용된다. GitHub App으로 옮길 때 다시 끈다(GitHub도 Deploy Key 대신 App을 권장).

---

## 17. Terraform 밖에서 만든 시크릿 (AWS 기본 키 암호화) → import로 편입·KMS 전환

**증상**
data 계층에 Argo CD 키 보관 시크릿(`linkticket/dev/argocd-repo`)을 추가하려고 plan까지 했는데, 같은 시각 성민 님이 `linkticket/dev/argocd-repo-key`를 콘솔/CLI로 이미 만들어 값을 넣어 둔 상태였다. 암호화 키는 `None`(AWS 관리형 `aws/secretsmanager`).

**위험**
- 그대로 apply했다면 시크릿이 두 개가 되고, ExternalSecret이 어느 쪽을 보는지 혼란
- 수동 생성 리소스는 암호화 키·설명·태그 변경 이력이 코드에 남지 않고, 다른 시크릿과 기준(데이터 KMS 키)이 다름

**해결**
1. apply 중단, `list-secrets`로 실제 이름·KMS 확인
2. Terraform 리소스 이름을 기존 시크릿(`argocd-repo-key`)에 맞추고, 중복 ExternalSecret 매니페스트는 제거(성민 님 `repository-externalsecret.yaml` 사용)
3. 코드를 main에 먼저 머지 → main에서 `terraform import module.data.aws_secretsmanager_secret.argocd_repo <ARN>`
4. plan: `0 to add, 1 to change(in-place), 0 to destroy` (kms_key_id → 데이터 키, 설명, 태그) 확인 후 apply
5. `describe-secret`로 KMS 키 전환·`AWSCURRENT` 유지 확인, 재plan `No changes`
- 값(secret_version)은 Terraform으로 관리하지 않는다 → 개인키가 tfstate·git에 남지 않음
- Secrets Manager는 KMS 키를 바꾸면 AWSCURRENT·AWSPENDING·AWSPREVIOUS를 새 키로 재암호화하므로 값 재입력 불필요

**교훈**
- 공유 계층(dev/data)에 리소스를 추가하기 전에 **같은 목적의 리소스가 이미 있는지** 확인한다.
- 수동으로 생긴 리소스는 지우고 다시 만들지 말고 import로 가져온다. plan에서 `-/+`(재생성)가 없는지 반드시 본다.
- apply는 코드가 main에 머지된 뒤 main에서 한다(코드와 공용 tfstate 불일치 방지).


## 18. DB 초기화 Job PermissionError (RDS CA 번들)

- 증상: db-bootstrap Job이 `PermissionError: /etc/ssl/rds/global-bundle.pem`으로 실패
- 원인: `ADD`로 받은 CA 번들 디렉터리 권한이 root 전용이라 비root 사용자(10001)가 읽지 못함
- 조치: Dockerfile에서 디렉터리 0755, 파일 0644로 지정하고 빌드 단계에서 `USER 10001`로 읽기 검사 (PR #28)
- 증적: 09_db_bootstrap_fail_ca_permission.txt

## 19. 좌석 조회가 booking이 아니라 main으로 라우팅됨

- 증상: `/api/schedules/1/seats/`가 main의 HTML 404를 반환
- 원인: AWS LBC 규칙 우선순위는 Exact → Prefix(긴 것 먼저) → ImplementationSpecific(매니페스트 순서). main의 Prefix `/`가 booking의 ImplementationSpecific 경로보다 앞에 놓임
- 조치: main 경로를 `/*` ImplementationSpecific으로 바꿔 맨 뒤로 보냄(PR #30), 규칙 순서 단위 테스트 2개 추가
- 확인: ALB 규칙 booking 1~4, main 5 / booking 로그에 해당 요청 200

## 20. 관리 명령(seed_loadtest)이 Redis 연결 실패

- 증상: `Error 111 connecting to 127.0.0.1:6379`
- 원인: main 파드에는 `REDIS_URL`이 없음(SESSION_BACKEND=db라 main은 Redis 미사용). 설정이 없으면 localhost 기본값으로 접속
- 조치: 그 명령이 쓰는 의존성에 접근 가능한 워크로드(booking)에서 실행
- 함께 기록: 롤아웃 중에는 `items[0]`이 종료 중인 파드를 고를 수 있음 → `--sort-by=.metadata.creationTimestamp`로 가장 최근 파드 선택. 파드 안 `/tmp/sessions.json`은 복사 후 즉시 삭제

## 21. 앱 최대 DB 연결 수가 RDS 한도를 넘음

- 증상(예방): HPA 최대치에서 앱 연결 165 > max_connections 152
- 원인: RDS MariaDB 기본값 = 메모리/24MB (MySQL 공식 12MB와 다름) → db.t3.medium 약 152
- 조치: 파라미터 그룹 `max_connections=300`(동적, 재부팅 없음). 앱 계정 `MAX_USER_CONNECTIONS 200`은 유지 → 나머지는 관리·마이그레이션 여유
- 확인: `SHOW VARIABLES LIKE 'max_connections'` → 300. 부하 중 최대 연결 87

## 22. 지속 부하(300rps)에서 502·지연 급증, 노드 확장 실패

- 증상: p95 16.6s, 502 2,133건(2.64%), booking 50개 중 23개 Pending
- 원인
  1. 파드 3개(약 150rps) 한계를 넘은 뒤 대기열 누적 → readiness `/ready` 5초 초과 → ALB 대상 제외 반복 → 남은 파드에 부하 집중
  2. requests 250m 대비 실사용 0.2~0.6 core → HPA가 50개까지 과잉 확장
  3. 계정 On-Demand vCPU 한도 16(VcpuLimitExceeded), Spot 서비스 연결 역할 없음, t3a.micro(파드 4개 한도) 선택
- 조치: booking requests 500m·maxReplicas 16(values-dev), 태환님 Spot 활성화·micro/small 제외·NodePool cpu 32
- 결과: 같은 조건에서 p95 80ms, 오류 0/89,099건, 최대 13파드
- 참고: gunicorn `max_requests=2000`에 의한 worker 교체(`Booting worker`)는 정상 동작이며 502 원인 아님
- 증적: 14~20

## 23. PowerShell 5 사용 시 주의

- `Tee-Object`·`>`는 UTF-16으로 저장 → GitHub에서 바이너리로 표시. `Out-File -Encoding utf8` 또는 저장 후 UTF-8 변환
- 다른 프로그램에 넘기는 인자 안의 `\"`는 깨짐 → here-string(`@' ... '@`)을 표준입력으로 전달 (`kubectl exec -i ... -- python manage.py shell`)
- 새 창은 `C:\Windows\system32`에서 시작하고 변수(`$ALB`), `AWS_PROFILE`/리전도 창마다 따로 → 창을 열면 `cd`와 변수 지정부터

## 24. 스모크 테스트에서 좌석 선점이 403 (CSRF)

- 증상: smoke.js의 main 경로 10개는 통과했는데 `POST /api/seats/<id>/hold/`가 `403 CSRF Failed: CSRF token from the 'X-Csrftoken' HTTP header incorrect`
- 원인: 스크립트가 main 화면(`/login/` 등)을 먼저 열면서 서버가 내려준 `csrftoken` 쿠키가 k6 기본 쿠키 저장소에 저장됐다. 이후 booking 요청에 Cookie 헤더로 csrftoken을 직접 넣자 **csrftoken이 두 개** 전송되었고, Django는 저장소 쪽 값을 읽어 헤더 값과 불일치로 거부했다. 앱 결함이 아니라 테스트 스크립트 문제이며, 오히려 CSRF 보호가 정상 동작함을 보여 준다
- booking_flow.js는 main 화면을 열지 않아 같은 문제가 없었다
- 조치: booking 요청에는 별도의 빈 쿠키 저장소(`new http.CookieJar()`)를 지정해 직접 넣은 세션·CSRF 쿠키만 보내도록 수정
- 결과: 15/15 통과 (`docs/evidence/2026-11-27_eks/21_smoke.txt`)

## 25. PowerShell 파이프로 python에 코드를 넘기면 `U+FEFF` SyntaxError

- 증상: `Get-Content check.py -Raw | kubectl exec -i <pod> -- python manage.py shell` 실행 시 `SyntaxError: invalid non-printable character U+FEFF`
- 원인: PowerShell 5는 외부 프로그램으로 텍스트를 파이프할 때 `$OutputEncoding`에 따라 앞에 BOM을 붙인다. `[Text.Encoding]::UTF8`은 BOM 포함이고, BOM 없는 UTF-8로 바꿔도 같은 오류가 재현됐다
- 조치: 파이프를 쓰지 않는다. 파일을 파드 `/tmp`로 복사하고 python이 BOM을 무시하며 읽게 한다
  ```powershell
  kubectl -n linkticket cp loadtest\consistency_check.py "${BOOK}:/tmp/cc.py"
  kubectl -n linkticket exec $BOOK -- python manage.py shell -c "exec(open('/tmp/cc.py', encoding='utf-8-sig').read())"
  kubectl -n linkticket exec $BOOK -- rm /tmp/cc.py
  ```
- 참고: 짧은 코드는 here-string 파이프(트러블슈팅 23)로도 되지만, 한글 주석이 있는 파일은 위 방식이 안전하다. `sh -c`를 쓰지 않으므로 Falco 쉘 탐지 알림도 생기지 않는다
- 참고: HPA 축소 중에는 가장 최근 파드부터 지워진다. exec 대상은 축소 중이면 가장 오래된 파드를 고른다

## 26. 부하 후 정합성 점검에서 "중복 확정 좌석 51건"이 나옴 (오탐)

- 증상: 확정(CONFIRMED) 예매를 좌석별로 세자 같은 좌석이 두 번 확정된 경우가 51건
- 원인 1: `seed_loadtest --reset-seats`는 좌석을 AVAILABLE로 되돌리고 `active_seat_id`를 비우지만 **이전 회차의 CONFIRMED 예매 행은 지우지 않는다**. 회차마다 같은 좌석이 다시 팔리면서 확정 기록이 누적됐다 (rush 100 + confirm_race 50(같은 좌석 50개 재사용) + 스모크 2(같은 좌석 1개 재사용) = 152, 겹침 51)
- 원인 2: 회차를 시간 간격(120초)으로 나누려 했으나 rush와 confirm_race가 약 108초 간격으로 실행돼 같은 회차로 묶였다
- 원인 3: 멱등성 키로 회차를 나누려 했으나 booking_flow.js의 `RUN_ID = Date.now()`가 init 코드라 **VU마다 다르게** 계산되어 한 실행이 수십 개 ID로 쪼개졌다(59개). 이대로면 같은 실행 안의 서로 다른 VU가 같은 좌석을 확정해도 잡지 못한다
- 조치
  - 점검 스크립트: 멱등성 키의 실행 시각을 10초 간격으로 묶어 회차를 구분 → 4회차 [100, 50, 1, 1], **같은 회차 안 중복 확정 0**, 잔류 선점 키 0 (`29_consistency_after_load.txt`)
  - booking_flow.js: 실행 ID를 `setup()`에서 한 번만 만들어 모든 VU에 전달
- 교훈: 테스트 데이터를 재사용하는 환경에서 "누적 데이터 기준" 검사는 오탐을 낸다. 판정 단위(회차)를 데이터에 명시적으로 남겨야 한다

## 27. 클러스터 재구축 후 kubectl이 `no such host`

- 증상: 모든 kubectl 명령이 `dial tcp: lookup 6134...gr7.ap-northeast-2.eks.amazonaws.com: no such host`로 실패, `$ALB`가 비어 curl 결과가 `000`
- 원인: EKS를 destroy 후 다시 만들면 API 서버 주소가 새로 발급된다. 내 PC의 `~/.kube/config`는 지난 클러스터 주소를 그대로 가리키고 있었다
- 조치: `aws eks update-kubeconfig --name linkticket-dev-eks --region ap-northeast-2` 후 `kubectl get nodes`로 확인
- 참고: 주소 문제 해결 후 `Unauthorized`가 나오면 새 클러스터에 내 IAM 사용자의 Access Entry가 없는 것 → 인프라 담당에게 등록 요청
- 교훈: 재구축한 날은 작업 전에 kubeconfig 갱신부터 한다

## 28. 재구축 후 main 롤링 업데이트가 Pending에서 멈춤 (앱용 NodePool 누락)

- 증상: EFS 전환으로 main을 sync하자 새 main 파드가 Pending. 기존 main 2개는 Running이라 서비스 영향은 없음(`maxUnavailable: 0`)
- 원인
  1. 관리형 노드 t3.medium 2대가 파드 수 한도에 도달(`Too many pods`). t3.medium은 ENI 제약으로 노드당 파드 약 17개이고, 재구축 후 Argo CD·ESO·EFS CSI 등 시스템 파드가 모두 이 2대에 올라감
  2. Karpenter NodePool이 `monitoring` 하나뿐이고 `dedicated=monitoring:NoSchedule` taint가 있어 main이 갈 수 있는 노드를 만들지 않음(NodeClaim 0개)
  3. 11/26~27에 쓰던 앱용 NodePool이 IaC에 없어서 재구축 때 빠짐
- 조치: 태환님이 앱용 default NodePool·EC2NodeClass 복구(Spot/On-Demand, nano·micro·small 제외, cpu 32) → 새 Spot 노드 생성 후 롤링 완료. 다음 재구축 때도 빠지지 않게 `platform/karpenter-app-nodepool.yaml`로 커밋
- 확인: main 2개 Running, 서로 다른 노드. main `DoNotSchedule`은 `nodeTaintsPolicy: Honor`라 taint 노드를 분산 계산에서 제외하므로 이번 문제와 무관
- 후속: 새 Spot 노드가 t2.medium(구세대 버스터블, CPU 크레딧 소진 시 성능 저하)으로 선택됨 → 부하 실증 전 NodePool에서 t2 제외 검토
- 교훈: 클러스터에 손으로 만든 리소스(NodePool, argocd-cm 패치 등)는 destroy와 함께 사라진다. 재구축 대상은 모두 IaC·GitOps에 둔다(29와 같은 원인)

## 29. 재구축 후 Argo CD 조회 전용 계정(sunwoong)이 사라짐

- 증상: 11/27에 만든 `sunwoong` 계정으로 로그인 불가
- 원인: 계정을 `argocd-cm`·`argocd-rbac-cm` 직접 패치로 만들었기 때문에, Argo CD를 다시 설치하자 기본값으로 돌아감
- 조치: 성민님이 argo-cd Helm values(`configs.cm`, `configs.rbac`)에 계정·정책 반영 후 재설치. RBAC 검증 6개 PASS(조회·로그 허용, sync·update·delete·다른 앱 차단). 비밀번호는 본인이 직접 설정
- 남은 일: Argo CD Helm values를 저장소에 커밋(비밀번호·토큰 제외)해야 다음 재구축에도 유지됨

## 30. PITR 표식 계정 생성 실패 (`Member.is_active`)

- 증상: `AttributeError: property 'is_active' of 'Member' object has no setter`
- 원인: 회원 모델 `accounts.Member`는 Django 기본 User가 아니다. `is_active`는 실제 컬럼이 아니라 `member_status`에서 계산되는 읽기 전용 속성
- 조치: 필수 필드만 채우고 로그인 불가 비밀번호로 생성
  ```powershell
  kubectl -n linkticket exec deploy/linkticket-main -- env METRICS_ENABLED=False PROMETHEUS_MULTIPROC_DIR= python manage.py shell -c "from django.contrib.auth import get_user_model as U; u=U()(username='$MARK', email='$MARK@example.invalid', first_name='pitr'); u.set_unusable_password(); u.save()"
  ```
- 확인 방법: 모델 필드는 `M._meta.concrete_fields`로 먼저 조회한다(필수: username·email·first_name·password, 기본값: role·member_status·date_joined)
- 참고: `.invalid`는 실제로 존재할 수 없는 예약 도메인이라 메일이 발송될 일이 없다. 테스트 후 표식은 삭제(회원 수 3001로 원복)

## 31. PowerShell 5 사용 시 주의 (23 보충)

- **변수 이름은 대소문자를 구분하지 않는다.** `$ev = aws rds describe-events ...`가 증적 폴더 경로 `$EV`를 덮어써 `Out-File : 드라이브를 찾을 수 없습니다. 이름이 '2026-11-30T08'인 드라이브가 없습니다`가 남. 반대로 `$EV`를 다시 지정하자 이벤트 내용이 경로로 바뀜 → 서로 다른 이름(`$events`)을 쓴다
- **콘솔 빠른 편집 모드**: 창 안을 클릭하면 실행 중인 명령이 일시정지된다(PITR 대기 루프 출력이 16:51 → 17:03으로 건너뜀). `Esc`나 오른쪽 클릭으로 해제
- **`Tee-Object`는 UTF-16으로 저장**: 중간에 `Out-File -Encoding utf8 -Append`를 섞으면 한 파일에 인코딩이 섞여 깨진다 → 결과를 변수에 모아 마지막에 here-string으로 `Out-File -Encoding utf8` 한 번만 쓴다

## 32. 세션 파일이 `.gitignore` 밖(레포 루트)에 생성됨

- 증상: 스모크 준비 중 `kubectl cp ... loadtest\out\sessions.json` 후 k6가 `cd loadtest\k6` 실패. 레포 루트에 `loadtest/out/sessions.json`(로그인 세션 3000개)이 만들어져 있었음
- 원인: 직전에 `git pull`을 하려고 레포 루트로 이동한 창에서, `linkticket-app-eks` 기준 상대 경로 명령을 그대로 실행. 루트에는 `loadtest/out/` 무시 규칙이 없어(`linkticket-app-eks/.gitignore`에만 있음) 커밋될 수 있는 위치였음
- 조치: 루트의 `loadtest` 폴더 삭제 후 `git status`로 확인, `linkticket-app-eks`에서 다시 실행
- 예방: 세션 파일을 다루는 명령은 `cd C:\...\git\linkticket-app-eks`처럼 절대 경로로 이동한 뒤 실행하고, 하위 폴더 이동은 `Push-Location`/`Pop-Location`으로 감싼다. 증적 경로(`$EV`)도 절대 경로로 지정
- 함께 기록: PR 머지 후 로컬 `main`에서 `git pull`을 하지 않으면 머지된 증적 폴더가 없어 `Out-File : 경로의 일부를 찾을 수 없습니다`가 난다 → 머지 후에는 항상 `git switch main; git pull`

## 33. 스모크를 연속으로 돌리면 두 번째부터 실패 (10/11)

- 증상: 첫 스모크 15/15 직후 다시 실행하자 `checks_succeeded 90.90% 10 out of 11`. 검사 수가 15 → 11로 줄어듦. 5xx는 0
- 원인: 스모크는 마지막 좌석을 실제로 선점·예매·결제까지 한다. 두 번째 실행에서는 그 좌석이 이미 팔려 선점이 실패하고, 뒤따르는 예매·내 예매·상세·결제 검사 4개는 실행되지 않음. 앱 결함이 아니라 테스트 데이터 문제
- 조치: 스모크 전마다 `seed_loadtest --reset-seats`로 좌석을 초기화하고 세션 파일을 다시 받는다(연속 실행 시 `1..3 | ForEach-Object { 초기화; 스모크 }`)

## 34. WAF COUNT 매칭 오탐 검증 시 주의 (로깅 필터·조회 쿼리)

- 증상 1: 11:51 스모크 구간을 Logs Insights로 조회하자 `recordsScanned 0`. 이후 13:47 재시험도 0건
- 원인 1: WAF 로깅이 13:05에 켜졌고, 필터가 **BLOCK만 KEEP**(COUNT·ALLOW DROP)이라 정상 요청과 COUNT 매칭이 로그에 남지 않음. Sampled Requests는 일부만 보여 주고 `CountedRequests` 지표는 매칭이 있을 때만 생겨 "오탐 0건"을 확정할 수 없음
- 조치 1: 테스트 시간에만 필터를 BLOCK·ALLOW·COUNT KEEP으로 바꾸고 종료 후 복구. `put-logging-configuration`은 설정 전체를 덮어쓰므로 현재 설정을 받아 **필터만 바꿔서** 적용(마스킹 `RedactedFields`·로그 그룹 유지), 백업 파일로 복구
- 증상 2: 필터 변경 직후 테스트했는데 약 1,215건 중 664건만 기록됨
- 원인 2: 로깅 필터 변경이 반영되기까지 1~2분 걸림 → 테스트 앞부분은 로그가 생성되지 않음(기다려도 늘지 않음)
- 조치 2: 필터 변경 후 **2분 대기** 후 테스트 시작
- 증상 3: 규칙 이름 정규식(`@message like /...KnownBadInputs.../`)이 거의 모든 요청(663건)에 매칭
- 원인 3: WAF 로그의 `ruleGroupList`에는 매칭 여부와 관계없이 평가한 규칙 그룹 이름이 모든 요청에 기록됨
- 조치 3: COUNT 매칭은 `filter ispresent(nonTerminatingMatchingRules.0.ruleId)`로 찾는다(관리형 규칙 그룹을 Count로 덮어쓴 경우 그룹 이름이 여기에 기록됨). 쿼리가 실제로 매칭을 잡는지 확인하려고 **양성 대조 요청 1건**(`?q=1' OR '1'='1`)을 같은 구간에 넣는다
- 결과: 정상 요청 663건 중 COUNT 매칭 0건, 양성 대조만 SQLiRuleSet에 탐지 (`docs/evidence/2026-12-01_eks/44_waf_countlog_query.txt`)

## 35. 격리 라벨을 붙인 booking 파드가 DB·DNS에 계속 접근함 (VPC CNI 정책 에이전트 식별자)

**증상**
- Talon이 `app=quarantined`, `security.linkticket.io/quarantine=true`를 붙인 뒤 PolicyEndpoint는 정상이었다(격리 파드 IP는 `default-deny-all`, `quarantine-deny-all`에만 포함).
- 그런데 격리 파드에서 DB 3306 연결과 DNS 53 응답이 됐다. 파드 간 8000 차단은 상대편(main) 정책 덕분이었다.
- 같은 노드의 동일 RS 정상 파드를 옮기자 일시적으로 차단됐다(12/02 16:13).
- 하지만 다음 날 05:56 KST 에이전트 리컨실 이후 다시 열렸다(12/03).

**원인**
- aws-network-policy-agent(v1.4.0, vpc-cni v1.22.4)는 파드 라벨이 아니라 **파드 이름 접두사**(`linkticket-booking-68bb4fb575@linkticket`)를 식별자로 쓰고, 그 식별자 단위로 eBPF 맵을 만든다.
- 격리 파드는 RS가 놓아줘서 `ownerReferences`가 비어 있었다. 그런데도 같은 식별자가 붙었다.
- NetworkPolicy는 합집합(additive)이다. 리컨실 때 같은 식별자로 매칭되는 PolicyEndpoint(정상 booking 허용 규칙)가 다시 합산돼 egress 맵에 재주입됐다. 덤프에서 허용 엔트리 11개를 확인했다.
- 업그레이드로 해결되지 않는 구조적 특성이다.

**조치 (SOAR 표준)**
- 기본: 증거 수집(S3 `linkticket-security-evidence-*`) → 격리 파드 삭제 → Deployment가 정상 파드로 교체
- 포렌식 보존이 필요할 때: RS 이름 접두사를 쓰지 않는 **다른 이름**의 독립 파드로 분리하고, ownerReferences도 없앤다. 차단은 주기적으로 재검증한다.
- 라벨만 바꾸는 격리, cordon + 동일 RS 파드 이전은 영구 차단이 되지 않으니 쓰지 않는다.

**검증 방법**
- 정상 파드를 대조군으로 두고, 격리 파드에서 DB IP:3306과 DNS를 `python -c`로 확인한다(셸 없이, IP는 기록하지 않음).
- 대조군 없이 원래 막혀 있던 경로만 테스트하면 격리 효과가 증명되지 않는다.

**증적:** `2026-12-02_eks/47_*`, `2026-12-03_eks/52_quarantine_nextday.txt`, `53_*`(태환)

## 36. EKS 파드에서 시드 실행 실패, k6 결과 한글 깨짐 (12/03 마이크로캐시 스모크)

- 증상 1: `seed_loadtest --reset-seats`를 `--output` 없이 실행하자 `OSError: [Errno 30] Read-only file system: 'loadtest/out'`. 좌석 초기화(`reset: seats AVAILABLE`)는 그 전에 끝남
- 원인 1: 앱 컨테이너는 루트 파일시스템이 읽기 전용이라 기본 출력 경로(`loadtest/out/sessions.json`)에 쓸 수 없음. 보안 설정이 의도대로 동작한 것
- 조치 1: EKS에서는 항상 `--output /tmp/sessions.json`으로 실행하고, 가장 최근 booking 파드에서 `kubectl cp`로 `linkticket-app-eks\loadtest\out`에 받은 뒤 파드 안 파일은 즉시 삭제(`python -c "import os; os.remove(...)"`, 셸 미사용)
- 증상 2: k6 결과를 `Out-File`로 저장하자 검사 이름의 한글이 깨짐(`??POST 醫뚯꽍 ...`)
- 원인 2: k6는 UTF-8로 출력하는데 PowerShell 5 콘솔이 CP949로 받음
- 조치 2: 실행 전 `[Console]::OutputEncoding = [Text.Encoding]::UTF8`, k6는 `--no-color`로 실행(색상 제어 문자 제거)
- 참고: 스모크의 `http_req_failed 1/15`는 틀린 비밀번호 로그인(4xx 기대) 요청이라 정상. 판정은 `checks_succeeded 15/15`와 `server_error_5xx 0`으로 함