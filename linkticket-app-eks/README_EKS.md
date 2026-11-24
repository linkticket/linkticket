# LINKTICKET 3차 앱 (EKS 전환본) - 담당: 선웅

2차(EC2) Django 코드를 EKS 컨테이너용으로 수정한 버전이다. 같은 이미지를 `LINKTICKET_ROLE`로
**main-service / booking-service 두 Deployment**로 띄운다.

## 1. 로컬에서 실행 (AWS 불필요)
```bash
cp deploy/local/app.env.example deploy/local/app.env
docker compose -f docker-compose.local.yml up -d mariadb redis
docker compose -f docker-compose.local.yml run --rm --build migrate
docker compose -f docker-compose.local.yml up -d --build
```
| 주소 | 역할 |
|---|---|
| http://localhost:8080 | nginx(ALB 역할) - 경로별로 main/booking 분기. **평소에는 여기로 접속** |
| http://localhost:8001 | main 직접 |
| http://localhost:8002 | booking 직접 |
| http://localhost:8080/ready | 헬스체크 (DB, booking이면 Redis까지) |

## 2. 테스트
```bash
pip install -r requirements-dev.txt
python manage.py test --settings=config.settings_schema_tests              # 전체 (79개)
python manage.py test common.test_eks_readiness --settings=config.settings_schema_tests  # 3차 신규 25개
```
전체 79개 중 NFT 관련 6개는 **2차 원본에서부터 실패하던 테스트**다(3차 변경과 무관).

### 동일 좌석 100건 동시 요청 (계획서 6.2절)
```bash
# 1) 레이트리밋 완화: deploy/local/app.env 에서 HOLD_RATE_LIMIT_MAX_ATTEMPTS=100000 후 booking 재시작
docker compose -f docker-compose.local.yml up -d booking
# 2) 테스트 회원 100명 + 세션 발급 + 좌석 초기화
docker compose -f docker-compose.local.yml run --rm main \
  python manage.py seed_loadtest --members 100 --seats 100 --reset-seats --output loadtest/out/sessions.json
# 3) k6 실행 → thresholds 3개 모두 ✓ 이면 "성공 1 · 409 99 · 5xx 0" 달성
k6 run -e BASE_URL=http://localhost:8080 loadtest/k6/seat_hold_race.js
```
`loadtest/out/sessions.json`에는 유효한 세션 ID가 들어 있으므로 커밋하지 않는다(.dockerignore·.gitignore 대상).

