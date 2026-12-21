# 독립 검색·상세·추천 k6 환경

이 디렉터리의 실행기는 기존 `perf/run.sh`, 팀원 Compose, 개발 DB, 기존 측정 볼륨을 사용하지 않는다. 실행 프로젝트는 `yon-opportunity-load-standalone`, DB 볼륨은 `yon-opportunity-load-standalone-pgdata`, backend 포트는 `127.0.0.1:18082`다. PostgreSQL 16.14, backend, 일시적인 k6만 실행한다. data-service·notification-service·ext-mock·Read Replica·frontend는 Compose에 없다.

새 측정에는 이 디렉터리의 `run.py`와 `k6/`만 사용한다. 기존 팀원 환경의 설정·결과는 보존한다.

## 데이터와 날짜

원본은 `perf-data/recommendation-remeasure/results/preparation/reco-ready-20261029.dump`이다. 실행기가 SHA-256 `a6892b0320293859ccba2ea3c440e52a232b3dd3d2b1a0323891a4e858539449`를 검사하고 DB 컨테이너에 **읽기 전용**으로 마운트한다. 2026-11-24 시험 복원 기록에는 공고 140,657건, 합성 사용자 9명, 판정 14,536건, S5 숨김 20,570건과 분류 5,416행이 있다. 새 DB 복원 직후 기록된 지문과 비교하고 `ANALYZE`를 실행한다. 원본과 기존 결과는 쓰거나 삭제하지 않는다.

현재 backend의 검색·상세·추천은 KST 실제 날짜를 사용한다. 이전 MockMvc의 2026-10-30 날짜 고정은 일반 서버에 적용되지 않는다. 따라서 현재 날짜에 기존 모집 기간·판정 유효기간이 맞는지 `prepare`가 API로 확인한다. S1·S2·S3·S5의 추천 또는 검색 필터가 비면 **중단**한다. 테스트 날짜를 운영 코드에서 가짜로 바꾸거나 기존 공고를 자동 변경하지 않는다. S4는 빈 추천을 유지해야 한다. 추가 사용자나 판정 갱신은 이 검증 결과를 확인한 뒤 전용 DB에 한정해 별도로 설계한다.

## 자원 예산

DB는 CPU 4–5·메모리 2GiB, backend는 CPU 0–1·메모리 1400MiB/힙 960MiB, k6는 CPU 8–11·메모리 1GiB다. 컨테이너 제한 합계는 약 4.4GiB이며 Docker·WSL·파일 캐시·기존 개발 컨테이너가 추가로 필요하다. 8GB WSL2 설정은 Docker에 대략 7GiB 이상 보이는지 확인한 뒤 사용한다. 실행기는 Docker 논리 CPU 12개·메모리 7GiB 이상, Windows에서는 가용 메모리 1.5GiB 이상을 검사한다. 기존 개발 DB 상태도 실행 전에 확인한다. 이 조건 통과는 안정성을 보증하지 않는다. 빌드는 backend·contracts·database/scripts의 전용 복사본(`standalone/build/<image-tag>/`)에서 별도 Gradle 볼륨으로 순차 수행한다. 기존 `backend/build`에는 쓰지 않는다. 같은 태그의 빌드 복사본이 있으면 덮어쓰지 않고 중단한다.

## 실행 절차

아래 명령은 **새 전용 환경을 처음 만드는 경우**의 순서다. Python 3.11 이상과 Docker Compose v2가 필요하다. 명령은 저장소 루트에서 실행한다. 이미 생성된 빌드 복사본·DB 볼륨·사례 파일은 덮어쓰지 않으므로 현재 환경에 처음부터 다시 실행하지 않는다.

```powershell
python perf/opportunity-load/run.py init
python perf/opportunity-load/run.py build
python perf/opportunity-load/run.py restore
python perf/opportunity-load/run.py provision
python perf/opportunity-load/run.py schema-compat
python perf/opportunity-load/run.py cohort-compat
python perf/opportunity-load/run.py prepare
python perf/opportunity-load/run.py smoke
python perf/opportunity-load/run.py run --case opp-search-keyword --rate 1 --duration 3m --run 1
python perf/opportunity-load/run.py report --group search
python perf/opportunity-load/run.py down
```

`init`은 `perf-data/opportunity-load/standalone/env/standalone.env`를 새로 만들며 기존 값을 덮어쓰지 않는다. 이전 형식의 전용 설정에는 backend용 DB 비밀번호만 추가한다. `restore`는 **전용 DB 볼륨이 이미 있으면 중단**하며 초기화·삭제 명령을 제공하지 않는다. `provision`은 복원된 전용 DB에만 읽기 전용 `application_user`와 필요한 스키마 권한을 만든다. 현재 backend가 `database-boundary` 프로필을 강제하므로 이 단계가 필요하다. 10월 스냅샷에 없는 `kakao_unlink_tasks`는 `schema-compat`가 전용 DB에만 생성한다. backend의 `ddl-auto=validate`는 계속 유지한다. `cohort-compat`는 오늘의 추천 후보가 0건인 S3의 드문 관심 코드 한 건만 전용 DB에서 조정하고 변경 전후 지문을 `snapshot/cohort-overlay.json`에 기록한다. 원본 스냅샷과 공고 데이터는 변경하지 않는다. `prepare`는 현재 KST 날짜별 `standalone/data/YYYY-MM-DD/`에 사례와 토큰을 만들고 이미 있으면 중단한다. 다음 날에는 기존 토큰·사례를 재사용하지 않는다. 각 회차의 합성 데이터 지문을 전후 대조해 데이터 변화 시 실패한다. 다만 DB 캐시는 회차 사이에 남으므로 개선 전후 비교 시 실행 순서와 워밍업을 동일하게 맞춰야 한다. `smoke`는 짧은 워밍업과 낮은 도착률의 기능 점검이며 최종 기준선이 아니다.

2026-12-13 최초 검증에서는 전용 DB 복원과 backend 스키마 검증, S1~S5 및 검색·상세 사례 준비, 10개 스모크 사례가 완료됐다. 해당 날짜의 내부 `report.md`와 CSV는 **스모크 기록**이며 최종 성능 기준선이 아니다. Windows 가용 메모리는 사례 사이에 1.5GiB 아래로 반복 하락했으므로 `smoke`는 1.75GiB 여유가 회복될 때까지 최대 5분 기다린다. 이미 정상 완료된 스모크 회차는 다시 실행하지 않는다. 다음 날짜에는 현재 날짜의 추천·검색 사례를 다시 준비하고 검증해야 하며, 기존 날짜의 토큰 파일을 그대로 사용하지 않는다.

단일 사용자, 검색, 상세, 추천, 혼합 사례는 `k6/scenarios/opportunity/`에 있다. 각 회차의 원자료는 `perf-data/opportunity-load/standalone/{baseline,search,detail,recommendation,mixed}/<case>/<image-tag>/run-NN/`에 저장한다. k6 CSV·요약, HTTP check 실패, Docker CPU·메모리, DB 연결·대기, 컨테이너 메모리·swap·OOM, PostgreSQL 통계와 backend JFR을 함께 본다. 부하 발생기 포화·OOM·지속적인 swap이 있으면 서버 처리 한계로 해석하지 않는다.

복원 후 backend는 `ddl-auto=validate`로만 시작한다. 스키마 검증이 실패하면 전용 DB에 필요한 SQL을 검토하기 전까지 측정을 진행하지 않는다. 원본 스냅샷과 기존 성능 원자료는 계속 보존한다. 최종 측정 결과 문서는 실제 측정 후 `backend/docs/performance/opportunity-load/RESULT.md`에 작성한다.
