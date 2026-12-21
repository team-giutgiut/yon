"""Build read-only k6 cases from the restored, isolated recommendation snapshot."""
import base64
import csv
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
DATA = Path(os.environ["OPP_DATA_DIR"])
BASE = os.environ.get("OPP_BASE_URL", "http://127.0.0.1:18082")
TODAY = datetime.now(ZoneInfo("Asia/Seoul")).date().isoformat()
EXPECTED_DATE = os.environ["OPP_TEST_DATE"]
KAKAO_IDS = {"S1": 9100000001, "S2": 9100000002, "S3": 9100000003,
             "S4": 9100000004, "S5": 9100000005}


def psql(query):
    cmd = ["docker", "compose", "--env-file", os.environ["OPP_ENV_FILE"],
           "-f", str(HERE / "compose.yaml"), "exec", "-T", "db", "psql",
           "-U", "postgres", "-d", "yon", "-At", "-F", "|", "-v", "ON_ERROR_STOP=1", "-c", query]
    result = subprocess.run(cmd, text=True, capture_output=True, check=True)
    return [line.split("|") for line in result.stdout.splitlines() if line]


def token(user_id):
    key = base64.b64decode(os.environ["OPP_JWT_SECRET_KEY"])
    now = int(time.time())
    header = {"typ": "JWT", "alg": "HS512"}
    payload = {"jti": str(uuid.uuid4()), "iss": "yon", "iat": now,
               "exp": now + 30 * 86400, "sub": str(user_id), "role": "USER",
               "token_type": "ACCESS", "session_id": f"perf-{user_id}"}
    b64 = lambda obj: base64.urlsafe_b64encode(json.dumps(obj, separators=(",", ":")).encode()).rstrip(b"=").decode()
    signing = b64(header) + "." + b64(payload)
    signature = base64.urlsafe_b64encode(hmac.new(key, signing.encode(), hashlib.sha512).digest()).rstrip(b"=").decode()
    return signing + "." + signature


def get(path, access_token=None):
    headers = {"Accept": "application/json"}
    if access_token:
        headers["Cookie"] = "access_token=" + access_token
    request = urllib.request.Request(BASE + path, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            if response.status != 200:
                raise RuntimeError(f"GET {path}: HTTP {response.status}")
            return json.load(response)
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"GET {path}: HTTP {error.code}") from error


def search(query, access_token=None):
    result = get("/api/opportunities?" + query, access_token)
    if not isinstance(result, dict) or not isinstance(result.get("content"), list):
        raise RuntimeError(f"Invalid search response: {query}")
    return result


def write_csv(name, header, rows):
    with (DATA / name).open("w", newline="", encoding="utf-8") as output:
        writer = csv.writer(output)
        writer.writerow(header)
        writer.writerows(rows)


def users_from_snapshot():
    rows = psql("select kakao_id,id from application.users order by kakao_id")
    actual = {int(k): int(v) for k, v in rows}
    if set(actual) != set(KAKAO_IDS.values()) | {9100000011, 9100000012, 9100000013, 9100000014}:
        raise RuntimeError("Snapshot users differ from the nine documented synthetic accounts; stop to review privacy")
    if psql("select count(*) from application.users where email is not null or nickname is not null")[0][0] != "0":
        raise RuntimeError("Snapshot contains a non-null user email or nickname; stop to review privacy")
    return {name: {"userId": actual[kakao], "token": token(actual[kakao])}
            for name, kakao in KAKAO_IDS.items()}


def fresh_counts(people):
    ids = ",".join(str(person["userId"]) for person in people.values())
    rows = psql("select p.user_id,count(r.id) filter (where r.profile_version=p.profile_version "
                "and r.rule_version='4' and (r.valid_until is null or r.valid_until > "
                f"date '{EXPECTED_DATE}')) from application.eligibility_profiles p "
                "left join application.eligibility_set_results r on r.user_id=p.user_id "
                f"where p.user_id in ({ids}) group by p.user_id order by p.user_id")
    return {int(user_id): int(count) for user_id, count in rows}