## 3. 2차 대비 변경 내역
| 구분 | 파일 | 내용 |
|---|---|---|
| 설정 | `config/settings_eks.py` (신규) | DB TLS(RDS CA), `rediss://`, WhiteNoise, 세션 토글, 역할별 URLConf, 빌드 단계 분기 |
| 헬스체크 | `common/health.py` (신규) | `/health`(liveness), `/ready`(DB + booking은 Redis). SSL 리다이렉트·ALLOWED_HOSTS보다 먼저 응답 |
| 라우팅 | `config/url_split.py`, `urls_main.py`, `urls_booking.py` (신규) | booking API 목록 한 곳에서 관리, main/booking이 각자 경로만 처리 |
| 클라이언트 IP | `common/client_ip.py` (신규) | ALB 뒤 `X-Forwarded-For` 오른쪽 값 사용 (2차는 `REMOTE_ADDR`=ALB IP로 전원 같은 IP 취급) |
| 좌석 선점 | `catalog/services.py` | 해제·레이트리밋을 Lua로 원자화, `try_acquire_seat_hold` 분리 |
| 좌석 선점 API | `catalog/views.py` | 로그인 필수(2차는 비로그인 시 500), 없는 좌석 404 |
| 예매 | `reservations/*` | `Idempotency-Key` 헤더로 중복 생성 방지, 취소 시 확정 좌석 해제 |
| 결제 | `payments/*` | 예매 행 잠금 → 중복 결제 시 기존 결제 반환(200), 취소된 예매 결제 거부, `active_seat_id` UNIQUE로 이중 확정 DB 차단 |
| 스키마 | `*/migrations/0001_initial.py` | **기준선 재생성** (아래 참고) |
| Redis 클라이언트 | `common/redis_client.py` | 타임아웃, 자동 재시도 끔 |
| 임계치 | `common/redis_keys.py` | 선점 TTL·레이트리밋을 환경 변수로 덮어쓰기 가능 |
| 컨테이너 | `Dockerfile`, `.dockerignore`, `deploy/gunicorn.eks.conf.py` | 멀티스테이지, slim, Non-root(10001), RDS CA 포함, keepalive 75s(ALB 502 방지) |
| 로컬 | `docker-compose.local.yml`, `deploy/local/*` | MariaDB 10.11 + Redis + main + booking + nginx(ALB 흉내) |
| 부하 | `catalog/management/commands/seed_loadtest.py`, `loadtest/k6/seat_hold_race.js` | 테스트 데이터·세션 발급, 100건 동시 요청 |
| DB 초기화 | `catalog/management/commands/bootstrap_db.py` | 마스터로 ticket_app(DML 전용) 생성/갱신 → migrate (로컬 compose `migrate` 서비스와 EKS Job 공통) |
| 메트릭 | `common/metrics.py`, `deploy/gunicorn.eks.conf.py` | 9102 멀티프로세스 수집, 좌석 선점·예매·결제 결과 카운터, django-prometheus |
| 배포 | `helm/linkticket/` | Deployment·Service·HPA·PDB·ExternalSecret·Job·ServiceMonitor·Ingress |

### 마이그레이션 기준선을 다시 만든 이유
2차 마이그레이션 파일은 현재 모델과 크게 달랐다(`makemigrations --check` 결과 accounts·catalog·events 등 6개 앱 불일치).
2차는 온프레미스 DB를 덤프로 옮겼기 때문에 마이그레이션을 실제로 쓰지 않았던 것으로 보인다.
3차 RDS는 **빈 DB에서 시작**하므로, 현재 모델 기준으로 앱별 `0001_initial`을 새로 만들었다.
(2차 DB 데이터를 그대로 옮겨야 한다면 이 방식은 맞지 않으니 팀과 확인할 것)

## 4. 환경 변수 (EKS에서 주입할 값)
| 변수 | main | booking | 출처 |
|---|---|---|---|
| `LINKTICKET_ROLE` | `main` | `booking` | Helm values |
| `DJANGO_SECRET_KEY` | ✓ | ✓ | Secrets Manager `linkticket/dev/django` |
| `DB_HOST` `DB_PORT` `DB_NAME` `DB_USER` `DB_PASSWORD` | ✓ | ✓ | `linkticket/dev/db-app` (ticket_app 계정) |
| `REDIS_URL` | (세션=redis일 때만) | ✓ | `linkticket/dev/redis` |
| `DJANGO_ALLOWED_HOSTS` `CSRF_TRUSTED_ORIGINS` | ✓ | ✓ | Helm values (도메인) |
| `SESSION_BACKEND` | `db` | `db` | Helm values (팀 합의) |
| `GUNICORN_WORKERS` | 3 | 3 | Helm values (파드당 DB 연결 수) |
| `NUM_PROXIES` | 1 | 1 | 이미지 기본값 |
| `DB_SSL_CA` | 이미지 기본값 | 이미지 기본값 | `/etc/ssl/rds/global-bundle.pem` |

마이그레이션은 DB 초기화 Job(`python manage.py bootstrap_db`)이 마스터 시크릿(`rds_master_secret_arn`)으로 실행한다.
같은 Job이 `ticket_app` 계정을 DML 전용·`REQUIRE SSL`·접속 상한 200으로 만들고 갱신한다(`sql/create_app_user.sql` 수작업 대체).

