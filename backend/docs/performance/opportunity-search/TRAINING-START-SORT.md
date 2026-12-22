# 직업훈련 시작일 정렬 중복 조회 제거

대상은 비회원 `GET /api/opportunities?type=VOCATIONAL_TRAINING&sort=START_DATE_ASC&size=20`이다. SQL 실험과 API 교차 측정은 2026-12-22 KST에 독립 로컬 환경에서 수행했다. 배경은 [검색 개선 기록](RESULT.md)과 [검색·상세·추천 부하 측정](../opportunity-load/RESULT.md)에 있다.

## 요약

- SQL 단독 실험에서 시작일 조회 서브플랜 실행 합계는 **274,086 → 137,043회**, 목록 실행 시간 중앙값은 **378.473 → 212.141ms(44.0% 감소)**였다.
- 최종 1 RPS 교차 측정에서 API 합산 p95는 **420.18 → 278.70ms(33.7% 감소)**, 목록 SQL 평균은 **335.617 → 202.823ms(39.6% 감소)**였다. 두 버전 모두 지연·오류·응답 검증·요청 누락 목표를 충족했다.
- 실제 PostgreSQL에서 현재 버전의 날짜, 동률, NULL, 상세 누락, 페이지 순서를 검증했다. 검색 회귀 테스트는 **94개 통과, 실패 0개, skip 3개**였다. 실제 부하 환경의 대표 9페이지 응답 본문도 일치했다.

## 문제

12월 21일 독립 부하 측정에서 훈련 시작일 정렬의 1 RPS 합산 p95는 717.45ms였다. 목록 SQL 평균 520.416ms, COUNT 평균 36.613ms로 목록 비용이 컸다. 당시 별도 진단 계획은 후보 137,043건을 순차 스캔하고 시작일 조회 서브플랜 두 개를 각각 137,043회 실행했다. 최종 정렬은 메모리의 top-N heapsort였다.

`orderByTrainingStart()`는 현재 버전 ID로 훈련 상세의 시작일을 읽는 스칼라 상관 서브쿼리를 만든다. 기존 `orderByNullableDate()`는 같은 Criteria 식을 `CASE WHEN (서브쿼리) IS NULL THEN 1 ELSE 0 END`와 시작일 오름차순에 넣었다. Hibernate가 두 정렬 키에 서브쿼리를 각각 펼쳐 PostgreSQL이 후보마다 동일한 인덱스 조회를 두 번 수행했다.

당시 별도 진단은 서버 기본값인 JIT ON에서 927.016ms가 걸렸고, JIT 계측 시간은 324.748ms였다. 실제 검색은 읽기 전용 검색 트랜잭션에서 `SET LOCAL jit = off`를 실행한다. 12월 22일 기존 이미지로 다시 확보한 기준선은 p95 438.54ms, 목록 SQL 평균 343.700ms, COUNT 평균 23.247ms였으며 요청 누락이 2건 있었다. 12월 21일의 지연은 재현되지 않았다. 최종 개선율은 별도로 완료한 교차 측정의 Before와 After에서 계산했다.

## 변경과 기술 선택

| 대안 | 판단 |
| --- | --- |
| `ASC NULLS LAST` | 시작일 식을 한 번만 평가하고 NULL 후순위와 ID 동률 규칙을 유지한다. 기존 검색 구조 안에서 적용할 수 있고, SQL 단독 실험에서 중복 조회와 실행 비용이 줄어 채택했다. |
| 현재 버전 기준 `LEFT JOIN` | 플래너가 상관 조회 대신 조인 계획을 선택할 수 있다. 상세가 없는 공고도 유지하려면 LEFT JOIN과 현재 버전의 상세 유일성을 보장해야 한다. Criteria 쿼리 형태와 COUNT 경로까지 검토할 범위가 생긴다. 이번에 실험하지 않았다. |
| 인덱스 | 기존 계획은 이미 `uk_training_course_details_version`을 사용했다. 시작일 인덱스도 있었지만 이 쿼리는 공고 후보별로 현재 버전의 날짜를 읽어 정렬했다. 인덱스 추가로 중복 식이 사라지는 효과는 확인되지 않았으며, 새 인덱스는 실험하지 않았다. |
| 시작일 비정규화 | 현재 시작일을 공고에 함께 저장하면 목록에서 상세 조회를 생략할 수 있다. 스키마와 쓰기 경로를 바꾸고, 수집·재처리·현재 버전 변경에서 날짜 정합성과 기존 데이터 보정을 관리해야 한다. 이번에 실험하지 않았다. |

