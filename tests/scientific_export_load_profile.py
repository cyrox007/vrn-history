"""Loopback Gunicorn profile for the existing scientific-export CI fixture."""
import json
import os
import re
import resource
import socket
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from pathlib import Path
from statistics import median
from threading import Barrier, Event, Thread
from time import monotonic_ns, perf_counter, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from PIL import Image, ImageDraw

from app import create_app
from components.models import Article
from database import SessionFactory, engine
from setting import config


OUT = Path("artifacts/source-directory")
ARTICLE = "/article/source-ci-article-000"
ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = Path(os.environ.get("SCIENTIFIC_EXPORT_PROFILE_APP_ROOT", ROOT)).resolve()
PROFILE_NAME = os.environ.get("SCIENTIFIC_EXPORT_PROFILE_NAME", "head")
FAULT_HEADER = "X-CI-Scientific-Export"
SYNC = {"workers": 4, "threads": 1, "worker_class": "sync", "timeout_s": 60}
EXPORT = {"workers": 2, "threads": 1, "worker_class": "sync", "timeout_s": 18, "backlog": 8}
ORDINARY = (("article", None), ("search", None), ("catalog", None), ("article", None))
PUBLIC_ROUTES = {
    "article": ARTICLE,
    "search": "/search?" + "q=" + quote("Приёмка"),
    "catalog": "/sources/",
}


def require_ci():
    url = engine.url
    if (os.environ.get("RUN_SOURCE_BROWSER_CI") != "1" or url.get_backend_name() != "postgresql"
            or url.database != "vrn_history_browser" or url.host not in ("localhost", "127.0.0.1")
            or config.redis.connection_pool.connection_kwargs.get("host") not in ("localhost", "127.0.0.1")):
        raise RuntimeError("Run only against the dedicated local CI PostgreSQL and Redis services.")