## 4-1. 메트릭 (수빈 님 설정값 반영)
- 파드 **9102/TCP `/metrics`** (gunicorn master가 worker 값을 합산해 노출, 앱 포트 8000에는 `/metrics` 없음 → ALB로 외부 노출 안 됨)
- 인증 없음, NetworkPolicy로 monitoring 네임스페이스만 허용
- 비즈니스 메트릭: `linkticket_seat_hold_total{result}` 등 (`common/metrics.py`)
- Helm Chart의 ServiceMonitor: `monitoring` 네임스페이스, `release: kube-prometheus-stack`

## 4-2. Helm Chart
`helm/linkticket/README.md` 참고 (Argo CD sync wave: ExternalSecret → DB 초기화 Job → 앱 → Ingress·ServiceMonitor)

## 5. 팀 합의 결과 (11/24)
| # | 항목 | 결정 | 코드 반영 |
|---|---|---|---|
| 1 | 세션 저장소 | **DB 저장** | `SESSION_BACKEND=db` (기본값·values-dev 고정). main 파드는 Redis를 쓰지 않음 → 6.3절 2번 성립 |
| 2 | ALB 경로 | **현재 코드의 실제 API 경로** 사용, `/api/booking/*` 폐기 | 아래 5-1 |
| 3 | 미디어 업로드 | 동작 확인 후 **EFS** 전환 예정(변경 가능) | 지금은 `media.type: emptyDir`. 전환 시 5-2 |
| 4 | 정합성 시연 | **REST API + k6** | `loadtest/k6/seat_hold_race.js`, `seed_loadtest` |
| 5 | 2차 데이터 이관 | 당장 불필요(변경 가능) | 빈 RDS + 새 마이그레이션 기준선 |

### 5-1. ALB 경로 (합의 2번)
booking으로 보내는 API는 `config/url_split.py`의 `BOOKING_ROUTE_NAMES` **한 곳**에서 정한다.
| 경로 | 서비스 | 비고 |
|---|---|---|
| `/api/schedules/*/seats/` | booking | 좌석 현황 (ALB `ImplementationSpecific` 와일드카드) |
| `/api/seats/*` | booking | 좌석 선점·해제 |
| `/api/reservations*` | booking | 예매 생성·조회·취소 |
| `/api/payments*` | booking | 결제·환불 |
| 그 외 전부 (`/`, `/booking/`, `/media/`, `/api/admin/reservations/`, `/api/staff/...` 등) | main | |

- main은 `config/urls_main.py`(booking API 제외), booking은 `config/urls_booking.py`(booking API만)를 쓴다.
  ALB가 잘못 보내도 404가 나고, main이 Redis에 접근하려다 500이 나는 일이 없다.
- Django 라우트 · Helm `ingress.bookingPaths` · 로컬 `deploy/local/nginx.conf` 세 곳이 어긋나면
  `common.test_eks_readiness.RoutingConsistencyTests`가 실패한다. 경로를 바꿀 때는 세 곳을 같이 고친다.
- 프론트엔드 수정 없음 (기존 API 경로 그대로)

### 5-2. EFS 전환 시 할 일 (합의 3번, 나중에)
| 담당 | 작업 |
|---|---|
| 태환 | EFS 파일시스템 + EKS 서브넷 마운트 타깃, SG 2049 ← EKS 서브넷 CIDR, EFS CSI Driver 애드온(IRSA 포함), StorageClass(RWX) |
| 태환·수빈 | NetworkPolicy: main → EFS 2049 egress |
| 선웅 | PVC `linkticket-media` 추가, `values-dev.yaml`의 `media.type: pvc` |
지금(emptyDir)은 업로드 이미지가 업로드를 받은 main 파드에만 저장되고 재시작 시 사라진다.

### 5-3. 첫 배포(도메인·인증서 전) 설정
`helm/linkticket/values-dev.yaml`은 **ALB 기본 주소 + HTTP** 기준으로 맞춰 두었다
(`DJANGO_ALLOWED_HOSTS=.ap-northeast-2.elb.amazonaws.com`, `SECURE_SSL_REDIRECT=False`).
도메인·인증서가 붙으면 파일 안의 "2단계" 주석대로 바꾼다.