[`OpportunitySearchService.java`](../../../src/main/java/com/team3/backend/search/service/OpportunitySearchService.java)에서 `orderByNullableDate()`의 유일한 호출처인 직업훈련 시작일 정렬만 변경했다. 날짜 미확인 공고는 뒤에 배치하고, 동률은 `id DESC`로 고정한다. Specification, Repository, 트랜잭션, JIT 설정과 스키마·인덱스는 기존대로 유지했다.

```java
query.orderBy(
        criteriaBuilder.asc(date, Nulls.LAST),
        criteriaBuilder.desc(root.get("id"))
);
```

PostgreSQL 통합 테스트에서 캡처한 Hibernate 목록 SQL의 정렬·페이지 구간은 다음과 같다. PostgreSQL의 기본 오름차순에서 NULL이 뒤에 오므로 Hibernate는 `ASC NULLS LAST`를 생략했다. 세 페이지의 목록 SQL마다 시작일 상관 서브쿼리가 한 개였고, COUNT SQL에는 `ORDER BY`와 훈련 상세 조회가 없었다.

```sql
order by (select tcd1_0.training_start_date
          from application.training_course_details tcd1_0
          where tcd1_0.version_id = o1_0.current_version_id), o1_0.id desc
offset ? rows fetch first ? rows only
```

## SQL 단독 실험

관측한 목록 SQL로 A(기존 CASE와 날짜 정렬)와 B(`ASC NULLS LAST, id DESC`)를 만들었다. 정렬 외에 조회 컬럼, 필터, 페이지네이션과 바인딩 시그니처를 유지했다. 바인딩은 `(VOCATIONAL_TRAINING, 1, 0, 0, 20)`이며 B는 CASE에 쓰던 두 인수를 참조하지 않는다.

PostgreSQL 16.14의 같은 읽기 전용 트랜잭션에서 `application_user` 역할과 `SET LOCAL jit = off`를 사용했다. 후보별 2회 워밍업(B→A, A→B) 후 `EXPLAIN (ANALYZE, BUFFERS, SETTINGS, FORMAT JSON)`을 A→B, B→A, A→B 순으로 실행했다. 측정 계획은 모두 custom plan이었다.

| 회차 | 순서 | A 실행(ms) | B 실행(ms) | A 계획(ms) | B 계획(ms) |
| --- | --- | ---: | ---: | ---: | ---: |
| 1 | A→B | 378.473 | 212.541 | 0.302 | 0.158 |
| 2 | B→A | 392.189 | 212.141 | 0.411 | 0.150 |
| 3 | A→B | 366.618 | 208.820 | 0.456 | 0.146 |
| **중앙값** | | **378.473** | **212.141** | **0.411** | **0.150** |

양쪽 모두 후보 137,043건을 순차 스캔하고, 시작일 서브플랜은 `uk_training_course_details_version` 인덱스로 각각 137,043회 조회했다. A에는 서브플랜 2개, B에는 1개가 있었다. 공유 블록 hit 중앙값은 **1,096,600 → 548,396**, read 중앙값은 **7,968 → 8,000**이었다. 최종 정렬은 양쪽 모두 메모리 43kB의 top-N heapsort였고 임시 블록 I/O는 0이었다. 가장 느린 B도 가장 빠른 A보다 154.077ms 짧았다.

