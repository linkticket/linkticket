// booking 지속 부하: HPA가 반응할 시간을 주는 "몇 분짜리" 부하
//
// ticket_rush.js는 10초 스파이크라 HPA(메트릭 수집 15초 주기 + 판단)가 반응하기 전에 끝난다.
// 이 스크립트는 초당 요청 수(RPS)를 단계적으로 올려 일정 시간 유지하면서
//   - booking 파드 수가 언제, 몇 개로 늘어나는지 (kubectl get hpa -w)
//   - 파드가 늘어난 뒤 지연시간이 회복되는지
// 를 본다. 같은 RPS를 "HPA 끔(파드 1개)"과 "HPA 켬"으로 두 번 돌려 비교한다.
//
// 실행 (로컬 Docker Desktop Kubernetes)
//   k6 run -e BASE_URL=http://localhost:8090 -e SESSIONS=../out/sessions.json -e PEAK_RPS=300 booking_sustained.js
// 옵션
//   PEAK_RPS   : 최고 초당 요청 수 (기본 300. 좌석 500석 배치도 조회가 섞여 compose 러시 테스트보다 무겁다)
//   HOLD_MIN   : 최고 부하 유지 시간(분, 기본 4)
//   HOLD_RATIO : 요청 중 좌석 선점(POST) 비율 (기본 0.5, 나머지는 좌석 배치도 조회 GET)
import http from 'k6/http';
import { check } from 'k6';
import { Counter } from 'k6/metrics';
import { SharedArray } from 'k6/data';

const BASE_URL = (__ENV.BASE_URL || 'http://localhost:8090').replace(/\/$/, '');
const SESSIONS_PATH = __ENV.SESSIONS || '../out/sessions.json';
const sessions = new SharedArray('sessions', () => JSON.parse(open(SESSIONS_PATH)).sessions);
const meta = JSON.parse(open(SESSIONS_PATH));
const SCHEDULE_ID = meta.schedule_id;
const SEAT_IDS = meta.seat_ids;

const PEAK_RPS = Number(__ENV.PEAK_RPS || 300);
const HOLD_MIN = Number(__ENV.HOLD_MIN || 4);
const HOLD_RATIO = Number(__ENV.HOLD_RATIO || 0.5);

// hold_success는 참고용(threshold 없음): 선점은 TTL(기본 300초) 뒤 풀려 다시 선점되므로
// 5분이 넘는 이 테스트에서는 성공 수가 좌석 수를 넘는 것이 정상이다. 초과 판매 검증은 ticket_rush.js·seat_hold_race.js로 한다.
const holdSuccess = new Counter('hold_success');
const holdRateLimited = new Counter('hold_rate_limited');
const serverError = new Counter('server_error_5xx');
const connError = new Counter('conn_error');   // 연결 실패(포트 고갈·연결 거부 등). error_code 태그로 구분

http.setResponseCallback(http.expectedStatuses(200, 409));

export const options = {
  scenarios: {
    sustained: {
      executor: 'ramping-arrival-rate',
      startRate: Math.round(PEAK_RPS * 0.2),
      timeUnit: '1s',
      preAllocatedVUs: 200,
      maxVUs: 2000,
      stages: [
        { target: Math.round(PEAK_RPS * 0.2), duration: '30s' },  // 워밍업
        { target: PEAK_RPS, duration: '1m' },                     // 상승
        { target: PEAK_RPS, duration: `${HOLD_MIN}m` },           // 유지: HPA 확장 관찰 구간
        { target: 0, duration: '30s' },                           // 종료
      ],
    },
  },
  summaryTrendStats: ['avg', 'p(50)', 'p(95)', 'p(99)', 'max'],
  thresholds: {
    'http_req_duration{name:seat_hold}': ['p(95)<500', 'p(99)<1000'],
    'http_req_duration{name:seat_list}': ['p(95)<500'],
    http_req_failed: ['rate<0.01'],
    hold_rate_limited: ['count==0'],
    // 실패 원인 분류용(항상 통과): 결과 요약에 상태 코드별 건수가 찍힌다. status 0 = 응답 없이 연결 단계에서 실패
    'http_reqs{status:0}': ['count>=0'],
    'http_reqs{status:400}': ['count>=0'],
    'http_reqs{status:403}': ['count>=0'],
    'http_reqs{status:404}': ['count>=0'],
    'http_reqs{status:500}': ['count>=0'],
    'http_reqs{status:502}': ['count>=0'],
    'http_reqs{status:503}': ['count>=0'],
  },
};

function csrfToken() {
  const chars = 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789';
  let token = '';
  for (let i = 0; i < 32; i++) token += chars[Math.floor(Math.random() * chars.length)];
  return token;
}

export default function () {
  const session = sessions[Math.floor(Math.random() * sessions.length)];
  const csrf = csrfToken();
  const headers = {
    Cookie: `sessionid=${session.sessionid}; csrftoken=${csrf}`,
    'X-CSRFToken': csrf,
    Referer: `${BASE_URL}/`,
    Origin: BASE_URL,
  };

  let res;
  if (Math.random() < HOLD_RATIO) {
    const seatId = SEAT_IDS[Math.floor(Math.random() * SEAT_IDS.length)];
    res = http.post(`${BASE_URL}/api/seats/${seatId}/hold/`, null, { headers, tags: { name: 'seat_hold' } });
    if (res.status === 200) holdSuccess.add(1);
    if (res.status === 429) holdRateLimited.add(1);
  } else {
    res = http.get(`${BASE_URL}/api/schedules/${SCHEDULE_ID}/seats/`, { headers, tags: { name: 'seat_list' } });
  }
  if (res.status >= 500) serverError.add(1);
  if (res.status === 0) connError.add(1, { code: String(res.error_code) });
  check(res, { 'status 200 or 409': (r) => r.status === 200 || r.status === 409 });
}
