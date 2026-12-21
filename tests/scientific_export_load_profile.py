"""Loopback Gunicorn profile for the existing scientific-export CI fixture."""
import json
import os
import resource
import socket
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from statistics import median
from threading import Barrier, Event, Thread
from time import monotonic_ns, perf_counter, sleep
from urllib.error import HTTPError, URLError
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
THREADED = {"workers": 1, "threads": 4, "worker_class": "gthread", "timeout_s": 60}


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
    path = ARTICLE if extension is None else f"/article/export-ci-{label}/export/{extension}"
    if barrier is not None:
        barrier.wait(timeout=10)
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
        if response.status in (422, 503):
            assert b"synthetic ReportLab failure" not in payload and b"Traceback" not in payload
        return {"label": label, "format": extension, "status": response.status, "bytes": len(payload),
                "latency_ms": round((perf_counter() - start) * 1000, 3),
                "pid": int(response.headers["X-CI-PID"]),
                "start_ns": int(response.headers["X-CI-Started"]),
                "end_ns": int(response.headers["X-CI-Ended"]),
                "worker_peak_rss_kib": int(response.headers["X-CI-Peak-RSS-KiB"])}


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


def summary(results):
    ordered = sorted(row["latency_ms"] for row in results)
    success = [row for row in results if row["status"] == 200]
    return {"statuses": dict(Counter(row["status"] for row in results)),
            "p50_ms": median(ordered), "p95_nearest_rank_ms": ordered[(95 * len(ordered) - 1) // 100],
            "samples": len(results), "pid_count": len({row["pid"] for row in results}),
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


@contextmanager
def serve(settings):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    env = os.environ | {"SCIENTIFIC_EXPORT_LOAD_CHILD": "1",
                         "PYTHONPATH": f"{APP_ROOT}:{ROOT / 'tests'}"}
    args = [sys.executable, "-m", "gunicorn", "--bind", f"127.0.0.1:{port}",
            "--workers", str(settings["workers"]), "--threads", str(settings["threads"]),
            "--worker-class", settings["worker_class"], "--timeout", str(settings["timeout_s"]),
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
            yield origin, metrics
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


def sync_profile():
    with serve(SYNC) as (origin, memory):
        memory["phase"] = "ordinary_without_exports"
        normal = batch(origin, [("public-article", None)] * 4)
        normal += [fetch(origin, "public-article") for _ in range(6)]
        verify_status(normal)
        memory["phase"] = "document_warmup"
        for label, ext in (("notes100", "pdf"), ("load-table", "docx"), ("load-media", "pdf")):
            verify_status([fetch(origin, label, ext)])
        scenarios = {"four_pdf": [("notes100", "pdf")] * 4,
                     "four_docx": [("load-table", "docx")] * 4,
                     "mixed": [("notes100", "docx"), ("load-table", "pdf"),
                               ("load-media", "pdf"), ("load-media", "docx")] * 2}
        report = {"configuration": SYNC, "ordinary_without_exports": summary(normal)}
        for name, tasks in scenarios.items():
            memory["phase"] = name
            if name == "mixed":
                tasks += [("public-article", None)] * 4
            results = batch(origin, tasks)
            verify_status(results)
            heavy = [row for row in results if row["format"] is not None]
            report[name] = summary(heavy)
            assert 1 <= report[name]["max_simultaneous_successful_handlers"] <= SYNC["workers"]
            if name == "mixed":
                report["ordinary_with_mixed_exports"] = summary([row for row in results if row["format"] is None])
        assert len({row["pid"] for name in scenarios for row in report[name]["requests"]}) >= 2, report
        assert report["mixed"]["max_simultaneous_successful_handlers"] >= 2, report
        memory["phase"] = "oversize"
        oversize = [fetch(origin, "load-oversize", ext) for ext in ("docx", "pdf")]
        verify_status(oversize, 422)
        report["oversize"] = summary(oversize)
        report["memory"] = memory
        return report


def threaded_probe():
    with serve(THREADED) as (origin, memory):
        def saturate():
            results = batch(origin, [("notes100", "pdf", "busy")] * 6)
            stats = summary(results)
            assert set(stats["statuses"]) == {200, 503}, stats
            assert stats["statuses"][200] >= 2, stats
            assert stats["pid_count"] == 1 and stats["max_simultaneous_successful_handlers"] == 2, stats
            return stats

        memory["phase"] = "warmup"
        verify_status([fetch(origin, "notes100", "pdf")])
        memory["phase"] = "semaphore_before"
        before = saturate()
        memory["phase"] = "injected_exception"
        error = fetch(origin, "small", "pdf", "fail")
        verify_status([error], 503)
        memory["phase"] = "injected_library_stall"
        stalled = fetch(origin, "small", "pdf", "stall")
        verify_status([stalled], 422)
        assert stalled["latency_ms"] >= 16_000, stalled
        memory["phase"] = "recovery"
        recovered = fetch(origin, "small", "pdf")
        verify_status([recovered])
        after = saturate()
        assert {error["pid"], stalled["pid"], after["requests"][0]["pid"]} == {before["requests"][0]["pid"]}
        return {"configuration": THREADED, "two_slots_before": before, "renderer_exception": error,
                "cooperative_timeout_inside_library": stalled, "first_successful_recovery": recovered,
                "both_slots_recovered": after,
                "memory": memory}


def main():
    require_ci()
    assert config.redis.ping()
    OUT.mkdir(parents=True, exist_ok=True)
    assert PROFILE_NAME in {"head", "baseline"}
    if PROFILE_NAME == "head":
        seed_stress_variants()
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=APP_ROOT, text=True).strip()
    report = {"revision": revision, "variant": PROFILE_NAME, "scope": "loopback Linux CI; PG16, Redis7, synthetic content; Nginx/production not measured",
              "sync": sync_profile(), "threaded_failure_probe": threaded_probe()}
    (OUT / f"scientific-export-gunicorn-profile-{PROFILE_NAME}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("A01.4 Gunicorn profile:", json.dumps(report, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
