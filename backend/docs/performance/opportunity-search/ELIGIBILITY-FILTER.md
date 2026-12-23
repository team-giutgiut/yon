# 신청 가능성 필터의 현재 버전 결합 개선

대상은 인증 사용자 S1의 `GET /api/opportunities?eligibilityStatuses=ELIGIBLE,POSSIBLY_ELIGIBLE&size=20`이다. SQL 실험과 API 교차 측정은 2026-12-23 KST에 독립 로컬 환경에서 수행했다. 기존 병목은 [검색·상세·추천 부하 측정](../opportunity-load/RESULT.md)에 기록돼 있다.

## 요약

- 현재 버전 `INNER JOIN`과 유효 판정 조건 묶음 `IN`을 최종 개선안으로 채택했다. SQL 단독 비교에서 목록·COUNT 실행 시간 합계의 중앙값은 **786.828 → 520.937ms(33.8% 감소)**였다.
- 최종 1 RPS 교차 측정에서 API 합산 p95는 **985.89 → 583.11ms(40.9% 감소)**, 요청당 목록·COUNT SQL 합계는 **833.041 → 489.055ms(41.3% 감소)**였다. 버전 ID 해시 집계와 임시 I/O가 사라졌고 현재 공고 결합이 병렬 구간에서 실행됐다.
- HTTP 오류와 check 실패는 0건이었다. After에는 요청 누락이 1건 있었고 p95는 500ms를 넘었다. 버전 확장 137,460행과 현재 공고 인덱스 조회 137,460회는 두 버전에서 같았다.

## 문제

12월 21일 1 RPS 부하에서 API 합산 p95는 1,378.25ms였고, 목록 SQL 평균은 602.926ms, COUNT는 522.234ms였다. 현재 작업 코드로 다시 잰 12월 23일 최초 기준선은 p95 1,222.37ms, 목록 580.992ms, COUNT 501.049ms였다. 이후의 최종 개선율은 새로 교차 측정한 Before와 After에서 계산했다.

검색 서비스는 신청 가능성 필터를 기존 검색 조건에 `AND`로 합성하고, 목록과 COUNT에 같은 Specification을 적용한다. 판정 결과는 사용자와 조건 묶음의 조합당 한 행이며, 공고 현재 버전의 조건 묶음에 연결한다. 사용자, 현재 프로필 버전, 현재 규칙 버전이 일치하고 `valid_until IS NULL OR valid_until > today`를 만족하는 행에 요청 상태를 적용한다. 기준일은 KST이며 유효기간이 오늘인 판정은 만료다. 현재 버전이나 조건 묶음이 없는 공고, 프로필이나 유효 판정 결과가 없는 사용자는 필터에서 매칭되지 않는다. 페이지를 자른 뒤 응답에 표시할 판정 상태는 현재 페이지 ID로 별도 일괄 조회한다.

기존 SQL은 상관 `EXISTS` 내부에서 판정과 버전을 결합했다. 목록과 COUNT의 계획 모두 요청 상태에 해당하는 **41개 조건 묶음**을 **버전 137,460행**으로 확장한 뒤, 버전 ID를 해시 집계하고 현재 공고 인덱스를 137,460회 조회해 **137,095건**을 반환했다. 해시 집계는 입력과 출력 행 수가 같았지만 5배치로 나뉘어 임시 디스크 **1,584KiB**와 SQL당 임시 블록 **read 123 / write 282**를 사용했다. 현재 공고 결합의 추정 **3,174행**과 실제 **137,095행**은 약 **43.2배** 차이였다. 목록의 마지막 정렬은 메모리 top-N이었다.

## 변경과 기술 선택

[`EligibilitySpecifications.statusIn()`](../../../src/main/java/com/team3/backend/eligibility/api/EligibilitySpecifications.java)에 B를 적용했다. 현재 버전과의 결합을 바깥 쿼리로 옮기고, 유효 판정 서브쿼리가 조건 묶음 ID만 반환하도록 했다. 변경 범위는 검색용 Specification이며, 목록과 COUNT가 같은 필터를 공유한다. 사용자·프로필·규칙 버전·유효기간·요청 상태 조건과 현재 버전 매칭 의미를 유지한다.

