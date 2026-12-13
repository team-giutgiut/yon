"""Isolated snapshot-backed opportunity load runner. No Git commands or shared perf volumes."""
import argparse
import base64
import csv
import ctypes
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUT = ROOT / "perf-data" / "opportunity-load" / "standalone"
ENV = OUT / "env" / "standalone.env"
DUMP = ROOT / "perf-data" / "recommendation-remeasure" / "results" / "preparation" / "reco-ready-20261029.dump"
DUMP_SHA256 = "a6892b0320293859ccba2ea3c440e52a232b3dd3d2b1a0323891a4e858539449"
PROJECT = "yon-opportunity-load-standalone"
PG_VOLUME = PROJECT + "-pgdata"
GRADLE_VOLUME = PROJECT + "-gradle"
IMAGE = PROJECT + "-backend"
CASES = {
    "opp-single-search": "baseline", "opp-single-detail-anon-policy": "baseline",
    "opp-single-detail-member-policy": "baseline", "opp-single-detail-anon-training": "baseline",
    "opp-single-detail-member-training": "baseline", "opp-single-recommendation": "baseline",
    "opp-search-keyword": "search", "opp-search-filter": "search", "opp-search-deadline": "search",
    "opp-search-training": "search", "opp-search-eligibility": "search",
    "opp-detail-policy-anon-fixed": "detail", "opp-detail-policy-member-fixed": "detail",
    "opp-detail-policy-anon-varied": "detail", "opp-detail-policy-member-varied": "detail",
    "opp-detail-training-anon-fixed": "detail", "opp-detail-training-member-fixed": "detail",
    "opp-detail-training-anon-varied": "detail", "opp-detail-training-member-varied": "detail",
    **{f"opp-recommendation-s{i}": "recommendation" for i in range(1, 6)},
    "opp-mixed": "mixed",
}


def command(args, *, env=None, input_text=None, check=True, capture=False, cwd=HERE):
    return subprocess.run(args, cwd=cwd, env=env, input=input_text, text=True, encoding="utf-8",
                          capture_output=capture, check=check)


def env_values():
    if not ENV.is_file():
        raise RuntimeError(f"Run init first: {ENV}")
    values = {}
    for line in ENV.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        key, value = line.split("=", 1)
        if key in values or key not in {"OPP_IMAGE_TAG", "OPP_BUILD_ID", "OPP_DB_PASSWORD", "OPP_APP_DB_PASSWORD", "OPP_JWT_SECRET_KEY"}:
            raise RuntimeError("Invalid or duplicate standalone environment key")
        values[key] = value
    if not all(values.get(key) for key in ("OPP_IMAGE_TAG", "OPP_BUILD_ID", "OPP_DB_PASSWORD", "OPP_APP_DB_PASSWORD", "OPP_JWT_SECRET_KEY")):
        raise RuntimeError("Incomplete standalone environment")
    env = os.environ.copy()
    env.update(values)
    env["OPP_ENV_FILE"] = str(ENV)
    env["OPP_RUN_DIR"] = str(OUT / "_scratch")
    env["OPP_DATA_DIR"] = str(OUT / "data" / kst_day())
    env["OPP_TEST_DATE"] = kst_day()
    return env


def compose(env, *args, check=True, capture=False):
    return command(["docker", "compose", "--env-file", str(ENV), "-f", str(HERE / "compose.yaml"),
                    *args], env=env, check=check, capture=capture)


def kst_day():
    return datetime.now(ZoneInfo("Asia/Seoul")).date().isoformat()


def source_hash():
    h = hashlib.sha256()
    with DUMP.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def windows_available_bytes():
    if os.name != "nt":
        return None
    class MemoryStatus(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    *[(name, ctypes.c_ulonglong) for name in ("ullTotalPhys", "ullAvailPhys", "ullTotalPageFile",
                                                               "ullAvailPageFile", "ullTotalVirtual", "ullAvailVirtual",
                                                               "ullAvailExtendedVirtual")]]
    status = MemoryStatus()
    status.dwLength = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise RuntimeError("Could not read Windows available memory")
    return status.ullAvailPhys


def check_source():
    if not DUMP.is_file() or source_hash() != DUMP_SHA256:
        raise RuntimeError("Source dump missing or SHA-256 differs; source was not modified")


