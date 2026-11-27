// 예매 전체 흐름 정합성: 좌석 선점 → 예매 생성 → 결제 확정
//
// seat_hold_race.js·ticket_rush.js는 "선점" 단계만 본다. 이 스크립트는 그 뒤 단계의 방어선을 부하 상태에서 증명한다.
//   - 멱등성 키: 같은 Idempotency-Key로 예매를 동시에 두 번 보내도(더블클릭) 예매는 1건
//   - 결제 더블클릭: 같은 예매에 결제를 동시에 두 번 보내도 결제는 1건
//   - 확정 좌석 UNIQUE: 선점이 만료돼 두 사람이 같은 좌석의 예매를 각각 갖게 돼도, 결제 확정은 1명만
//
// 시나리오 (-e SCENARIO=...)
//   rush         (기본) USERS명이 좌석을 선점 → 예매(동시 2회, 같은 키) → 결제(동시 2회)
//   confirm_race PAIRS쌍이 같은 좌석을 두고: A 선점·예매 → 선점 만료 → B 선점·예매 → A·B 동시 결제
//                booking의 SEAT_HOLD_TTL_SECONDS를 짧게(예: 5) 둬야 한다. HOLD_TTL 값과 같게 넘긴다.
//
// 실행 (로컬 compose)
//   rush:         k6 run -e BASE_URL=http://localhost:8080 -e SESSIONS=../out/sessions.json -e USERS=300 booking_flow.js
//   confirm_race: k6 run -e BASE_URL=http://localhost:8080 -e SESSIONS=../out/sessions.json -e SCENARIO=confirm_race -e PAIRS=50 -e HOLD_TTL=5 booking_flow.js
import http from 'k6/http';
import { check, sleep } from 'k6';
import { Counter } from 'k6/metrics';
import { SharedArray } from 'k6/data';
import exec from 'k6/execution';

const BASE_URL = (__ENV.BASE_URL || 'http://localhost:8080').replace(/\/$/, '');
const SESSIONS_PATH = __ENV.SESSIONS || '../out/sessions.json';
const sessions = new SharedArray('sessions', () => JSON.parse(open(SESSIONS_PATH)).sessions);
const meta = JSON.parse(open(SESSIONS_PATH));
const SCHEDULE_ID = meta.schedule_id;
const SEAT_IDS = meta.seat_ids;

const SCENARIO = __ENV.SCENARIO || 'rush';
const USERS = Math.min(Number(__ENV.USERS || 300), sessions.length);
const PAIRS = Math.min(Number(__ENV.PAIRS || 50), Math.floor(sessions.length / 2), SEAT_IDS.length);
const HOLD_TTL = Number(__ENV.HOLD_TTL || 5);
// 실행 ID: 멱등성 키를 실행마다 다르게 (재실행 시 이전 예매가 재생되지 않게)
// init 코드는 VU마다 다시 실행되므로 여기서 Date.now()를 쓰면 VU별로 ID가 달라진다.
// setup()에서 한 번만 만들어 모든 VU에 넘긴다 → 부하 후 정합성 점검(consistency_check.py)이 회차를 정확히 구분한다.
export function setup() {
  return { runId: __ENV.RUN_ID || `${Date.now()}` };
}
let RUN_ID = '';

// 공통
const serverError = new Counter('server_error_5xx');
const holdRateLimited = new Counter('hold_rate_limited');
// rush
const flowConfirmed = new Counter('flow_confirmed');            // 결제까지 끝난 사용자
const reserveReplayOk = new Counter('reserve_replay_ok');       // 예매 더블클릭: 201 + 200, 같은 예매 ID
const reserveDuplicate = new Counter('reserve_duplicate');      // 예매 더블클릭: 서로 다른 예매 ID (중복 생성 = 결함)
const payReplayOk = new Counter('pay_replay_ok');               // 결제 더블클릭: 201 + 200, 같은 결제 ID
const payDuplicate = new Counter('pay_duplicate');              // 결제 더블클릭: 서로 다른 결제 ID (이중 결제 = 결함)
// confirm_race
const raceSetupOk = new Counter('race_setup_ok');               // 같은 좌석에 PENDING 예매 2건을 만든 쌍
const racePaid = new Counter('race_paid');                      // 결제 201
const raceRejected = new Counter('race_rejected');              // 결제 409 (확정 좌석 충돌)

http.setResponseCallback(http.expectedStatuses(200, 201, 409));

const scenarios = {
  rush: {
    executor: 'per-vu-iterations', vus: USERS, iterations: 1, maxDuration: '3m',
  },
  confirm_race: {
    executor: 'per-vu-iterations', vus: PAIRS * 2, iterations: 1, maxDuration: '2m',
  },
};

const thresholds = {
  rush: {
    flow_confirmed: [`count<=${SEAT_IDS.length}`],
    reserve_duplicate: ['count==0'],
    pay_duplicate: ['count==0'],
    server_error_5xx: ['count==0'],
    hold_rate_limited: ['count==0'],
  },
  confirm_race: {
    race_setup_ok: [`count==${PAIRS}`],
    race_paid: [`count==${PAIRS}`],
    race_rejected: [`count==${PAIRS}`],
    server_error_5xx: ['count==0'],
    hold_rate_limited: ['count==0'],
  },
};