10개 페이지에서 163건의 ID와 정렬 키가 일치했다. 동일 시작일의 인접한 160쌍은 ID 내림차순을 유지했다. 데이터 지문을 확인한 후보 집합에 NULL 시작일이 0건이어서, NULL과 날짜 동률 처리 의미는 별도의 읽기 전용 `VALUES` 예제로 확인했다. 첫 실행은 수집기가 회차 표식을 파싱하지 못해 계획을 보존하지 못했다. 같은 조건으로 한 번 복구 실행했고, 그 세 회차를 모두 집계했다.

## PostgreSQL 정합성 및 회귀 테스트

[`OpportunitySearchPostgresTest.java`](../../../src/test/java/com/team3/backend/search/controller/OpportunitySearchPostgresTest.java)에 추가한 테스트는 현재·과거 버전의 날짜가 다른 공고, 날짜 동률, NULL 날짜 두 건과 상세 누락을 한 데이터셋에 구성했다. 실제 PostgreSQL Testcontainers에서 6건을 3페이지에 걸쳐 중복·누락 없이 조회하고 `totalElements`, `totalPages`, `hasNext` 및 ID 순서를 검증했다. 기존 테스트로 지역·분류·키워드·날짜 범위·모집 상태의 복합 필터, 신청 가능성 필터, 인증 사용자 응답과 JIT의 트랜잭션 범위도 확인했다.

- `gradlew.bat test --offline --tests "com.team3.backend.search.*"`는 97건 중 **94개 통과, 실패 0개, skip 3개**를 기록했다. `OpportunitySearchPostgresTest`는 14개 모두 통과했다.
- `OpportunityDetailBenchmarkTest`, `OpportunitySearchCandidateEquivalenceTest`, `SearchRelevanceEquivalenceTest`는 실행에 필요한 환경 변수가 설정되지 않아 건너뛰었다. SQL 출력을 켠 신규 PostgreSQL 테스트 단독 실행은 1개 통과했다.

## k6 교차 측정

### 측정 환경과 중단 기록

- Windows/WSL2, Docker 논리 CPU 18개·메모리 7.75GiB 환경이다. 전용 PostgreSQL 16.14는 CPU 2개·메모리 2GiB, Java 25 backend는 CPU 2개·메모리 1,400MiB·최대 힙 960MiB, k6 1.3.0은 CPU 4개·메모리 1GiB를 사용했다. DB의 `shared_buffers`는 128MiB, `work_mem`은 4MiB였다.
- Before는 `base`(`6858a106568e`), After는 `training-start-nulls-last-20261222`(`51d9203370c5`)다. After는 Before의 JVM 레이어를 재사용했고, 두 JAR에서 내용이 달라진 런타임 항목은 `OpportunitySearchService.class` 하나였다. 원본 스냅샷 해시, 전용 DB의 지문·인덱스·설정, 정렬 대상의 ID·현재 버전·시작일 지문을 대조했다.
- 비회원 훈련 시작일 검색만 `constant-arrival-rate`로 실행했다. 워밍업은 0.5 RPS 1분, 본 측정은 1 RPS 3분이다. Before→After, After→Before, Before→After 순으로 각 3회 실행했다. 회차마다 backend를 재기동했고 DB와 캐시는 유지했다. 본 측정 실제 RPS는 완료 요청 수를 180초로 나눴고, 합산 백분위는 본 측정 원표본에서 계산했다.

| 시도 | 관측 및 처리 |
| --- | --- |
| 첫 교차 측정 시작 | 가용 메모리 0.99GiB로 첫 k6 회차 전에 중단했다. |
| 메모리 회복 후 재개 | Before 1회(p95 510.87ms)를 완료했다. 본 측정 메모리 샘플 90개 중 71개가 1.5GiB 미만이었고, After 시작 전 0.82GiB에서 중단했다. 이 세트는 쌍을 완성하지 못해 최종 집계에서 분리했다. |
| 다음 재시도 | 대표 페이지 검증 후 가용 메모리 1.24GiB에서 첫 k6 회차 전에 중단했다. |
| 호스트 메모리 확보 후 최종 재측정 | 사전 점검 3.01GiB, 회차 전체의 최저 관측값 1.86GiB였다. 기존 기준 1.5GiB를 유지한 채 새 경로에서 6회를 완료했고 모든 회차를 집계했다. |