def prepare():
    if DATA.exists():
        raise RuntimeError(f"Case data already exists; refusing to overwrite: {DATA}")
    people = users_from_snapshot()
    counts = fresh_counts(people)
    interest_rows = psql("select u.kakao_id,count(i.user_id) from application.users u "
                         "left join application.user_interests i on i.user_id=u.id "
                         "group by u.kakao_id")
    interest_counts = {int(kakao): int(count) for kakao, count in interest_rows}
    if any(interest_counts.get(KAKAO_IDS[name], -1) != 0 for name in ("S1", "S4", "S5")) or \
       any(interest_counts.get(KAKAO_IDS[name], 0) < 1 for name in ("S2", "S3")):
        raise RuntimeError("Snapshot interest cohorts S1-S5 differ from preparation record")
    hidden = psql("select count(*) from application.user_opportunity_preferences "
                  f"where user_id={people['S5']['userId']} and is_hidden=true")[0][0]
    if int(hidden) != 20570:
        raise RuntimeError(f"S5 hidden count differs from documented snapshot: {hidden}")
    rec_counts = {}
    invalid_cohorts = []
    for name, person in people.items():
        recs = get("/api/users/me/recommendations", person["token"])
        count = len(recs) if isinstance(recs, list) else None
        rec_counts[name] = count
        if count is None or count > 5 or (name == "S4") != (count == 0):
            invalid_cohorts.append(f"{name}: recommendation count={count}")
        fresh = counts.get(person["userId"], 0)
        if (name == "S4" and fresh != 0) or (name != "S4" and fresh < 1):
            invalid_cohorts.append(f"{name}: fresh eligibility count={fresh}")
    diagnostic = {"date": EXPECTED_DATE, "recommendationCounts": rec_counts,
                  "freshEligibilityCounts": {name: counts.get(person["userId"], 0)
                                             for name, person in people.items()},
                  "invalidCohorts": invalid_cohorts}
    diagnostic_dir = DATA.parents[1] / "analysis" / "preparation"
    diagnostic_dir.mkdir(parents=True, exist_ok=True)
    diagnostic_file = diagnostic_dir / (datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y%m%dT%H%M%S%f") + ".json")
    diagnostic_file.write_text(json.dumps(diagnostic, ensure_ascii=False, indent=2), encoding="utf-8")
    if invalid_cohorts:
        raise RuntimeError("Current-date recommendation cohorts invalid: " + "; ".join(invalid_cohorts))

    pools = {}
    for kind in ("YOUTH_POLICY", "VOCATIONAL_TRAINING"):
        rows = psql("select o.id from application.opportunities o where o.opportunity_type='" + kind + "' "
                    "and o.current_version_id is not null order by o.id limit 500")
        ids = [int(row[0]) for row in rows]
        if len(ids) < 10:
            raise RuntimeError(f"Too few {kind} detail IDs: {len(ids)}")
        for opportunity_id in (ids[0], ids[-1]):
            detail = get(f"/api/opportunities/{opportunity_id}")
            if detail.get("type") != kind or detail.get("opportunityId") != opportunity_id:
                raise RuntimeError(f"Invalid {kind} detail: {opportunity_id}")
        pools[kind] = ids

    first = search("type=YOUTH_POLICY&size=20")
    keyword = None
    for item in first["content"]:
        for word in re.findall(r"[^\W\d_]{2,12}", item.get("title") or ""):
            if search("keyword=" + urllib.parse.quote(word) + "&size=1")["totalElements"] > 0:
                keyword = word
                break
        if keyword:
            break
    if not keyword:
        raise RuntimeError("No populated keyword in current snapshot")

    composite = None
    for status in ("OPEN", "ALWAYS_OPEN"):
        page = search(f"type=YOUTH_POLICY&applicationStatus={status}&size=100")
        for item in page["content"]:
            detail = get(f"/api/opportunities/{item['opportunityId']}")
            category = item.get("category")
            for region in detail.get("regions") or []:
                if category and region.get("code"):
                    query = (f"type=YOUTH_POLICY&applicationStatus={status}&region="
                             + urllib.parse.quote(region["code"]) + "&category="
                             + urllib.parse.quote(category) + "&size=20")
                    if search(query)["totalElements"] > 0:
                        composite = query
                        break
            if composite:
                break
        if composite:
            break
    if not composite:
        raise RuntimeError("No populated current-date policy status/region/category filter")

    queries = {
        "keyword": "keyword=" + urllib.parse.quote(keyword) + "&sort=RELEVANCE&size=20",
        "filter": composite,
        "deadline": "type=YOUTH_POLICY&sort=DEADLINE_PRIORITY&size=20",
        "training": "type=VOCATIONAL_TRAINING&sort=START_DATE_ASC&size=20",
        "eligibility": "eligibilityStatuses=ELIGIBLE,POSSIBLY_ELIGIBLE&size=20",
    }
    search_counts = {name: search(query, people["S1"]["token"] if name == "eligibility" else None)["totalElements"]
                     for name, query in queries.items()}
    if any(value < 1 for value in search_counts.values()):
        raise RuntimeError(f"Current-date search case is empty: {search_counts}")

    DATA.mkdir(parents=True)
    write_csv("opportunity-users.csv", ("scenario", "userId", "token"),
              ((name, person["userId"], person["token"]) for name, person in people.items()))
    write_csv("users.csv", ("userId", "token"),
              ((person["userId"], person["token"]) for person in people.values()))
    write_csv("opportunities.csv", ("id", "type"),
              ((opportunity_id, kind) for kind, ids in pools.items() for opportunity_id in ids))
    write_csv("keywords.csv", ("keyword",), ((keyword,),))
    chosen = urllib.parse.parse_qs(composite)
    write_csv("regions.csv", ("code", "level"), ((chosen["region"][0], "selected"),))
    write_csv("categories.csv", ("category", "subCategory"),
              ((chosen["category"][0].replace(",", " "), ""),))
    with (DATA / "opportunity-cases.json").open("w", encoding="utf-8") as output:
        json.dump({"date": EXPECTED_DATE, "queries": queries, "searchCounts": search_counts,
                   "ids": pools, "recommendationCounts": rec_counts}, output, ensure_ascii=False, indent=2)
    print(json.dumps({"date": EXPECTED_DATE, "searchCounts": search_counts,
                      "recommendationCounts": rec_counts, "detailIds": {k: len(v) for k, v in pools.items()}},
                     ensure_ascii=False))


def verify():
    cases = json.loads((DATA / "opportunity-cases.json").read_text(encoding="utf-8"))
    with (DATA / "opportunity-users.csv").open(newline="", encoding="utf-8") as source:
        people = {row["scenario"]: row for row in csv.DictReader(source)}
    for name, person in people.items():
        recs = get("/api/users/me/recommendations", person["token"])
        if not isinstance(recs, list) or len(recs) != cases["recommendationCounts"][name]:
            raise RuntimeError(f"{name}: recommendation count changed")
    for name, query in cases["queries"].items():
        page = search(query, people["S1"]["token"] if name == "eligibility" else None)
        if page["totalElements"] != cases["searchCounts"][name]:
            raise RuntimeError(f"{name}: search result count changed")
    print("Current-date cases verified")


if __name__ == "__main__":
    if TODAY != EXPECTED_DATE:
        raise SystemExit(f"KST date differs from prepared date: {TODAY} != {EXPECTED_DATE}")
    {"prepare": prepare, "verify": verify}[sys.argv[1]]()