| SQL | 구조 |
| --- | --- |
| A | 상관 `EXISTS` 안에서 버전과 유효 판정을 결합한다. |
| B | 공고와 현재 버전을 바깥에서 `INNER JOIN`하고, 현재 버전의 `condition_set_id`를 유효 판정의 `IN`으로 검사한다. |

실제 Hibernate가 생성한 목록과 COUNT의 공통 구간이다.

```sql
from application.opportunities o1_0
join application.opportunity_versions cv1_0
  on cv1_0.id = o1_0.current_version_id
where cv1_0.id is not null
  and cv1_0.condition_set_id in ((
    select er1_0.condition_set_id
    from application.eligibility_set_results er1_0
    where er1_0.user_id = ?
      and er1_0.profile_version = (
        select ep1_0.profile_version
        from application.eligibility_profiles ep1_0
        where ep1_0.user_id = ?
      )
      and er1_0.rule_version = ?
      and (er1_0.valid_until is null or er1_0.valid_until > ?)
      and er1_0.eligibility_status in (?, ?)
  ))
```

Hibernate가 생성한 이중 괄호와 `cv1_0.id is not null` 조건을 포함해도 B와 같은 의미다. 목록에는 `created_at DESC, id DESC`와 페이지네이션이 붙고 COUNT에는 정렬이 없다. 키워드와 합성한 검색에서도 바깥 현재 버전 JOIN은 한 개였다.

## SQL 단독 실험

12월 23일 전용 스냅샷에서 S1·규칙 버전 4·두 판정 상태의 바인딩과 목록의 `offset=0, size=20`을 고정했다. 동일한 읽기 전용 세션에서 JIT OFF로 각 질의를 2회 워밍업한 뒤 A→B, B→A, A→B 순으로 `EXPLAIN (ANALYZE, BUFFERS)`를 실행했다. 측정 계획은 모두 custom plan이었다.

| 회차 | 목록 A → B(ms) | COUNT A → B(ms) | 목록+COUNT A → B(ms) |
| --- | ---: | ---: | ---: |
| 1 | 442.804 → 279.323 | 414.580 → 255.107 | 857.384 → 534.430 |
| 2 | 421.745 → 298.071 | 350.698 → 222.866 | 772.443 → 520.937 |
| 3 | 408.179 → 295.279 | 378.649 → 225.314 | 786.828 → 520.593 |
| **중앙값** | **421.745 → 295.279** | **378.649 → 225.314** | **786.828 → 520.937** |

목록 중앙값은 **30.0%**, COUNT는 **40.5%**, 회차별 목록+COUNT 합계의 중앙값은 **33.8%** 감소했다. B는 두 SQL에서 버전 ID 해시 집계를 제거하고 현재 공고 결합을 병렬 구간으로 옮겼다. 세 회차 모두 목록과 COUNT 실행이 짧아졌고, 기존 Specification 범위에서 구현할 수 있어 B를 선택했다.

기본 두 상태(137,095건), 단일 `POSSIBLY_ELIGIBLE`(137,084건), 직업훈련과 `POSSIBLY_ELIGIBLE` 조합(137,043건)에서 COUNT가 일치했다. 공고 ID·현재 버전 ID의 전체 집합을 양방향 `EXCEPT ALL`로 비교한 차이는 각각 0건이었다. 대표 페이지의 정렬 순서와 중복·누락 여부도 대조했다.

## PostgreSQL 정합성 및 회귀 테스트