def preflight(env, minimum_gib=7):
    check_source()
    info = command(["docker", "info", "--format", "{{.NCPU}} {{.MemTotal}}"], capture=True).stdout.split()
    cpu, memory = int(info[0]), int(info[1])
    if cpu < 12 or memory < minimum_gib * 1024**3:
        raise RuntimeError(f"Docker resources too small: CPU={cpu}, memory={memory} bytes")
    available = windows_available_bytes()
    if available is not None and available < int(1.5 * 1024**3):
        raise RuntimeError(f"Windows available memory too low: {available} bytes (need 1.5GiB)")
    compose(env, "config", "--quiet")
    return {"docker_cpu": cpu, "docker_memory_bytes": memory, "windows_available_bytes": available}


def init():
    if ENV.exists():
        if "OPP_APP_DB_PASSWORD=" not in ENV.read_text(encoding="utf-8"):
            check_source()
            info = command(["docker", "info", "--format", "{{.NCPU}} {{.MemTotal}}"], capture=True).stdout.split()
            available = windows_available_bytes()
            if int(info[0]) < 12 or int(info[1]) < 7 * 1024**3 or \
               (available is not None and available < int(1.5 * 1024**3)):
                raise RuntimeError("Resources below standalone minimum; settings preserved")
            with ENV.open("a", encoding="utf-8") as output:
                output.write(f"OPP_APP_DB_PASSWORD={secrets.token_hex(24)}\n")
            ENV.chmod(0o600)
        print(f"Standalone environment already exists; preserved: {ENV}")
        preflight(env_values())
        return
    check_source()
    info = command(["docker", "info", "--format", "{{.NCPU}} {{.MemTotal}}"], capture=True).stdout.split()
    if int(info[0]) < 12 or int(info[1]) < 7 * 1024**3:
        raise RuntimeError("Docker needs at least 12 logical CPUs and 7GiB before creating standalone settings")
    available = windows_available_bytes()
    if available is not None and available < int(1.5 * 1024**3):
        raise RuntimeError("Windows needs at least 1.5GiB available before creating standalone settings")
    ENV.parent.mkdir(parents=True, exist_ok=True)
    values = (f"OPP_IMAGE_TAG=base\nOPP_BUILD_ID=local-{kst_day()}\n"
              f"OPP_DB_PASSWORD={secrets.token_hex(24)}\n"
              f"OPP_APP_DB_PASSWORD={secrets.token_hex(24)}\n"
              f"OPP_JWT_SECRET_KEY={base64.b64encode(secrets.token_bytes(64)).decode()}\n")
    with ENV.open("x", encoding="utf-8") as output:
        output.write(values)
    ENV.chmod(0o600)
    preflight(env_values())
    print(f"Initialized {ENV}; source dump SHA-256 verified")


def build(env):
    preflight(env)
    tag = env["OPP_IMAGE_TAG"]
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", tag):
        raise RuntimeError("Unsafe standalone image tag")
    stage = OUT / "build" / tag
    if stage.exists():
        raise RuntimeError(f"Build staging already exists; refusing to overwrite: {stage}")
    stage.mkdir(parents=True)
    shutil.copytree(ROOT / "backend", stage / "backend", ignore=shutil.ignore_patterns(
        ".gradle", "build", ".env", ".env.*", "docs"))
    shutil.copytree(ROOT / "contracts", stage / "contracts")
    shutil.copytree(ROOT / "database" / "scripts", stage / "database" / "scripts")
    command(["docker", "run", "--rm", "-v", f"{stage}:/src", "-v", f"{GRADLE_VOLUME}:/root/.gradle",
             "-w", "/src/backend", "eclipse-temurin:25-jdk", "java", "-Dorg.gradle.appname=gradlew",
             "-classpath", "gradle/wrapper/gradle-wrapper.jar", "org.gradle.wrapper.GradleWrapperMain",
             "bootJar", "-x", "test", "--no-daemon", "--console=plain"], env=env)
    command(["docker", "build", "-t", f"{IMAGE}:{env['OPP_IMAGE_TAG']}",
             "--label", f"yon.opportunity.build-id={env['OPP_BUILD_ID']}", str(stage / "backend")], env=env)
    print(f"Built isolated backend image from preserved staging: {stage}")


def psql(env, sql, *, capture=False, input_text=None):
    args = ["exec", "-T", "db", "psql", "-U", "postgres", "-d", "yon", "-v", "ON_ERROR_STOP=1"]
    if sql:
        args += ["-c", sql]
    return compose(env, *args, capture=capture) if input_text is None else command(
        ["docker", "compose", "--env-file", str(ENV), "-f", str(HERE / "compose.yaml"), *args],
        env=env, input_text=input_text, capture=capture)