### 회차별 결과

| 순서 | 버전 | 본 요청 | 실제 RPS | API 평균(ms) | p95(ms) | p99(ms) | 목록 SQL 평균(ms) | COUNT 평균(ms) | DB CPU 평균 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | Before | 181 | 1.006 | 381.30 | 420.23 | 444.01 | 338.085 | 25.626 | 39.2% |
| 2 | After | 180 | 1.000 | 247.28 | 281.50 | 295.87 | 204.051 | 23.269 | 24.8% |
| 3 | After | 181 | 1.006 | 244.74 | 273.47 | 292.86 | 200.577 | 22.641 | 25.2% |
| 4 | Before | 180 | 1.000 | 378.29 | 421.54 | 449.24 | 333.574 | 24.366 | 38.0% |
| 5 | Before | 181 | 1.006 | 376.56 | 412.24 | 442.85 | 335.183 | 23.141 | 38.2% |
| 6 | After | 181 | 1.006 | 245.89 | 274.52 | 300.88 | 203.837 | 23.213 | 26.0% |
| **합산** | **Before** | **542** | **1.004** | **378.72** | **420.18** | **444.99** | **335.617** | **24.378** | **38.5%** |
| **합산** | **After** | **542** | **1.004** | **245.97** | **278.70** | **300.50** | **202.823** | **23.041** | **25.3%** |

HTTP 오류율, check 실패, dropped iterations는 워밍업과 본 측정의 모든 회차에서 0이었다. 두 버전 모두 본 측정 p95 500ms 이하, HTTP 오류율 1% 미만, check 실패·요청 누락 0건을 충족했다. API 평균·p95·p99는 각각 **35.1%·33.7%·32.5% 감소**했다. 쌍별 p95 감소율은 33.0%·35.1%·33.4%로 실행 순서를 바꿔도 방향이 같았다. 본 측정 최대 응답인 Before 702.86ms와 After 471.09ms도 포함했다.

### SQL 및 DB 자원

SQL 통계는 회차마다 통계를 초기화한 뒤 수집해 워밍업과 본 측정을 포함한다. 평균은 총 실행 시간을 호출 수로 나눴다. 목록 평균은 **39.6% 감소**했고, COUNT 평균은 24.378 → 23.041ms였다.

| 지표 | Before | After |
| --- | ---: | ---: |
| 목록 / COUNT 호출 | 632 / 632 | 634 / 634 |
| 목록 공유 hit 총합 / 호출당 | 697,921,882 / 1,104,307 | 352,755,076 / 556,396 |
| 목록 공유 read 총합 / 호출당 | 165,094 / 261.22 | 0 / 0 |
| COUNT 공유 hit 총합 / 호출당 | 5,034,476 / 7,966 | 5,214,016 / 8,224 |
| COUNT 공유 read 총합 / 호출당 | 163,092 / 258.06 | 0 / 0 |
| DB CPU 평균 / p95 | 38.5% / 42.7% | 25.3% / 30.1% |
| DB 메모리 피크 | 약 170MiB | 약 171MiB |

목록 SQL 호출당 공유 hit가 49.6% 줄었다. 공유 read는 첫 Before 회차에서만 관측돼 회차 간 캐시 상태의 영향을 분리할 수 없다. 양쪽 목록·COUNT의 임시 블록 I/O와 JIT 컴파일은 0이었다. 본 측정 JFR에 Hikari 커넥션 획득 경로의 park 이벤트가 기록되지 않았고, DB 샘플에서 락 대기도 관측되지 않았다. 회차 종료 자원 기록의 swap과 OOM은 0이었다.

### 응답 동등성

