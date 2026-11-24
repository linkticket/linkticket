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