- [`EligibilitySpecificationsTest`](../../../src/test/java/com/team3/backend/eligibility/api/EligibilitySpecificationsTest.java)는 사용자 격리, 프로필·규칙 버전, 유효기간 NULL·어제·오늘·내일, 프로필·판정·현재 버전·조건 묶음 누락, 여러 공고의 조건 묶음 공유, 단일·복수·중복 상태를 검증했다. 공고 버전 교체 후에는 과거 조건 묶음의 적격 판정이 검색에 다시 사용되지 않는지 확인했다.
- [`OpportunitySearchPostgresTest`](../../../src/test/java/com/team3/backend/search/controller/OpportunitySearchPostgresTest.java)와 검색 컨트롤러 테스트에서 인증 요구, 복합 검색, 공고 순서와 전체 건수·페이지네이션, 응답의 판정·저장 상태를 확인했다. PostgreSQL에서 목록·COUNT SQL과 JOIN 개수도 확인했다.
- 구현 단계의 `eligibility`·`search` 패키지 회귀 결과는 **260개 통과, 실패 0개, skip 5개**였다.
- 최종 검증은 Java 25, 일회용 PostgreSQL 16.14와 Docker Testcontainers 환경에서 `gradlew.bat test --rerun --offline --console=plain`으로 수행했다. **전체 1,218개 중 1,205개 통과, 실패 0개, skip 13개**였다. PostgreSQL 그룹 446개와 fast 그룹 759개가 모두 통과했고, 필수 테스트 정책의 누락이나 예상 밖 skip은 없었다. `EligibilitySpecificationsTest` 6개와 `OpportunitySearchPostgresTest` 14개가 포함됐다.
- 건너뛴 13개는 별도 환경 변수로 활성화하는 수동 벤치마크·비교 테스트다. 실제 primary/standby 구성을 쓰는 별도 `replicaTest` 태스크는 이번 전체 `test` 범위에 포함되지 않았다. JUnit XML은 로컬 `backend/build/test-results/test/`에 남겼다.

## k6 교차 측정

### 환경과 중단 기록

Windows/WSL2에서 PostgreSQL 16.14 전용 DB(2코어·2GiB), Java 25 backend(2코어·1,400MiB, 힙 최대 960MiB), k6 1.3.0(4코어·1GiB)을 사용했다. DB `shared_buffers`는 128MiB, `work_mem`은 4MiB였다. Before는 `eligibility-filter-baseline-20261223`(`73e7184430cc…`), After는 `eligibility-filter-join-in-20261223`(`14a37bd08795…`)다. JVM 레이어는 같으며 두 JAR의 런타임 항목 중 `EligibilitySpecifications.class`만 달랐다.

첫 시도는 대표 9페이지 응답을 검증한 뒤 호스트 가용 메모리 **1.34GiB**에서 중단했다. 기존 **1.5GiB** 기준을 적용해 k6는 시작하지 않았다. 메모리 확보 후 기존 이미지·전용 DB·응답 검증 기록을 재사용했고, 첫 페이지와 S1 유효성·지문을 회차마다 확인했다. 두 번째 시도의 호스트 메모리 최저치는 **2.59GiB**였으며 새 원자료 경로에서 6회를 완료했다.

### 회차별·합산 결과

`opp-search-eligibility`를 사용해 0.5 RPS로 1분 워밍업하고 1 RPS로 3분 측정했다. Before→After, After→Before, Before→After 순서를 지켰다. 회차마다 backend를 재기동하고 DB 캐시를 유지했다. 실제 RPS는 완료한 본 요청 수를 설정 시간으로 나눴으며, 합산 백분위는 본 측정 원표본으로 계산했다.

| 순서 | 버전 | 본 요청 | 실제 RPS | 평균(ms) | p95(ms) | p99(ms) | Dropped |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | Before | 178 | 0.989 | 888.01 | 984.51 | 1,926.66 | 2 |
| 2 | After | 180 | 1.000 | 552.89 | 612.04 | 1,013.63 | 1 |
| 3 | After | 180 | 1.000 | 509.40 | 559.85 | 581.99 | 0 |
| 4 | Before | 180 | 1.000 | 875.71 | 1,015.33 | 1,181.62 | 1 |
| 5 | Before | 181 | 1.006 | 852.51 | 969.77 | 1,026.78 | 0 |
| 6 | After | 180 | 1.000 | 519.53 | 580.85 | 608.37 | 0 |
| **합산** | **Before** | **539** | **0.998** | **871.98** | **985.89** | **1,122.87** | **3** |
| **합산** | **After** | **540** | **1.000** | **527.27** | **583.11** | **629.38** | **1** |

