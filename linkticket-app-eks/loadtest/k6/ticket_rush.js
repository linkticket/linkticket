// 티켓 오픈 러시 시나리오: "좌석 수보다 훨씬 많은 사용자가 오픈 직후 몰린다"
//
// seat_hold_race.js(좌석 1개 × 100명, 정합성 증명)와 목적이 다르다.
// 이 스크립트는 N명이 S석을 두고 경쟁할 때
//   1) 팔린 좌석 수가 좌석 수를 넘지 않는지(초과 판매 0)
//   2) 지연시간·에러율이 계획서 목표(p95 ≤ 500ms, p99 ≤ 1s, 에러 < 1%)를 지키는지
//   3) booking HPA가 따라오는지
// 를 본다.
//
// 준비
//   1) seed: python manage.py seed_loadtest --members 3000 --seats 500 --reset-seats --output /tmp/sessions.json
//      (회원 수 = 동시 사용자 수. 좌석은 회원보다 적게 둬야 "경쟁"이 생긴다)
//   2) booking 의 HOLD_RATE_LIMIT_MAX_ATTEMPTS 를 크게(예: 100000) — 출발지 IP가 하나라서
//   3) WAF IP rate 규칙을 테스트 시간 동안 제외(성민)
// 실행
//   k6 run -e BASE_URL=http://<ALB> -e SESSIONS=../out/sessions.json -e USERS=1000 -e ARRIVAL_SECONDS=10 ticket_rush.js
//   USERS: 이번 단계 사용자 수(sessions 수 이하), ARRIVAL_SECONDS: 사용자가 몰려드는 시간(작을수록 스파이크)
//   MAX_TRIES: 한 사용자가 409를 받고 다른 좌석을 다시 시도하는 횟수(기본 3)
import http from 'k6/http';
import { check, sleep } from 'k6';
import { Counter, Trend } from 'k6/metrics';
import { SharedArray } from 'k6/data';
import exec from 'k6/execution';

const BASE_URL = (__ENV.BASE_URL || 'http://localhost:8080').replace(/\/$/, '');
const SESSIONS_PATH = __ENV.SESSIONS || '../out/sessions.json';

// SharedArray: 파일을 한 번만 읽어 모든 VU가 공유한다.
// 일반 open()은 VU마다 복사본을 만들어, 수천 VU에서 k6 프로세스 메모리가 GB 단위로 불어난다.
const sessions = new SharedArray('sessions', () => JSON.parse(open(SESSIONS_PATH)).sessions);
const meta = JSON.parse(open(SESSIONS_PATH)); // init 단계에서 1회만 사용
const SCHEDULE_ID = meta.schedule_id;
const SEAT_IDS = meta.seat_ids;
const SEAT_COUNT = SEAT_IDS.length;

const USERS = Math.min(Number(__ENV.USERS || 1000), sessions.length);
const ARRIVAL_SECONDS = Number(__ENV.ARRIVAL_SECONDS || 10);
const MAX_TRIES = Number(__ENV.MAX_TRIES || 3);

const holdSuccess = new Counter('hold_success');
const holdConflict = new Counter('hold_conflict');
const holdRateLimited = new Counter('hold_rate_limited');
const serverError = new Counter('server_error_5xx');
const usersGaveUp = new Counter('users_gave_up');
const timeToSeat = new Trend('time_to_seat_ms', true);

// 409(이미 선점됨)는 정상 응답으로 본다 → http_req_failed 에서 제외
http.setResponseCallback(http.expectedStatuses(200, 409));

export const options = {
  scenarios: {
    ticket_open: {
      executor: 'per-vu-iterations',
      vus: USERS,
      iterations: 1,
      maxDuration: '5m',
    },
  },
  summaryTrendStats: ['avg', 'p(50)', 'p(95)', 'p(99)', 'max'],
  thresholds: {
    // 초과 판매 0: 선점 성공 수는 좌석 수를 넘을 수 없다
    hold_success: [`count<=${SEAT_COUNT}`],
    // 계획서 6.2 성능 목표 (스파이크 구간)
    'http_req_duration{name:seat_hold}': ['p(95)<500', 'p(99)<1000'],
    http_req_failed: ['rate<0.01'],
    // 429가 섞이면 앱 제한에 걸린 것이라 측정이 무의미
    hold_rate_limited: ['count==0'],
  },
};

function csrfToken() {
  const chars = 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789';
  let token = '';
  for (let i = 0; i < 32; i++) token += chars[Math.floor(Math.random() * chars.length)];
  return token;
}

function headersFor(session) {
  const csrf = csrfToken();
  return {
    Cookie: `sessionid=${session.sessionid}; csrftoken=${csrf}`,
    'X-CSRFToken': csrf,
    Referer: `${BASE_URL}/`,
    Origin: BASE_URL,
  };
}

export default function () {
  const session = sessions[exec.vu.idInTest - 1];
  const headers = headersFor(session);

  // 오픈 직후 ARRIVAL_SECONDS 동안 사용자가 고르게 도착
  sleep(Math.random() * ARRIVAL_SECONDS);
  const start = Date.now();

  // 1) 좌석 배치도 조회 (booking 경로)
  const list = http.get(`${BASE_URL}/api/schedules/${SCHEDULE_ID}/seats/`, {
    headers, tags: { name: 'seat_list' },
  });
  if (list.status >= 500) serverError.add(1);

  // 2) 좌석 선점: 409면 다른 좌석으로 MAX_TRIES 번까지 재시도
  for (let attempt = 0; attempt < MAX_TRIES; attempt++) {
    const seatId = SEAT_IDS[Math.floor(Math.random() * SEAT_COUNT)];
    const res = http.post(`${BASE_URL}/api/seats/${seatId}/hold/`, null, {
      headers, tags: { name: 'seat_hold' },
    });
    check(res, { 'hold 200 or 409': (r) => r.status === 200 || r.status === 409 });

    if (res.status >= 500) serverError.add(1);
    if (res.status === 429) { holdRateLimited.add(1); return; }
    if (res.status === 200) {
      holdSuccess.add(1);
      timeToSeat.add(Date.now() - start);
      return;
    }
    if (res.status === 409) holdConflict.add(1);
    sleep(0.2 + Math.random() * 0.3); // 사람이 다른 좌석을 다시 누르는 간격
  }
  usersGaveUp.add(1);
}