export const options = {
  scenarios: { [SCENARIO]: scenarios[SCENARIO] },
  thresholds: thresholds[SCENARIO],
  summaryTrendStats: ['avg', 'p(50)', 'p(95)', 'p(99)', 'max'],
};

function csrfToken() {
  const chars = 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789';
  let token = '';
  for (let i = 0; i < 32; i++) token += chars[Math.floor(Math.random() * chars.length)];
  return token;
}

function headersFor(session, extra) {
  const csrf = csrfToken();
  return Object.assign({
    Cookie: `sessionid=${session.sessionid}; csrftoken=${csrf}`,
    'X-CSRFToken': csrf,
    'Content-Type': 'application/json',
    Referer: `${BASE_URL}/`,
    Origin: BASE_URL,
  }, extra || {});
}

function track(res) {
  if (res.status >= 500) serverError.add(1);
  if (res.status === 429) holdRateLimited.add(1);
}

function hold(session, seatId) {
  const res = http.post(`${BASE_URL}/api/seats/${seatId}/hold/`, null, {
    headers: headersFor(session), tags: { name: 'seat_hold' },
  });
  track(res);
  return res.status === 200;
}

function reserveReq(session, seatId, key) {
  return {
    method: 'POST',
    url: `${BASE_URL}/api/reservations/`,
    body: JSON.stringify({ schedule_id: SCHEDULE_ID, seat_ids: [seatId] }),
    params: { headers: headersFor(session, { 'Idempotency-Key': key }), tags: { name: 'reservation_create' } },
  };
}

function payReq(session, reservationId) {
  return {
    method: 'POST',
    url: `${BASE_URL}/api/payments/`,
    body: JSON.stringify({ reservation_id: reservationId, payment_method: 'CARD' }),
    params: { headers: headersFor(session), tags: { name: 'payment_create' } },
  };
}

function dataOf(res) {
  try { return res.json('data'); } catch (e) { return null; }
}

function sortedStatuses(responses) {
  return responses.map((r) => r.status).sort().join(',');
}

// ---------------------------------------------------------------------------
// rush: 선점 → 예매(동시 2회) → 결제(동시 2회)
// ---------------------------------------------------------------------------
function rush() {
  const session = sessions[exec.vu.idInTest - 1];
  sleep(Math.random() * 3);

  let seatId = null;
  for (let attempt = 0; attempt < 3 && seatId === null; attempt++) {
    const candidate = SEAT_IDS[Math.floor(Math.random() * SEAT_IDS.length)];
    if (hold(session, candidate)) seatId = candidate;
  }
  if (seatId === null) return; // 매진 또는 경합 패배 → 정상 종료

  // 예매 더블클릭: 같은 Idempotency-Key로 동시에 2번
  const key = `k6-${RUN_ID}-${exec.vu.idInTest}`;
  const reserves = http.batch([reserveReq(session, seatId, key), reserveReq(session, seatId, key)]);
  reserves.forEach(track);
  const r0 = dataOf(reserves[0]);
  const r1 = dataOf(reserves[1]);
  if (!r0 || !r1) return;
  if (r0.reservation_id === r1.reservation_id) {
    check(reserves, { 'reserve: 201 + 200 (replay)': (rs) => sortedStatuses(rs) === '200,201' });
    reserveReplayOk.add(1);
  } else {
    reserveDuplicate.add(1);
  }

  // 결제 더블클릭: 같은 예매에 동시에 2번
  const pays = http.batch([payReq(session, r0.reservation_id), payReq(session, r0.reservation_id)]);
  pays.forEach(track);
  const p0 = dataOf(pays[0]);
  const p1 = dataOf(pays[1]);
  if (!p0 || !p1) return;
  if (p0.payment_id === p1.payment_id) {
    check(pays, { 'pay: 201 + 200 (replay)': (ps) => sortedStatuses(ps) === '200,201' });
    payReplayOk.add(1);
    flowConfirmed.add(1);
  } else {
    payDuplicate.add(1);
  }
}

// ---------------------------------------------------------------------------
// confirm_race: 같은 좌석의 PENDING 예매 2건 → 동시 결제 → 1건만 확정
// ---------------------------------------------------------------------------
function confirmRace() {
  const vu = exec.vu.idInTest;            // 1..PAIRS*2
  const pair = Math.floor((vu - 1) / 2);  // 0..PAIRS-1
  const isA = vu % 2 === 1;
  const session = sessions[vu - 1];
  const seatId = SEAT_IDS[pair];
  const start = Date.now();
  const waitUntil = (sec) => { const ms = start + sec * 1000 - Date.now(); if (ms > 0) sleep(ms / 1000); };

  // A: 0초에 선점·예매 / B: 선점 만료(HOLD_TTL) 뒤에 같은 좌석 선점·예매
  if (!isA) waitUntil(HOLD_TTL + 2);
  if (!hold(session, seatId)) return;
  const rr = http.batch([reserveReq(session, seatId, `race-${RUN_ID}-${vu}`)])[0];
  track(rr);
  const reservation = dataOf(rr);
  if (!reservation) return;
  if (!isA) raceSetupOk.add(1);

  // 둘 다 같은 시각에 결제
  waitUntil(HOLD_TTL + 5);
  const pr = http.batch([payReq(session, reservation.reservation_id)])[0];
  track(pr);
  if (pr.status === 201) racePaid.add(1);
  else if (pr.status === 409) raceRejected.add(1);
}

export default function () {
  RUN_ID = data.runId;
}