def fingerprint(env):
    script = (HERE / "snapshot-fingerprint.sql").read_text(encoding="utf-8")
    return psql(env, None, capture=True, input_text=script).stdout


def restore(env):
    preflight(env)
    exists = command(["docker", "volume", "inspect", PG_VOLUME], check=False, capture=True)
    if exists.returncode == 0:
        raise RuntimeError(f"Dedicated DB volume already exists; refusing to overwrite: {PG_VOLUME}")
    (OUT / "_scratch" / "jfr").mkdir(parents=True, exist_ok=True)
    compose(env, "up", "-d", "--wait", "db")
    compose(env, "exec", "-T", "db", "pg_restore", "-U", "postgres", "-d", "yon",
            "--no-owner", "--no-acl", "--exit-on-error", "--single-transaction", "/snapshot/source.dump")
    psql(env, "CREATE EXTENSION IF NOT EXISTS pg_stat_statements;")
    evidence = fingerprint(env)
    snapshot_dir = OUT / "snapshot"
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    (snapshot_dir / "fingerprint.txt").write_text(evidence, encoding="utf-8")
    expected = ("8a5f100a966c4892f669bf759de4f67a", "829fbd4b3f01bfa08b2f6480e0c42a03",
                "d43fa9b4fd809f224db4aebaf23a5642", "7822a64b0440053845265fc8c1e90500",
                "a01bad4fc9bebc368274b2a78fdf7233", "c6232e703b5b9e4eef3644159ffadb6d")
    if not all(item in evidence for item in expected):
        raise RuntimeError("Restored snapshot fingerprint counts differ; evidence preserved")
    psql(env, "ANALYZE;")
    (snapshot_dir / "manifest.json").write_text(json.dumps({"source": str(DUMP),
        "sha256": DUMP_SHA256, "restored_at": datetime.now(ZoneInfo("Asia/Seoul")).isoformat(),
        "postgres": "16.14", "source_date": "2026-10-29", "project": PROJECT}, indent=2), encoding="utf-8")
    print("Restored isolated DB, checked fingerprint counts, and ran ANALYZE")


def provision(env):
    preflight(env)
    if not (OUT / "snapshot" / "manifest.json").is_file():
        raise RuntimeError("Restore the isolated snapshot first")
    compose(env, "up", "-d", "--wait", "db")
    role_count = compose(env, "exec", "-T", "db", "psql", "-U", "postgres", "-d", "yon",
                         "-At", "-c", "select count(*) from pg_roles where rolname='application_user'",
                         capture=True).stdout.strip()
    if role_count != "0":
        raise RuntimeError("Dedicated application_user already exists; refusing to change credentials or grants")
    password = env["OPP_APP_DB_PASSWORD"]
    if not re.fullmatch(r"[0-9a-f]{48}", password):
        raise RuntimeError("Invalid generated application DB password")
    sql = f"""BEGIN;
CREATE ROLE application_user LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD '{password}';
GRANT CONNECT ON DATABASE yon TO application_user;
REVOKE CREATE ON DATABASE yon FROM PUBLIC, application_user;
REVOKE ALL ON SCHEMA public FROM PUBLIC, application_user;
REVOKE ALL ON SCHEMA notification FROM PUBLIC, application_user;
GRANT USAGE ON SCHEMA application TO application_user;
GRANT SELECT ON ALL TABLES IN SCHEMA application TO application_user;
GRANT SELECT ON ALL SEQUENCES IN SCHEMA application TO application_user;
COMMIT;
"""
    psql(env, None, input_text=sql)
    print("Provisioned read-only application_user in isolated database")


def schema_compat(env):
    preflight(env)
    if not (OUT / "snapshot" / "manifest.json").is_file():
        raise RuntimeError("Restore the isolated snapshot first")
    compose(env, "up", "-d", "--wait", "db")
    exists = compose(env, "exec", "-T", "db", "psql", "-U", "postgres", "-d", "yon",
                     "-At", "-c", "select to_regclass('application.kakao_unlink_tasks') is not null",
                     capture=True).stdout.strip()
    if exists != "f":
        raise RuntimeError("Compatibility table already exists or DB state is unexpected")
    psql(env, None, input_text=(HERE / "schema-compat.sql").read_text(encoding="utf-8"))
    print("Applied documented compatibility table to isolated database")