def instrumented_app():
    """Never loaded by run_server.py; errors are injected only in the CI child."""
    require_ci()
    if os.environ.get("SCIENTIFIC_EXPORT_LOAD_CHILD") != "1":
        raise RuntimeError("The instrumented WSGI server is only for the loopback CI child.")
    from flask import g, request
    from reportlab.platypus import SimpleDocTemplate

    app = create_app()
    app.config["CACHE_KEY_PREFIX"] = f"scientific-export-load-ci:{PROFILE_NAME}"
    original_build = SimpleDocTemplate.build

    def build(template, *args, **kwargs):
        mode = request.headers.get(FAULT_HEADER)
        if mode == "fail":
            raise RuntimeError("synthetic ReportLab failure for the CI probe")
        if mode == "hard_stall":
            print(f"CI stalled renderer pid={os.getpid()}", file=sys.stderr, flush=True)
            sleep(35)
        if mode in {"busy", "stall"}:
            sleep(1.25 if mode == "busy" else 16)
        return original_build(template, *args, **kwargs)

    SimpleDocTemplate.build = build

    @app.get("/__scientific_export_ci_ready")
    def ready():
        return "loopback scientific export fixture"

    @app.before_request
    def request_start():
        g.export_profile_started = monotonic_ns()

    @app.after_request
    def request_end(response):
        response.headers["X-CI-PID"] = str(os.getpid())
        response.headers["X-CI-Started"] = str(g.export_profile_started)
        response.headers["X-CI-Ended"] = str(monotonic_ns())
        response.headers["X-CI-Peak-RSS-KiB"] = str(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        return response

    return app


def seed_stress_variants():
    """Reuse the existing notes100 and normal article seeded by the browser job."""
    folder = Path(config.UPLOAD_FOLDER)
    folder.mkdir(parents=True, exist_ok=True)
    pictures = []
    for index in range(24):
        name = f"export-ci-load-{index}.png"
        picture = Image.linear_gradient("L").resize((1024, 768)).convert("RGB")
        ImageDraw.Draw(picture).line((0, index * 31, 1024, 767 - index * 31), fill=(120, 25, 30), width=4)
        picture.save(folder / name)
        pictures.append(f'<figure><img src="/media/previews/{name}" alt="Архивное изображение {index}">'
                        f"<figcaption>Подпись к снимку {index}</figcaption></figure>")
    table = "<table>" + "".join("<tr>" + "".join(
        f"<td>Фонд {row}, лист {column}: учётная запись.</td>" for column in range(7)) + "</tr>"
        for row in range(120)) + "</table>"
    articles = {"load-table": table, "load-media": "".join(pictures),
                "load-oversize": "<p>" + "а" * 310_000 + "</p>"}
    with SessionFactory() as db:
        for slug in ("export-ci-small", "export-ci-notes100", "source-ci-article-000"):
            assert db.query(Article).filter_by(slug=slug, status="published").one() is not None, slug
        for label, content in articles.items():
            slug = f"export-ci-{label}"
            article = db.query(Article).filter_by(slug=slug).one_or_none()
            if article is None:
                db.add(Article(title=f"Профиль экспорта {label}", slug=slug,
                               status="published", content=content))
            else:
                article.content = content
        db.commit()


def fetch(origin, label, extension=None, fault=None, barrier=None):
    path = PUBLIC_ROUTES[label] if extension is None else f"/article/export-ci-{label}/export/{extension}"
    if barrier is not None:
        barrier.wait(timeout=10)
    client_started = monotonic_ns()
    start = perf_counter()
    request = Request(origin + path, headers={FAULT_HEADER: fault} if fault else {})
    try:
        response = urlopen(request, timeout=70)
    except HTTPError as error:
        response = error
    with response:
        payload = response.read()
        if response.status == 200 and extension is not None:
            marker = {"pdf": b"%PDF-", "docx": b"PK\x03\x04"}[extension]
            assert payload.startswith(marker), (label, extension)
            assert "no-store" in response.headers["Cache-Control"]
        if response.status == 503 and extension is not None:
            assert int(response.headers["Retry-After"]) > 0
            assert "no-store" in response.headers["Cache-Control"]
            assert "Content-Disposition" not in response.headers
        if response.status in (422, 503):
            assert b"synthetic ReportLab failure" not in payload and b"Traceback" not in payload
        return {"label": label, "format": extension, "status": response.status, "bytes": len(payload),
                "latency_ms": round((perf_counter() - start) * 1000, 3),
                "pid": header_number(response, "X-CI-PID"),
                "start_ns": header_number(response, "X-CI-Started"),
                "end_ns": header_number(response, "X-CI-Ended"),
                "before_wsgi_ms": round((int(response.headers["X-CI-Started"]) - client_started) / 1e6, 3)
                if "X-CI-Started" in response.headers else None,
                "worker_peak_rss_kib": header_number(response, "X-CI-Peak-RSS-KiB")}


def header_number(response, name):
    return int(response.headers[name]) if name in response.headers else None


def batch(origin, tasks):
    barrier = Barrier(len(tasks))
    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        futures = [pool.submit(fetch, origin, *task, barrier=barrier) for task in tasks]
        return [future.result() for future in futures]


def max_overlap(results):
    points = sorted(point for row in results for point in ((row["start_ns"], 1), (row["end_ns"], -1)))
    current = peak = 0
    for _, delta in points:
        current += delta
        peak = max(peak, current)
    return peak


def distribution(values):
    ordered = sorted(value for value in values if value is not None)
    if not ordered:
        return None
    return {"samples": len(ordered), "p50_ms": median(ordered),
            "p95_nearest_rank_ms": ordered[(95 * len(ordered) - 1) // 100]}


def summary(results):
    success = [row for row in results if row["status"] == 200]
    return {"statuses": dict(Counter(row["status"] for row in results)),
            "latency": distribution(row["latency_ms"] for row in results),
            "success_latency": distribution(row["latency_ms"] for row in success),
            "before_wsgi": distribution(row["before_wsgi_ms"] for row in success),
            "pid_count": len({row["pid"] for row in results} - {None}),
            "max_simultaneous_successful_handlers": max_overlap(success),
            "requests": results}

def sample_memory(master, stop, metrics):
    while not stop.is_set():
        try:
            child_ids = Path(f"/proc/{master}/task/{master}/children").read_text().split()
            resident = []
            for pid in (str(master), *child_ids):
                status = Path(f"/proc/{pid}/status").read_text()
                fields = {line.split(":")[0]: int(line.split()[1]) for line in status.splitlines()
                          if line.startswith(("VmRSS:", "VmHWM:"))}
                resident.append(fields["VmRSS"])
                if pid != str(master):
                    peaks = metrics["worker_peak_rss_kib"]
                    peaks[pid] = max(peaks.get(pid, 0), fields["VmHWM"])
            rss = sum(resident)
            phases = metrics["max_sampled_rss_kib_by_phase"]
            phase = metrics["phase"]
            phases[phase] = max(phases.get(phase, 0), rss)
            metrics["max_sampled_master_plus_workers_rss_kib"] = max(
                metrics["max_sampled_master_plus_workers_rss_kib"], rss)
        except (FileNotFoundError, ProcessLookupError, KeyError):
            pass
        stop.wait(0.02)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def serve(settings, role=None):
    port = free_port()
    origin = f"http://127.0.0.1:{port}"
    env = os.environ | {"SCIENTIFIC_EXPORT_LOAD_CHILD": "1",
                         "PYTHONPATH": f"{APP_ROOT}:{ROOT / 'tests'}"}
    if role:
        env["SCIENTIFIC_EXPORT_ROLE"] = role
    args = [sys.executable, "-m", "gunicorn", "--bind", f"127.0.0.1:{port}",
            "--workers", str(settings["workers"]), "--threads", str(settings["threads"]),
            "--worker-class", settings["worker_class"], "--timeout", str(settings["timeout_s"]),
            "--backlog", str(settings.get("backlog", 2048)),
            "scientific_export_load_profile:instrumented_app()"]
    with tempfile.TemporaryFile() as logs:
        worker = subprocess.Popen(args, cwd=APP_ROOT, env=env, stdout=logs, stderr=logs)
        stop = Event()
        metrics = {"phase": "startup", "worker_peak_rss_kib": {}, "max_sampled_rss_kib_by_phase": {},
                   "max_sampled_master_plus_workers_rss_kib": 0}
        sampler = Thread(target=sample_memory, args=(worker.pid, stop, metrics), daemon=True)
        sampler.start()
        try:
            for _ in range(180):
                if worker.poll() is not None:
                    raise RuntimeError("CI Gunicorn stopped while starting.")
                try:
                    with urlopen(origin + "/__scientific_export_ci_ready", timeout=1) as response:
                        if response.read() == b"loopback scientific export fixture":
                            break
                except (URLError, TimeoutError):
                    sleep(0.15)
            else:
                raise RuntimeError("CI Gunicorn did not start.")
            yield origin, metrics, worker.pid, lambda: os.pread(logs.fileno(), 1_000_000, 0).decode(
                "utf-8", errors="replace")
        except Exception:
            logs.seek(0)
            sys.stderr.write(logs.read().decode("utf-8", errors="replace")[-6000:])
            raise
        finally:
            stop.set()
            sampler.join(timeout=3)
            if worker.poll() is None:
                worker.terminate()
                try:
                    worker.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    worker.kill()
                    worker.wait(timeout=5)


def verify_status(results, status=200):
    assert all(row["status"] == status for row in results), results


@contextmanager
def serve_nginx(web, export=None):
    # Именно отслеживаемые production include-файлы, с заменой только тестового порта.
    with tempfile.TemporaryDirectory(prefix="vrn-export-proxy-ci-") as directory:
        root = Path(directory)
        port = free_port()
        http_include = server_include = ""
        if export:
            snippets = ROOT / "ops/nginx"
            (root / "http.conf").write_text(
                (snippets / "scientific-export-http.conf").read_text().replace(
                    "127.0.0.1:8001", export.removeprefix("http://")))
            (root / "server.conf").write_text((snippets / "scientific-export-server.conf").read_text())
            http_include = f'include "{root}/http.conf";'
            server_include = f'include "{root}/server.conf";'
        (root / "nginx.conf").write_text(f"""
daemon off;
worker_processes 2;
pid "{root}/nginx.pid";
error_log stderr warn;
events {{ worker_connections 128; }}
http {{
    access_log off;
    client_body_temp_path "{root}/client";
    proxy_temp_path "{root}/proxy";
    fastcgi_temp_path "{root}/fastcgi";
    uwsgi_temp_path "{root}/uwsgi";
    scgi_temp_path "{root}/scgi";
    {http_include}
    server {{
        listen 127.0.0.1:{port};
        server_name localhost;
        {server_include}
        location / {{
            proxy_pass {web};
            proxy_set_header Host $host;
        }}
    }}
}}
""")
        args = ["nginx", "-p", directory, "-c", str(root / "nginx.conf"),
                "-g", f"lock_file {root}/nginx.lock;"]
        subprocess.run(args + ["-t"], check=True, capture_output=True)
        with tempfile.TemporaryFile() as logs:
            nginx = subprocess.Popen(args, stdout=logs, stderr=logs)
            try:
                origin = f"http://127.0.0.1:{port}"
                for _ in range(50):
                    if nginx.poll() is not None:
                        raise RuntimeError("CI Nginx exited during startup")
                    try:
                        with urlopen(origin + "/__scientific_export_ci_ready", timeout=1) as response:
                            if response.read() == b"loopback scientific export fixture":
                                break
                    except (URLError, TimeoutError):
                        sleep(0.1)
                else:
                    raise RuntimeError("CI Nginx did not start")
                yield origin
            except Exception:
                sys.stderr.write(os.pread(logs.fileno(), 1_000_000, 0).decode("utf-8", errors="replace")[-6000:])
                raise
            finally:
                if nginx.poll() is None:
                    nginx.terminate()
                    try:
                        nginx.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        nginx.kill()
                        nginx.wait(timeout=5)


def regular_routes(origin):
    rows = []
    for _ in range(3):
        rows.extend(batch(origin, ORDINARY))
    verify_status(rows)
    return rows


def by_route(rows):
    return {name: summary([row for row in rows if row["label"] == name]) for name in PUBLIC_ROUTES}


def mix(origin, workload, n, rounds=3):
    all_docs, all_normal, samples = [], [], []
    for _ in range(rounds):
        tasks = [workload[index % len(workload)] for index in range(n)]
        rows = batch(origin, tasks + list(ORDINARY))
        docs = [row for row in rows if row["format"] is not None]
        normal = [row for row in rows if row["format"] is None]
        verify_status(normal)
        all_docs.extend(docs)
        all_normal.extend(normal)
        samples.append({"documents": summary(docs), "ordinary": summary(normal)})
    return {"documents": summary(all_docs), "ordinary": summary(all_normal),
            "ordinary_by_route": by_route(all_normal), "rounds": samples}


def children(master):
    return {int(pid) for pid in Path(f"/proc/{master}/task/{master}/children").read_text().split()}


def wait_for(predicate, timeout=5):
    deadline = perf_counter() + timeout
    while perf_counter() < deadline:
        value = predicate()
        if value:
            return value
        sleep(0.02)
    raise AssertionError("Expected worker state did not appear before deadline")


def hard_stop(origin, master, logs):
    started = perf_counter()
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(fetch, origin, "small", "pdf", "hard_stall") for _ in range(2)]

        def active_stalls():
            pids = {int(pid) for pid in re.findall(r"CI stalled renderer pid=(\d+)", logs())}
            return pids if len(pids) == 2 else None

        stalled_pids = wait_for(active_stalls)
        assert stalled_pids <= children(master)
        ordinary = batch(origin, ORDINARY)
        verify_status(ordinary)
        assert perf_counter() - started < 10, ordinary
        overloaded = fetch(origin, "small", "docx")
        verify_status([overloaded], 503)
        assert overloaded["pid"] is None and overloaded["latency_ms"] < 4000, overloaded
        killed = [future.result() for future in futures]

    verify_status(killed, 503)
    assert all(12_000 < row["latency_ms"] < 24_000 for row in killed), killed
    log_timeouts = {int(pid) for pid in re.findall(r"WORKER TIMEOUT \(pid:(\d+)\)", logs())}
    assert stalled_pids <= log_timeouts, logs()
    replacement = wait_for(lambda: children(master) if len(children(master)) == 2
                           and not stalled_pids & children(master) else None)
    recovery_started = perf_counter()
    first_recovery = fetch(origin, "small", "docx")
    verify_status([first_recovery])
    assert first_recovery["pid"] in replacement
    recovery_ms = round((perf_counter() - recovery_started) * 1000, 3)
    # Задержка здесь только для гарантированного пересечения двух проверок новых воркеров.
    recovered = batch(origin, [("small", "pdf", "busy")] * 2)
    verify_status(recovered)
    assert {row["pid"] for row in recovered} == replacement
    return {"fault": "35 second synthetic stall inside ReportLab; dedicated Gunicorn timeout 18s",
            "timed_out_pids": sorted(stalled_pids), "replacement_pids": sorted(replacement),
            "terminated_responses": summary(killed), "rejected_while_busy": overloaded,
            "ordinary_while_stalled": summary(ordinary),
            "ordinary_by_route_while_stalled": by_route(ordinary), "recovery_ms": recovery_ms,
            "first_successful_retry": first_recovery, "both_new_workers_verified_with_delay": recovered}


def run_profile(origin, memories, isolated=False):
    for memory in memories:
        memory["phase"] = "site_only"
    regular = regular_routes(origin)
    report = {"site_only": summary(regular), "site_only_by_route": by_route(regular), "mixed": {}}
    workload = (("notes100", "pdf"), ("load-table", "docx"),
                ("load-media", "pdf"), ("load-media", "docx"))
    for memory in memories:
        memory["phase"] = "warmup"
    verify_status([fetch(origin, *entry) for entry in workload])
    for n in (1, 2, 4, 8):
        for memory in memories:
            memory["phase"] = f"mixed_{n}"
        result = mix(origin, workload, n)
        report["mixed"][str(n)] = result
        documents = result["documents"]
        if isolated:
            assert set(documents["statuses"]) <= {200, 503} and documents["statuses"][200] >= 3
            assert all(sample["documents"]["max_simultaneous_successful_handlers"] <= 2
                       for sample in result["rounds"])
            if n > 2:
                assert documents["statuses"].get(503, 0) > 0
            pids = {row["pid"] for row in documents["requests"]} - {None}
            assert pids.isdisjoint(row["pid"] for row in result["ordinary"]["requests"])
        else:
            assert documents["statuses"] == {200: n * 3}, documents
    # Отдельно воспроизводим занятость библиотечного вызова; это не замер продукта.
    for memory in memories:
        memory["phase"] = "synthetic_delay"
    delayed = mix(origin, (("notes100", "pdf", "busy"),), 8)
    report["synthetic_library_delay"] = delayed
    if not isolated:
        assert max(sample["documents"]["max_simultaneous_successful_handlers"]
                   for sample in delayed["rounds"]) == 4, delayed
    else:
        assert max(sample["documents"]["max_simultaneous_successful_handlers"]
                   for sample in delayed["rounds"]) == 2, delayed
        assert delayed["documents"]["statuses"] == {200: 6, 503: 18}, delayed
    for memory in memories:
        memory["phase"] = "oversize"
    oversize = [fetch(origin, "load-oversize", ext) for ext in ("docx", "pdf")]
    verify_status(oversize, 422)
    report["oversize"] = summary(oversize)
    for memory in memories:
        memory["phase"] = "post_overload"
    regular_routes(origin)
    recovered = [fetch(origin, "small", ext) for ext in ("docx", "pdf")]
    verify_status(recovered)
    report["post_overload_retry"] = summary(recovered)
    return report


def profile():
    if PROFILE_NAME == "baseline":
        with serve(SYNC) as (web, memory, _, _), serve_nginx(web) as origin:
            profile = run_profile(origin, [memory])
            memory["phase"] = "synthetic_cooperative_stall"
            apparent_limit = fetch(origin, "small", "pdf", "stall")
            verify_status([apparent_limit], 422)
            assert apparent_limit["latency_ms"] >= 16_000, apparent_limit
            profile["cooperative_only_stall"] = apparent_limit
            profile["memory_web"] = memory
            return profile

    with ExitStack() as stack:
        web, normal_mem, _, _ = stack.enter_context(serve(SYNC, "web"))
        export, document_mem, master, logs = stack.enter_context(serve(EXPORT, "export"))
        origin = stack.enter_context(serve_nginx(web, export))
        verify_status([fetch(web, "small", "pdf")], 503)
        profile = run_profile(origin, [normal_mem, document_mem], isolated=True)
        normal_mem["phase"] = document_mem["phase"] = "hard_stop"
        profile["hard_stop"] = hard_stop(origin, master, logs)
        profile["memory_web"] = normal_mem
        profile["memory_export"] = document_mem
        assert profile["site_only"]["statuses"] == {200: len(ORDINARY) * 3}
        return profile


def main():
    require_ci()
    assert config.redis.ping()
    OUT.mkdir(parents=True, exist_ok=True)
    assert PROFILE_NAME in {"head", "baseline"}
    if PROFILE_NAME == "head":
        seed_stress_variants()
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=APP_ROOT, text=True).strip()
    report = {"revision": revision, "variant": PROFILE_NAME, "scope": "Linux loopback CI; PostgreSQL 16, Redis 7, synthetic content; not production",
              "configuration": {"web": SYNC, "export": EXPORT if PROFILE_NAME == "head" else None,
                                "nginx_export_slots": 2 if PROFILE_NAME == "head" else None},
              "profile": profile()}
    (OUT / f"scientific-export-gunicorn-profile-{PROFILE_NAME}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    profile_results = report["profile"]
    print("A01.5 Gunicorn profile:", revision, PROFILE_NAME,
          {n: (group["documents"]["statuses"], group["ordinary"]["latency"])
           for n, group in profile_results["mixed"].items()}, flush=True)


if __name__ == "__main__":
    main()
