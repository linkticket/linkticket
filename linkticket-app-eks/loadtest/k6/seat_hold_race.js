// 계획서 6.2절 정합성 핵심 지표: "동일 좌석 100건 동시 요청 → 성공 1건 · 409 거절 99건 · 5xx 0건"
//
// 준비
//   1) python manage.py seed_loadtest --members 100 --reset-seats --output loadtest/out/sessions.json
//   2) booking 의 HOLD_RATE_LIMIT_MAX_ATTEMPTS 를 크게(예: 100000) 설정
//      k6는 출발지 IP가 하나라서 IP당 10회 제한에 먼저 걸리면 409 대신 429가 나온다
// 실행
//   k6 run -e BASE_URL=http://localhost:8080 -e SESSIONS=../out/sessions.json loadtest/k6/seat_hold_race.js
//   (EKS) -e BASE_URL=https://<도메인>
// 결과
//   thresholds 3개가 모두 통과(✓)하면 목표 달성. 다시 돌리려면 seed_loadtest --reset-seats 부터.
import http from 'k6/http';
import { check } from 'k6';
import { Counter } from 'k6/metrics';
import exec from 'k6/execution';

const BASE_URL = (__ENV.BASE_URL || 'http://localhost:8080').replace(/\/$/, '');
const data = JSON.parse(open(__ENV.SESSIONS || '../out/sessions.json'));
const SEAT_ID = Number(__ENV.SEAT_ID || data.seat_ids[0]);
const VUS = Math.min(Number(__ENV.VUS || 100), data.sessions.length);

const holdSuccess = new Counter('hold_success');
const holdConflict = new Counter('hold_conflict');
const holdRateLimited = new Counter('hold_rate_limited');
const serverError = new Counter('server_error_5xx');

// 409(이미 선점됨)는 의도한 거절이므로 http_req_failed에서 제외 → 증적에서 '실패 99%'로 오해되지 않게
http.setResponseCallback(http.expectedStatuses(200, 409));

export const options = {
  scenarios: {
    same_seat_race: {
      executor: 'per-vu-iterations',
      vus: VUS,
      iterations: 1,
      maxDuration: '1m',
    },
  },
  thresholds: {
    hold_success: ['count==1'],
    hold_conflict: [`count==${VUS - 1}`],
    server_error_5xx: ['count==0'],
  },
};

// Django CSRF: 쿠키 값과 X-CSRFToken 헤더가 같으면 통과 (32자 영숫자)
function csrfToken() {
  const chars = 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789';
  let token = '';
  for (let i = 0; i < 32; i++) token += chars[Math.floor(Math.random() * chars.length)];
  return token;
}

export default function () {
  const session = data.sessions[exec.vu.idInTest - 1];
  const csrf = csrfToken();
  const res = http.post(`${BASE_URL}/api/seats/${SEAT_ID}/hold/`, null, {
    headers: {
      Cookie: `sessionid=${session.sessionid}; csrftoken=${csrf}`,
      'X-CSRFToken': csrf,
      Referer: `${BASE_URL}/`,
      Origin: BASE_URL,
    },
    tags: { name: 'seat_hold' },
  });

  if (res.status === 200) holdSuccess.add(1);
  else if (res.status === 409) holdConflict.add(1);
  else if (res.status === 429) holdRateLimited.add(1);
  if (res.status >= 500) serverError.add(1);

  check(res, { 'status is 200 or 409': (r) => r.status === 200 || r.status === 409 });
}