def cohort_compat(env):
    preflight(env)
    snapshot_dir = OUT / "snapshot"
    if not (snapshot_dir / "manifest.json").is_file():
        raise RuntimeError("Restore the isolated snapshot first")
    overlay = snapshot_dir / "cohort-overlay.json"
    if overlay.exists():
        raise RuntimeError("Cohort overlay already recorded; refusing to repeat")
    compose(env, "up", "-d", "--wait", "db")
    before = fingerprint(env)
    psql(env, None, input_text=(HERE / "cohort-compat.sql").read_text(encoding="utf-8"))
    after = fingerprint(env)
    if before == after:
        raise RuntimeError("S3 cohort update did not change the fingerprint")
    overlay.write_text(json.dumps({"date": kst_day(), "user": "S3", "field": "DETAIL_CATEGORY",
        "previous": "항공기제작", "current": "에너지·자원", "fingerprint_before": before,
        "fingerprint_after": after}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Applied and recorded S3 rare-interest overlay in isolated database: {overlay}")


def backend_start(env):
    if not (OUT / "snapshot" / "manifest.json").is_file():
        raise RuntimeError("Restore and validate snapshot first")
    Path(env["OPP_RUN_DIR"], "jfr").mkdir(parents=True, exist_ok=True)
    compose(env, "up", "-d", "--wait", "db", "backend")
    running = set(compose(env, "ps", "--status", "running", "--services", capture=True).stdout.split())
    if running != {"db", "backend"}:
        raise RuntimeError(f"Unexpected running services: {sorted(running)}")


def prepare(env):
    preflight(env)
    backend_start(env)
    try:
        command([sys.executable, str(HERE / "prepare.py"), "prepare"], env=env)
    finally:
        compose(env, "stop", "-t", "60", "backend")


def verify(env):
    if not Path(env["OPP_DATA_DIR"], "opportunity-cases.json").is_file():
        raise RuntimeError("Prepare current-date cases first")
    command([sys.executable, str(HERE / "prepare.py"), "verify"], env=env)


def sample(env, run_dir, stop):
    with (run_dir / "docker_stats.csv").open("w", newline="", encoding="utf-8") as ds, \
         (run_dir / "pg_activity.csv").open("w", newline="", encoding="utf-8") as pg:
        dw = csv.writer(ds); pw = csv.writer(pg)
        dw.writerow(("ts", "container", "cpu_pct", "mem_used", "mem_limit", "mem_pct"))
        pw.writerow(("ts", "active", "idle_in_tx", "waiting_lock", "total", "pending_normalization", "top_wait"))
        while not stop.is_set():
            now = int(time.time())
            stats = command(["docker", "stats", "--no-stream", "--format",
                             "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}|{{.MemPerc}}"], check=False, capture=True)
            for line in stats.stdout.splitlines():
                parts = line.split("|")
                if len(parts) == 4 and parts[0].startswith(PROJECT + "-") and " / " in parts[2]:
                    used, limit = parts[2].split(" / ", 1)
                    dw.writerow((now, parts[0], parts[1].rstrip("%"), used, limit, parts[3].rstrip("%")))
            query = "select count(*) filter (where state='active'),count(*) filter (where state like 'idle in transaction%'),count(*) filter (where wait_event_type='Lock'),count(*),0,'' from pg_stat_activity where backend_type='client backend'"
            result = compose(env, "exec", "-T", "db", "psql", "-U", "postgres", "-d", "yon",
                             "-At", "-F", "|", "-c", query, check=False, capture=True)
            if result.returncode == 0 and result.stdout.strip():
                pw.writerow((now, *result.stdout.strip().split("|")))
            ds.flush(); pg.flush()
            stop.wait(2)


def resource_state(env, path):
    records = {}
    for service in ("db", "backend"):
        cid = compose(env, "ps", "-a", "-q", service, capture=True).stdout.strip()
        if not cid:
            records[service] = {"container_missing": True}
            continue
        details = command(["docker", "inspect", "--format", "{{json .HostConfig}}", cid], capture=True).stdout
        state = command(["docker", "inspect", "--format", "{{json .State}}", cid], capture=True).stdout
        cgroup = command(["docker", "exec", cid, "sh", "-c",
                          "cat /sys/fs/cgroup/memory.swap.current; cat /sys/fs/cgroup/memory.events"],
                         check=False, capture=True)
        host = json.loads(details); current = json.loads(state)
        records[service] = {"memory_limit_bytes": host.get("Memory"), "memory_swap_limit_bytes": host.get("MemorySwap"),
                            "cpuset": host.get("CpusetCpus"), "oom_killed": current.get("OOMKilled"),
                            "cgroup_memory": cgroup.stdout.strip()}
    path.write_text(json.dumps(records, indent=2), encoding="utf-8")


def run_case(env, case, *, rate, duration, warmup, iterations, run_number):
    if case not in CASES:
        raise RuntimeError(f"Unknown opportunity scenario: {case}")
    preflight(env)
    data = Path(env["OPP_DATA_DIR"])
    if not (data / "opportunity-cases.json").is_file():
        raise RuntimeError("Prepare current-date cases first")
    group = CASES[case]
    case_label = case if group == "baseline" else f"{case}--r{str(rate).replace('.', 'p')}"
    run_dir = OUT / group / case_label / env["OPP_IMAGE_TAG"] / f"run-{run_number:02d}"
    run_dir.mkdir(parents=True, exist_ok=False)
    (run_dir / "jfr").mkdir()
    env = env.copy(); env["OPP_RUN_DIR"] = str(run_dir)
    info = preflight(env)
    meta = {"environment": "standalone-snapshot-local", "scenario": case_label, "case": case,
            "group": group, "run": run_number, "version": env["OPP_IMAGE_TAG"], "project": PROJECT,
            "test_date": env["OPP_TEST_DATE"], "source_dump_sha256": DUMP_SHA256,
            "target_rps": rate, "warmup": warmup, "duration": duration, **info, "k6_exit": None}
    image_id = command(["docker", "image", "inspect", "--format", "{{.Id}}",
                        f"{IMAGE}:{env['OPP_IMAGE_TAG']}"], capture=True).stdout.strip()
    active = command(["docker", "ps", "--format", "{{.Names}}|{{.Image}}"], capture=True).stdout.splitlines()
    meta["image_id"] = image_id
    meta["other_postgres_running"] = any("postgres" in line.lower() and not line.startswith(PROJECT + "-")
                                         for line in active)
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    backend_start(env)
    stop = threading.Event()
    sampler = None
    try:
        verify(env)
        before = fingerprint(env)
        (run_dir / "fingerprint_before.txt").write_text(before, encoding="utf-8")
        resource_state(env, run_dir / "resources_before.json")
        psql(env, "SELECT pg_stat_statements_reset(); SELECT pg_stat_reset();")
        sampler = threading.Thread(target=sample, args=(env, run_dir, stop), daemon=True)
        sampler.start()
        script = "single.js" if group == "baseline" else group + ".js"
        extra = ["-e", f"OPP_CASE={case_label}", "-e", f"OPP_RATE={rate}",
                 "-e", f"MAIN_DUR={duration}", "-e", f"OPP_WARMUP_DUR={warmup}",
                 "-e", f"OPP_SINGLE_ITERATIONS={iterations}", "-e", "OPP_SINGLE_WARMUPS=2"]
        with (run_dir / "k6.log").open("w", encoding="utf-8") as output:
            result = subprocess.run(["docker", "compose", "--env-file", str(ENV), "-f", str(HERE / "compose.yaml"),
                "--profile", "tools", "run", "--rm", "-T", *extra, "k6", "run", "--quiet",
                "--summary-export", "/out/k6-summary.json", "--out", "csv=/out/k6.csv.gz",
                f"scenarios/opportunity/{script}"], cwd=HERE, env=env, stdout=output, stderr=subprocess.STDOUT)
        meta["k6_exit"] = result.returncode
    finally:
        stop.set()
        if sampler:
            sampler.join(timeout=15)
        after = fingerprint(env)
        (run_dir / "fingerprint_after.txt").write_text(after, encoding="utf-8")
        meta["data_unchanged"] = (run_dir / "fingerprint_before.txt").is_file() and \
            after == (run_dir / "fingerprint_before.txt").read_text(encoding="utf-8")
        resource_state(env, run_dir / "resources_after.json")
        statistics = {
            "pg_stat_statements.tsv": "select total_exec_time,calls,mean_exec_time,max_exec_time,rows,shared_blks_hit,shared_blks_read,blk_read_time+blk_write_time,regexp_replace(query,'\\s+',' ','g') from pg_stat_statements order by total_exec_time desc limit 60",
            "pg_tables.tsv": "select relname,seq_scan,seq_tup_read,idx_scan,n_tup_ins,n_tup_upd,n_tup_del,n_dead_tup,autovacuum_count,autoanalyze_count from pg_stat_user_tables where schemaname='application' order by seq_tup_read desc",
        }
        for filename, query in statistics.items():
            result = compose(env, "exec", "-T", "db", "psql", "-U", "postgres", "-d", "yon",
                             "-At", "-F", "\t", "-c", query, check=False, capture=True)
            (run_dir / filename).write_text(result.stdout if result.returncode == 0 else result.stderr,
                                            encoding="utf-8")
        for service in ("db", "backend"):
            logs = compose(env, "logs", "--no-color", service, check=False, capture=True)
            (run_dir / f"{service}.log").write_text(logs.stdout, encoding="utf-8")
        compose(env, "stop", "-t", "60", "backend")
        (run_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        if (run_dir / "k6.csv.gz").is_file():
            command([sys.executable, str(HERE / "analysis" / "summarize.py"), str(run_dir)], check=False)
    if meta["k6_exit"] != 0:
        raise RuntimeError(f"k6 failed for {case}; original output preserved at {run_dir}")
    if not meta["data_unchanged"]:
        raise RuntimeError(f"Snapshot data changed during {case}; evidence preserved at {run_dir}")
    print(f"Completed {case}; original output: {run_dir}")


def wait_for_smoke_resources(env):
    deadline = time.monotonic() + 300
    while True:
        try:
            preflight(env)
            available = windows_available_bytes()
            if available is None or available >= int(1.75 * 1024**3):
                return
            if time.monotonic() >= deadline:
                raise RuntimeError(f"Windows available memory lacks smoke margin: {available} bytes")
            print(f"Waiting for 1.75GiB Windows smoke margin: {available} bytes", flush=True)
            time.sleep(15)
        except RuntimeError as error:
            if "Windows available memory too low" not in str(error) or time.monotonic() >= deadline:
                raise
            print(f"Waiting for Windows memory before next smoke case: {error}", flush=True)
            time.sleep(15)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "build", "restore", "provision", "schema-compat", "cohort-compat", "prepare", "verify", "smoke", "run", "report", "down"))
    parser.add_argument("--case", choices=sorted(CASES))
    parser.add_argument("--rate", type=float, default=1)
    parser.add_argument("--duration", default="3m")
    parser.add_argument("--warmup", default="1m")
    parser.add_argument("--iterations", type=int, default=20)
    parser.add_argument("--run", type=int, default=1)
    parser.add_argument("--group", choices=("baseline", "search", "detail", "recommendation", "mixed"))
    args = parser.parse_args()
    if args.action == "init":
        init(); return
    env = env_values()
    if args.action == "build":
        build(env)
    elif args.action == "restore":
        restore(env)
    elif args.action == "provision":
        provision(env)
    elif args.action == "schema-compat":
        schema_compat(env)
    elif args.action == "cohort-compat":
        cohort_compat(env)
    elif args.action == "prepare":
        prepare(env)
    elif args.action == "verify":
        backend_start(env)
        try: verify(env)
        finally: compose(env, "stop", "-t", "60", "backend")
    elif args.action == "smoke":
        for case in ("opp-single-search", "opp-search-keyword", "opp-detail-policy-anon-fixed",
                     "opp-detail-training-member-fixed", "opp-recommendation-s1", "opp-recommendation-s2",
                     "opp-recommendation-s3", "opp-recommendation-s4", "opp-recommendation-s5", "opp-mixed"):
            group = CASES[case]
            label = case if group == "baseline" else f"{case}--r1"
            prior = OUT / group / label / env["OPP_IMAGE_TAG"] / "run-01" / "meta.json"
            if prior.is_file():
                recorded = json.loads(prior.read_text(encoding="utf-8"))
                if recorded.get("k6_exit") == 0 and recorded.get("data_unchanged") is True:
                    print(f"Preserved completed smoke case: {case}", flush=True)
                    continue
                raise RuntimeError(f"Existing smoke record needs review before retry: {prior}")
            wait_for_smoke_resources(env)
            run_case(env, case, rate=1, duration="10s", warmup="5s", iterations=20, run_number=1)
    elif args.action == "run":
        if not args.case or args.rate <= 0 or args.run < 1 or args.iterations < 1:
            parser.error("run requires --case and positive rate/run/iterations")
        run_case(env, args.case, rate=args.rate, duration=args.duration,
                 warmup=args.warmup, iterations=args.iterations, run_number=args.run)
    elif args.action == "report":
        if not args.group:
            parser.error("report requires --group")
        command([sys.executable, str(HERE / "analysis" / "report.py"), str(OUT / args.group)])
    elif args.action == "down":
        compose(env, "stop", "-t", "60", "backend", "db")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, subprocess.CalledProcessError, OSError) as error:
        raise SystemExit(str(error)) from error