API 평균은 **39.5%**, p95는 **40.9%**, p99는 **43.9%** 감소했다. 세 쌍 모두 p95가 37.8~44.9% 감소했다. HTTP 오류율과 check 실패는 모든 회차에서 0%·0건이었다. 모든 회차가 500ms 지연 임계값을 초과했고, 누락이 발생한 회차와 Before 4.18초·After 2.87초의 최장 응답을 집계에 포함했다.

### SQL 및 DB 자원

SQL 통계는 각 버전의 워밍업 92건과 본 측정을 포함한다. SQL 평균은 총 실행 시간을 호출 수로 나눠 계산했다.

| 지표 | Before | After |
| --- | ---: | ---: |
| 목록 평균 / 호출 | 455.885ms / 631회 | 275.131ms / 632회 |
| COUNT 평균 / 호출 | 377.155ms / 631회 | 213.924ms / 632회 |
| 목록+COUNT 요청당 합계 | 833.041ms | 489.055ms |
| 페이지 표시용 판정 조회 평균 / 호출 | 0.206ms / 631회 | 0.188ms / 632회 |
| 목록 공유 hit 총합 / 호출당 | 344,011,803 / 545,185 | 347,159,641 / 549,303 |
| 목록 공유 read 총합 / 호출당 | 19,627,211 / 31,105 | 17,063,223 / 26,999 |
| COUNT 공유 hit 총합 / 호출당 | 344,029,385 / 545,213 | 347,229,243 / 549,413 |
| COUNT 공유 read 총합 / 호출당 | 19,609,605 / 31,077 | 16,984,773 / 26,875 |
| 임시 read/write 총합, 각각 목록·COUNT | 77,613 / 177,942 | 0 / 0 |
| 임시 read/write 호출당, 각각 목록·COUNT | 123 / 282 | 0 / 0 |
| DB CPU 평균 / p95 | 87.4% / 106.1% | 54.4% / 60.0% |
| DB 메모리 피크 | 192MiB | 173MiB |

목록 평균은 **39.6%**, COUNT는 **43.3%**, 요청당 합계는 **41.3%** 감소했다. 공유 hit는 소폭 늘고 공유 read는 줄었다. 양쪽의 JIT 컴파일은 0이었다. JFR에서 Hikari 커넥션 획득 경로의 park 이벤트는 관측되지 않았다. 일시적 지연과 요청 누락의 원인은 확인하지 못했다.

### 실제 계획과 응답 동등성

부하 중 관측한 Hibernate SQL을 같은 바인딩으로 한 번씩 JIT OFF에서 재실행했다. 목록은 560.609 → 285.744ms, COUNT는 422.531 → 275.106ms였다. B에서 버전 ID 해시 집계와 임시 I/O가 사라졌고, 병렬 구간에 현재 공고 결합이 포함됐다. 목록은 `Gather Merge`, COUNT는 병렬 부분·최종 집계를 사용했다. 물리적 결합 순서는 두 버전 모두 판정 → 버전 → 현재 공고였으며, **버전 확장 137,460행과 현재 공고 인덱스 조회 137,460회는 그대로였다.** 실제 SQL에서도 앞선 B 후보의 구조적 개선을 확인했다.

대표 **9페이지·155건**의 응답 본문이 일치했다. 전체 **137,095건·6,855페이지**, 공고 ID 순서, 판정·저장 상태 및 페이지 정보가 같았다. 표본 판정은 모두 `POSSIBLY_ELIGIBLE`이었다. 각 회차에서 S1 첫 페이지를 재확인했고 DB와 판정 유효성 지문도 일치했다.

## 잔여 병목과 대안 검토

