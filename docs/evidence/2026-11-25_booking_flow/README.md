# 예매 전체 흐름 정합성 증적 (2026-11-25)

- 담당: 선웅 (계획서 6.1 P0 "예매 정합성 로직: DB 트랜잭션·확정 좌석 UNIQUE·멱등성 키·Redis 락 TTL·소유자 검증")
- 환경: 로컬 docker compose (MariaDB 10.11, Redis 7.2, main·booking 분리, nginx)
- 스크립트: `linkticket-app-eks/loadtest/k6/booking_flow.js`
- 원본: `raw/`

## 결론

오전 테스트(`seat_hold_race.js`·`ticket_rush.js`)는 **선점 단계**만 증명했다. 이번 테스트로 그 뒤의 방어선 세 가지를 부하 상황에서 증명했다.

| 방어선 | 상황 | 결과 |
|---|---|---|
| 예매 멱등성 키 (`Idempotency-Key`, UNIQUE(member, key)) | 284명이 각자 같은 키로 예매를 **동시에 2번** 전송 | 284건 모두 201 + 200, 같은 예매 ID. **중복 예매 0** |
| 결제 중복 방지 (예매 행 잠금 + CONFIRMED 재요청 시 기존 결제 반환) | 284명이 같은 예매에 결제를 **동시에 2번** 전송 | 284건 모두 201 + 200, 같은 결제 ID. **이중 결제 0** |
| 확정 좌석 UNIQUE (`active_seat_id`) | 선점 만료로 같은 좌석에 PENDING 예매 2건 → **동시 결제** (50쌍) | 50쌍 모두 **1건 확정(201) + 1건 거절(409)** |
| DB 교차 확인 | 최근 15분 CONFIRMED 예매·PAID 결제 | 같은 좌석 확정 중복 0행, 같은 예매 결제 중복 0행 |

5xx 0건, 요청 실패율 0%.

## 1. rush: 선점 → 예매(더블클릭) → 결제(더블클릭)

| 지표 | 값 |
|---|---|
| 사용자 / 좌석 | 300명 / 500석 (seed가 기존 좌석을 유지해 500석) |
| 결제까지 완료 | 284명 (나머지 16명은 선점 3회 모두 경합 패배로 정상 종료) |
| 예매 더블클릭 재생 성공 / 중복 | 284 / **0** |
| 결제 더블클릭 재생 성공 / 중복 | 284 / **0** |
| p95 / p99 | 592ms / 618ms (동시 요청 2건씩, 로컬 워커 2개) |

## 2. confirm_race: Redis 선점이 뚫린 상황에서 DB가 최종 방어

정상 흐름에서는 Redis 선점(SET NX)이 같은 좌석의 두 번째 예매를 막는다. 이 시나리오는 선점 TTL을 5초로 줄여 **선점이 만료된 뒤 다른 사용자가 같은 좌석을 잡는 상황**을 일부러 만들었다.

| 시각 | A | B |
|---|---|---|
| 0초 | 좌석 X 선점 → 예매(PENDING) | 대기 |
| 5초 | 선점 만료 | |
| 7초 | | 좌석 X 선점 → 예매(PENDING) |
| 10초 | 결제 | 결제 (동시) |

결과: 50쌍 모두 한 명만 201, 다른 한 명은 409(`SEAT_ALREADY_RESERVED`). 결제 트랜잭션에서 좌석 행 잠금(`select_for_update`)이 먼저 직렬화하고, `active_seat_id` UNIQUE가 최종 방어선으로 남아 있다.

## 3. 재현 방법

```powershell
# rush
docker compose -f docker-compose.local.yml run --rm main python manage.py seed_loadtest --members 300 --seats 100 --reset-seats --output loadtest/out/sessions.json
k6 run -e BASE_URL=http://localhost:8080 -e SESSIONS=../out/sessions.json -e USERS=300 booking_flow.js
# confirm_race: deploy/local/app.env 에 SEAT_HOLD_TTL_SECONDS=5 추가 → docker compose up -d booking
k6 run -e BASE_URL=http://localhost:8080 -e SESSIONS=../out/sessions.json -e SCENARIO=confirm_race -e PAIRS=50 -e HOLD_TTL=5 booking_flow.js
# 끝나면 SEAT_HOLD_TTL_SECONDS 줄 삭제 → docker compose up -d booking
```

## 4. EKS에서 할 것

- 같은 두 시나리오를 ALB 대상으로 실행 (confirm_race는 booking에 `SEAT_HOLD_TTL_SECONDS: "5"`를 잠깐 넣고 되돌린다)
- 결제 확정 지표 `linkticket_payment_confirm{result}`에서 `paid`·`seat_conflict`·`idempotent_replay` 수가 k6 결과와 같은지 Grafana로 확인
