// main-service 지연 관측: booking 스파이크가 main에 번지는지(장애 격리) 확인용
//
// 계획서 6.2 장애 격리 지표: "스파이크 중 main-service p95 증가율 ≤ 20%"
//   1) 평상시: 이 스크립트만 단독 실행 → 기준 p95
//   2) 스파이크 중: 이 스크립트를 먼저 띄우고 몇 초 뒤 ticket_rush.js 실행 → 스파이크 중 p95
//   증가율 = (스파이크 p95 - 기준 p95) / 기준 p95
//
// 낮은 고정 속도(기본 초당 20건)로 main의 대표 경로만 호출한다. main 자체에 부하를 주려는 게 아니다.
//
// 실행
//   k6 run -e BASE_URL=http://$ALB -e DURATION=40s loadtest/k6/main_probe.js
import http from 'k6/http';
import { check } from 'k6';

const BASE_URL = (__ENV.BASE_URL || 'http://localhost:8080').replace(/\/$/, '');
const RATE = Number(__ENV.RATE || 20);
const DURATION = __ENV.DURATION || '40s';

const PATHS = [
  ['/api/performances/', 'main_performances'],
  ['/api/notices/', 'main_notices'],
  ['/', 'main_home'],
];

export const options = {
  scenarios: {
    probe: {
      executor: 'constant-arrival-rate',
      rate: RATE, timeUnit: '1s', duration: DURATION,
      preAllocatedVUs: 10, maxVUs: 50,
    },
  },
  summaryTrendStats: ['avg', 'p(50)', 'p(95)', 'p(99)', 'max'],
  thresholds: {
    // 판정은 두 번의 p95 비교로 한다. 여기서는 오류만 막는다.
    'http_req_failed': ['rate<0.01'],
    'http_req_duration{svc:main}': ['p(95)<5000'], // 요약에 태그별 p95가 나오도록 등록
  },
};

export default function () {
  const [path, name] = PATHS[Math.floor(Math.random() * PATHS.length)];
  const res = http.get(`${BASE_URL}${path}`, { tags: { name, svc: 'main' } });
  check(res, { 'main 200': (r) => r.status === 200 });
}