After 실제 계획에서 버전 조회는 목록/COUNT 공유 read **23,040/23,046블록**을 사용했고, 현재 공고 조회는 공유 hit **549,470/547,792블록**을 사용했다. 현재 공고 결합의 루프당 추정 **1,867행** 대비 실제 평균은 **68,548행**이었다. 매칭된 41개 조건 묶음 중 상위 2개가 확장 버전의 **99.57%**를 차지했다. 조건 묶음의 편중이 추정 오차에 얼마나 기여했는지는 확인하지 않았다.

C(현재 버전 JOIN + 판정 `EXISTS`)와 D(현재 버전과 유효 판정 직접 JOIN)는 기본 두 상태와 실제 결과가 11건인 `ELIGIBLE` 단일 상태에서 예비 `EXPLAIN`으로 비교했다. 각 조건의 목록·COUNT에서 B와 C·D의 결합 순서, 인덱스, 병렬화, 예상 행 수와 비용이 같았다. 좁은 조건에서는 세 후보 모두 판정의 사용자·상태 인덱스를 사용했다. **예상 계획이 같아 C·D의 반복 측정을 생략했다. 실제 실행 시간과 전체 결과 집합 동등성은 미검증이다.** 추가 구현 비용을 뒷받침할 계획 차이가 없어 B를 최종 개선안으로 확정했다.

## 목표와 한계

After는 HTTP 오류율 1% 미만과 check 실패 0건을 충족했다. 합산 p95 **583.11ms**와 요청 누락 **1건**으로 **p95 500ms 이하·요청 누락 0건 목표는 미충족**이다. SQL 단독 비교의 합산 중앙값 감소율 33.8%, 부하 중 요청당 SQL 합계 감소율 41.3%, API p95 감소율 40.9%는 각각의 측정 결과다.

실제 연결의 custom/generic plan 선택은 확인하지 않았다. 부하 표본은 S1 한 사용자와 대표 페이지이며, NULL 조건 묶음·유효기간 경계는 PostgreSQL 통합 테스트로 확인했다. 이 결과의 범위는 로컬 단일 검색 유형 1 RPS다. 최대 처리량, 혼합 부하, 운영 SLA는 검증 범위 밖이다.

## 재현 조건과 원자료

[독립 측정 가이드](../../../../perf/opportunity-load/README.md)와 [실행기](../../../../perf/opportunity-load/run.py)를 사용한다. 같은 스냅샷 지문·설정·인덱스·이미지를 확인하고, 실제 KST 기준으로 S1 인증과 유효 판정, 전체 건수·첫 페이지를 대조한다. 별도 출력 경로에서 실행기의 `run --case opp-search-eligibility --rate 1 --warmup 1m --duration 3m` 조건으로 위 교차 순서를 적용하고, 가용 메모리 1.5GiB 기준을 유지한다. SQL 비교는 저장된 바인딩과 읽기 전용 JIT OFF 설정으로 재현한다.

아래 경로는 로컬 기록 위치다. 원자료·스냅샷·인증 데이터는 Git 추적 및 공개 범위에서 제외한다.

| `perf-data/opportunity-load/standalone/` 아래 경로 | 내용 |
| --- | --- |
| `analysis/2026-12-21/search-repeat-2/` | 기존 부하 집계와 목록·COUNT 진단 계획 |
| `search/eligibility-filter-baseline-2026-12-23/` | 최초 기준선과 JIT OFF 목록·COUNT 계획 |
| `analysis/2026-12-23/eligibility-filter-sql-ab/` | A/B 계획, 회차별 시간, 집합·페이지 동등성, 조건 묶음 분포 |
| `search/eligibility-filter-before-after-2026-12-23/` | 대표 페이지 비교와 메모리 부족 중단 기록 |
| `search/eligibility-filter-before-after-2026-12-23-resume/` | 최종 6회 원표본, `comparison-summary.json`, 실제 Hibernate SQL과 실행 계획 |
| `analysis/2026-12-23/eligibility-filter-residual-plans/` | B·C·D의 기본·좁은 조건 예상 계획 |
| `build/eligibility-filter-baseline-20261223/`, `build/eligibility-filter-join-in-20261223/` | 소스·JAR 비교와 이미지 식별 정보 |