최종 교차 측정 전 두 이미지에서 첫 페이지, 중간 구간, 마지막과 범위 밖을 포함한 9페이지(0–2, 49–51, 6851–6853)의 응답 본문을 대조했다. 공고 143건의 ID와 순서, 시작일 오름차순 및 동일 날짜의 ID 내림차순, 전체 137,043건·6,853페이지와 각 페이지의 `hasNext`가 일치했다. 비교한 구간에 중복·누락이 없었고, 첫 페이지는 12월 22일 기준선과도 일치했다.

## 한계 및 향후 검증 범위

- SQL 단독 실험은 JIT OFF의 custom plan과 첫 페이지를 대상으로 했다. 실행 시간 중앙값의 44.0% 감소와 부하 측정의 목록 평균 39.6%, API p95 33.7% 감소는 집계 범위와 측정 대상이 다르다. 실제 backend 연결의 custom/generic plan 선택과 차이의 원인은 확인하지 않았다.
- 전용 DB 후보에는 NULL 날짜가 없었다. NULL과 상세 누락은 PostgreSQL 통합 테스트에서 검증했으며, 부하 환경의 응답 동등성은 대표 페이지 표본 범위다.
- 단일 요청 유형의 로컬 1 RPS 결과다. 최대 처리량, 혼합 부하 및 운영 SLA는 검증 범위 밖이다. 현재 1 RPS 비교를 위해 추가 회차는 필요하지 않으며, 더 높은 부하나 운영 효과 판단에는 별도 측정이 필요하다.

## 재현 조건과 원자료

[독립 측정 실행 가이드](../../../../perf/opportunity-load/README.md)와 [실행기](../../../../perf/opportunity-load/run.py)를 사용한다. 동일한 스냅샷, 인덱스, 자원 제한과 이미지 ID를 확인한다. 실제 KST 날짜의 사례에는 비회원 훈련 시작일 검색 한 건을 지정한다. 동일한 전용 DB에서 대표 페이지를 대조하고, 별도 출력 경로에서 `opp-search-training`의 `--rate 1 --warmup 1m --duration 3m` 조건을 위 교차 순서로 적용한다. DB 캐시를 유지하고 회차마다 backend를 재기동한다. 가용 메모리 1.5GiB 기준을 유지한다. SQL 단독 실험은 보존한 `compare.sql`의 바인딩, 트랜잭션 설정과 실행 순서를 사용한다.

아래는 로컬 보존 경로다. 원자료와 스냅샷은 Git 추적 및 공개 범위에서 제외한다.

| 기준 위치 | 보존 기록 |
| --- | --- |
| `perf-data/opportunity-load/standalone/`의 `analysis/2026-12-21/search-repeat-2/` | 병목 발견 당시 부하 집계, 관측 SQL 및 JIT ON 진단 계획 |
| 같은 위치의 `search/training-start-baseline-2026-12-22/` | 12월 22일 기준선, DB 지문, 첫 페이지 응답 |
| 같은 위치의 `analysis/2026-12-22/training-start-sql-ab/`, `analysis/2026-12-22/training-start-sql-ab-recovery/` | 첫 실행의 SQL·지문과 복구 실행의 JIT OFF 계획, 정합성 및 회차 집계 |
| 같은 위치의 `search/training-start-before-after-2026-12-22/`, `search/training-start-before-after-2026-12-22-retry/` | 중단 사유, 완료된 부분 회차와 호스트 메모리 샘플 |
| 같은 위치의 `search/training-start-before-after-2026-12-22-memory-recheck/` | 최종 `comparison-summary.json`, 응답 동등성, 6회 k6 원표본·DB 통계·JFR·호스트 메모리 |
| 같은 위치의 `build/training-start-nulls-last-20261222/` | 코드 입력·JAR 항목 비교와 이미지 ID |
| `backend/build/test-results/test/`, `backend/build/test-results/postgres/` | 검색 회귀 결과와 신규 PostgreSQL 테스트의 Hibernate SQL 출력 |
