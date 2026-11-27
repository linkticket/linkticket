// 스모크 테스트: 배포 직후 "사용자 한 명이 처음부터 끝까지 쓸 수 있는가"를 1회 확인한다.
//
// 부하 테스트가 아니다(VU 1, 1회). 경로마다 기대 상태 코드를 check로 남기고,
// 하나라도 어긋나면 임계값(checks rate==1)으로 실패 처리한다.
//
//   main    : 홈·공연 목록(HTML), 공연 API, 공지 API, 로그인 화면, 로그인 API(틀린 비밀번호 → 4xx), /health·/ready
//   booking : 좌석 조회 → 선점 → 예매 → 내 예매 목록·상세 → 결제
//
// 실행 (linkticket-app-eks 폴더에서, 시드로 받은 sessions.json 사용)
//   k6 run -e BASE_URL=http://$ALB loadtest/k6/smoke.js
import http from 'k6/http';
import { check, group } from 'k6';
import { Counter } from 'k6/metrics';

const BASE_URL = (__ENV.BASE_URL || 'http://localhost:8080').replace(/\/$/, '');
const SESSIONS_PATH = __ENV.SESSIONS || '../out/sessions.json';
const meta = JSON.parse(open(SESSIONS_PATH));
const session = meta.sessions[0];
const SCHEDULE_ID = meta.schedule_id;
// 다른 테스트가 앞쪽 좌석을 쓰므로 마지막 좌석을 쓴다
const SEAT_ID = meta.seat_ids[meta.seat_ids.length - 1];

const serverError = new Counter('server_error_5xx');
const notFound = new Counter('not_found_404');

export const options = {
  vus: 1,
  iterations: 1,
  thresholds: {
    checks: ['rate==1'],
    server_error_5xx: ['count==0'],
  },
};

function csrfToken() {
  const chars = 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789';
  let t = '';
  for (let i = 0; i < 32; i++) t += chars[Math.floor(Math.random() * chars.length)];
  return t;
}

function authHeaders(extra) {
  const csrf = csrfToken();
  return Object.assign({
    Cookie: `sessionid=${session.sessionid}; csrftoken=${csrf}`,
    'X-CSRFToken': csrf,
    'Content-Type': 'application/json',
    Referer: `${BASE_URL}/`,
    Origin: BASE_URL,
  }, extra || {});
}

// main 화면(로그인 화면 등)을 먼저 열면 서버가 csrftoken 쿠키를 내려주고 k6 기본 쿠키 저장소에 남는다.
// 그 상태로 Cookie 헤더를 직접 넣으면 csrftoken이 두 개 전송되어 CSRF 검증이 실패한다(403).
// booking 요청은 빈 쿠키 저장소를 따로 써서, 직접 넣은 세션·CSRF 쿠키만 보내게 한다.
const bookingJar = new http.CookieJar();

function bp(extra) {
  return { headers: authHeaders(extra), jar: bookingJar };
}

function track(res) {
  if (res.status >= 500) serverError.add(1);
  if (res.status === 404) notFound.add(1);
  return res;
}

function data(res) {
  try {
    const d = res.json('data');
    return d && d.results ? d.results : d;
  } catch (e) { return null; }
}

function expect(name, res, statuses) {
  const ok = check(res, { [`${name} → ${statuses.join('/')}`]: (r) => statuses.includes(r.status) });
  if (!ok) console.error(`${name}: HTTP ${res.status} ${String(res.body).slice(0, 200)}`);
  return ok;
}

export default function () {
  group('main', () => {
    expect('GET /health', track(http.get(`${BASE_URL}/health`)), [200]);
    expect('GET /ready', track(http.get(`${BASE_URL}/ready`)), [200]);
    expect('GET / (홈)', track(http.get(`${BASE_URL}/`)), [200]);
    expect('GET /performances/ (목록 화면)', track(http.get(`${BASE_URL}/performances/`)), [200]);
    expect('GET /login/ (로그인 화면)', track(http.get(`${BASE_URL}/login/`)), [200]);

    const perfs = track(http.get(`${BASE_URL}/api/performances/`));
    expect('GET /api/performances/', perfs, [200]);
    const list = data(perfs);
    if (Array.isArray(list) && list.length > 0) {
      const id = list[0].performance_id || list[0].id;
      expect('GET /api/performances/<id>/', track(http.get(`${BASE_URL}/api/performances/${id}/`)), [200]);
    }

    expect('GET /api/notices/', track(http.get(`${BASE_URL}/api/notices/`)), [200]);

    // 로그인 API가 살아 있는지만 본다: 틀린 비밀번호 → 4xx (404·5xx면 경로 또는 서버 문제)
    const login = track(http.post(`${BASE_URL}/api/auth/login/`,
      JSON.stringify({ username: 'smoke-nobody', password: 'wrong-password' }),
      { headers: { 'Content-Type': 'application/json', Referer: `${BASE_URL}/`, Origin: BASE_URL } }));
    expect('POST /api/auth/login/ (틀린 비밀번호)', login, [400, 401, 403]);
  });

  group('booking', () => {
    const seats = track(http.get(`${BASE_URL}/api/schedules/${SCHEDULE_ID}/seats/`, bp()));
    expect('GET 좌석 조회', seats, [200]);

    const hold = track(http.post(`${BASE_URL}/api/seats/${SEAT_ID}/hold/`, null, bp()));
    if (!expect('POST 좌석 선점', hold, [200])) return;

    const key = `smoke-${Date.now()}`;
    const reserve = track(http.post(`${BASE_URL}/api/reservations/`,
      JSON.stringify({ schedule_id: SCHEDULE_ID, seat_ids: [SEAT_ID] }),
      bp({ 'Idempotency-Key': key })));
    if (!expect('POST 예매', reserve, [201])) return;
    const reservation = data(reserve) || {};
    const rid = reservation.reservation_id;

    expect('GET 내 예매 목록', track(http.get(`${BASE_URL}/api/reservations/mine/`, bp())), [200]);
    expect('GET 예매 상세', track(http.get(`${BASE_URL}/api/reservations/${rid}/`, bp())), [200]);

    const pay = track(http.post(`${BASE_URL}/api/payments/`,
      JSON.stringify({ reservation_id: rid, payment_method: 'CARD' }),
      bp()));
    expect('POST 결제', pay, [201]);
  });
}
