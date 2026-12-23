"""Loopback Gunicorn profile for the existing scientific-export CI fixture."""
import json
import os
import re
import resource
import secrets
import socket
import subprocess
import sys
import tempfile
from collections import Counter
from contextlib import suppress
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.cookiejar import CookieJar
from html.parser import HTMLParser
from pathlib import Path
from statistics import median
from threading import Barrier, Event, Thread
from time import monotonic_ns, perf_counter, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, HTTPCookieProcessor, Request, build_opener, urlopen

from PIL import Image, ImageDraw

from app import create_app
from components.models import Article, Category, ResearchSource, User
from database import SessionFactory, engine
from setting import config


OUT = Path("artifacts/source-directory")
ARTICLE = "/export-ci-category/source-ci-article-000"
ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = Path(os.environ.get("SCIENTIFIC_EXPORT_PROFILE_APP_ROOT", ROOT)).resolve()
PROFILE_NAME = os.environ.get("SCIENTIFIC_EXPORT_PROFILE_NAME", "head")
FAULT_HEADER = "X-CI-Scientific-Export"
SYNC = {"workers": 4, "threads": 1, "worker_class": "sync", "timeout_s": 60}
EXPORT = {"workers": 2, "threads": 1, "worker_class": "sync", "timeout_s": 18, "backlog": 8}
ORDINARY = tuple((name, None) for name in ("article", "search", "catalog", "category", "source", "login"))
ROUNDS = 20
CYCLES = 8
LOGIN = config.ADMIN_ROUTE_PREFIX.rstrip("/") + "/login"
LOGIN_USER = "export-ci-load-login"
LOGIN_PASSWORD = secrets.token_urlsafe(24)
PUBLIC_ROUTES = {
    "article": ARTICLE,
    "search": "/search?" + "q=" + quote("Приёмка"),
    "catalog": "/sources/",
    "category": "/category/export-ci-category",
    "login": LOGIN,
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
    cache_tag = os.environ.get("SCIENTIFIC_EXPORT_PROFILE_CACHE_TAG", PROFILE_NAME)
    app.config["CACHE_KEY_PREFIX"] = f"scientific-export-load-ci:{cache_tag}:"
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

    def request_start():
        g.export_profile_started = monotonic_ns()

    # Измеряем и ранние ответы before_request (включая ролевой отказ 302).
    # Таймер должен отработать до защитных обработчиков приложения, а не
    # подменять отсутствие времени фиктивным значением в after_request.
    app.before_request_funcs.setdefault(None, []).insert(0, request_start)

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
                "load-oversize": "<p>" + "а" * 310_000 + "</p>",
                "load-draft": "<p>Неопубликованный материал нагрузочного стенда.</p>"}
    with SessionFactory() as db:
        category = db.query(Category).filter_by(slug="export-ci-category").one_or_none()
        if category is None:
            category = Category(name="Категория стенда", slug="export-ci-category")
            db.add(category)
        db.query(Article).filter_by(slug="source-ci-article-000").one().category = category
        user = db.query(User).filter_by(username=LOGIN_USER).one_or_none()
        if user is None:
            user = User(username=LOGIN_USER, email=f"{LOGIN_USER}@example.test",
                        user_data={"role": "admin"})
            db.add(user)
        user.set_password(LOGIN_PASSWORD)
        for slug in ("export-ci-small", "export-ci-notes100", "source-ci-article-000"):
            assert db.query(Article).filter_by(slug=slug, status="published").one() is not None, slug
        for label, content in articles.items():
            slug = f"export-ci-{label}"
            article = db.query(Article).filter_by(slug=slug).one_or_none()
            if article is None:
                status = "draft" if label == "load-draft" else "published"
                db.add(Article(title=f"Профиль экспорта {label}", slug=slug,
                               status=status, content=content))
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
                "worker_peak_rss_kib": header_number(response, "X-CI-Peak-RSS-KiB"),
                "admission_status": response.headers.get("X-CI-Limit-Conn"),
                "retry_after_s": header_number(response, "Retry-After") if response.status == 503 and extension else None}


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
            "p95_nearest_rank_ms": ordered[(95 * len(ordered) - 1) // 100],
            "p99_nearest_rank_ms": ordered[(99 * len(ordered) - 1) // 100]}


def summary(results):
    success = [row for row in results if row["status"] == 200]
    return {"statuses": dict(Counter(row["status"] for row in results)),
            "latency": distribution(row["latency_ms"] for row in results),
            "success_latency": distribution(row["latency_ms"] for row in success),
            "before_wsgi": distribution(row["before_wsgi_ms"] for row in success),
            "pid_count": len({row["pid"] for row in results} - {None}),
            "max_simultaneous_successful_handlers": max_overlap(success),
            "unexpected_errors": sum(row["status"] not in {200, 503} for row in results),
            "requests": results}

MEMORY_KEYS = ("rss_kib", "pss_kib", "uss_kib")
SMAPS_FIELDS = {"Rss", "Pss", "Private_Clean", "Private_Dirty", "Private_Hugetlb"}
CLOCK_TICKS = os.sysconf("SC_CLK_TCK")


def process_memory(pid):
    fields = {}
    for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines():
        key, _, value = line.partition(":")
        if key in SMAPS_FIELDS:
            fields[key] = int(value.split()[0])
    return {"rss_kib": fields["Rss"], "pss_kib": fields["Pss"],
            "uss_kib": fields["Private_Clean"] + fields["Private_Dirty"] + fields.get("Private_Hugetlb", 0)}


def process_cpu(pid):
    # После последней закрывающей скобки следуют поля начиная с state (№3).
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return int(fields[11]) + int(fields[12])


def read_group(master):
    snapshot = {}
    for pid in (master, *sorted(children(master))):
        try:
            snapshot[pid] = process_memory(pid) | {"cpu_ticks": process_cpu(pid)}
        except (FileNotFoundError, ProcessLookupError, KeyError):
            # Снимок группы около замены процесса может быть неполным.
            continue
    return snapshot


def aggregate_group(snapshot):
    return {key: sum(row[key] for row in snapshot.values()) for key in MEMORY_KEYS}


def sample_memory(master, stop, metrics):
    last_ticks = {}
    last_sample = None
    while not stop.is_set():
        # Фиксируем имя фазы до чтения /proc, а не после него.
        phase = metrics["phase"]
        now = perf_counter()
        try:
            snapshot = read_group(master)
            if master not in snapshot:
                continue
            aggregate = aggregate_group(snapshot)
            phases = metrics["phases"]
            current = phases.setdefault(phase, {"samples": 0, "peaks_kib": {},
                                                 "cpu_core_equivalents": [], "processes": {}})
            current["samples"] += 1
            for key, value in aggregate.items():
                current["peaks_kib"][key] = max(current["peaks_kib"].get(key, 0), value)
            for pid, row in snapshot.items():
                peak = current["processes"].setdefault(pid, {})
                for key in MEMORY_KEYS:
                    peak[key] = max(peak.get(key, 0), row[key])
            if last_sample and phase == last_sample[0]:
                delta = sum(row["cpu_ticks"] - last_ticks.get(pid, row["cpu_ticks"])
                            for pid, row in snapshot.items())
                interval = now - last_sample[1]
                current["cpu_core_equivalents"].append(round(delta / CLOCK_TICKS / interval, 3))
            last_ticks = {pid: row["cpu_ticks"] for pid, row in snapshot.items()}
            last_sample = phase, now
        except (FileNotFoundError, ProcessLookupError):
            pass
        except PermissionError as error:
            metrics["error"] = repr(error)
            return
        finally:
            stop.wait(0.10)


def finalize_metrics(metrics):
    assert "error" not in metrics and metrics["phases"], metrics
    for phase in metrics["phases"].values():
        fractions = phase["cpu_core_equivalents"]
        phase["cpu_mean_core_equivalents"] = round(sum(fractions) / len(fractions), 3) if fractions else None
        phase["cpu_peak_core_equivalents"] = max(fractions, default=None)
    return metrics


def host_resources():
    meminfo = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, _, value = line.partition(":")
        if key in {"MemTotal", "MemAvailable", "SwapTotal", "SwapFree"}:
            meminfo[key] = int(value.split()[0])
    cgroup = {}
    cgroups = [line.partition("0::")[2] for line in Path("/proc/self/cgroup").read_text().splitlines()
               if line.startswith("0::")]
    if cgroups:
        folder = Path("/sys/fs/cgroup") / cgroups[0].lstrip("/")
        for name in ("memory.max", "memory.current", "memory.peak", "memory.events", "cpu.max"):
            with suppress(FileNotFoundError, PermissionError):
                cgroup[name] = (folder / name).read_text().strip()
    return {"meminfo_kib": meminfo, "logical_cpus_available": len(os.sched_getaffinity(0)),
            "shared_runner_cgroup_v2": cgroup}


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def serve(settings, role=None, port=None, cache_tag=None):
    port = port or free_port()
    origin = f"http://127.0.0.1:{port}"
    env = os.environ | {"SCIENTIFIC_EXPORT_LOAD_CHILD": "1",
                         "PYTHONPATH": f"{APP_ROOT}:{ROOT / 'tests'}",
                         "SCIENTIFIC_EXPORT_PROFILE_CACHE_TAG": cache_tag or PROFILE_NAME}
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
        metrics = {"phase": "startup", "phases": {}}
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
def serve_nginx(web, export=None, slots=2):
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
            server_snippet = (snippets / "scientific-export-server.conf").read_text()
            assert "limit_conn vrn_history_exports 2;" in server_snippet
            # Только диагностический заголовок стенда: отличаем остаточную
            # занятость nginx от отказа приложения/воркера, не меняя лимиты.
            assert "location @vrn_history_export_busy {" in server_snippet
            server_snippet = server_snippet.replace("location @vrn_history_export_busy {",
                "location @vrn_history_export_busy {\n    add_header X-CI-Limit-Conn $limit_conn_status always;")
            (root / "server.conf").write_text(server_snippet.replace(
                "limit_conn vrn_history_exports 2;", f"limit_conn vrn_history_exports {slots};"))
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


def regular_routes(origin, rounds=3):
    rows = []
    for _ in range(rounds):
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


def hard_stop(origin, master, logs, slots):
    started = perf_counter()
    with ThreadPoolExecutor(max_workers=slots) as pool:
        futures = [pool.submit(fetch, origin, "small", "pdf", "hard_stall") for _ in range(slots)]

        def active_stalls():
            pids = {int(pid) for pid in re.findall(r"CI stalled renderer pid=(\d+)", logs())}
            return pids if len(pids) == slots else None

        stalled_pids = wait_for(active_stalls)
        assert stalled_pids <= children(master)
        ordinary = batch(origin, ORDINARY)
        verify_status(ordinary)
        assert perf_counter() - started < 10, ordinary
        auth = successful_login(origin)
        overloaded = fetch(origin, "small", "docx")
        verify_status([overloaded], 503)
        assert overloaded["pid"] is None and overloaded["latency_ms"] < 4000, overloaded
        killed = [future.result() for future in futures]

    verify_status(killed, 503)
    assert all(12_000 < row["latency_ms"] < 24_000 for row in killed), killed
    log_timeouts = {int(pid) for pid in re.findall(r"WORKER TIMEOUT \(pid:(\d+)\)", logs())}
    assert stalled_pids <= log_timeouts, logs()
    replacement = wait_for(lambda: children(master) if len(children(master)) == slots
                           and not stalled_pids & children(master) else None)
    recovery_started = perf_counter()
    first_recovery = fetch(origin, "small", "docx")
    verify_status([first_recovery])
    assert first_recovery["pid"] in replacement
    recovery_ms = round((perf_counter() - recovery_started) * 1000, 3)
    # Задержка здесь только для гарантированного пересечения двух проверок новых воркеров.
    recovered = batch(origin, [("small", "pdf", "busy")] * slots)
    verify_status(recovered)
    assert {row["pid"] for row in recovered} == replacement
    return {"fault": "35 second synthetic stall inside ReportLab; dedicated Gunicorn timeout 18s",
            "timed_out_pids": sorted(stalled_pids), "replacement_pids": sorted(replacement),
            "terminated_responses": summary(killed), "rejected_while_busy": overloaded,
            "ordinary_while_stalled": summary(ordinary), "authenticated_request_while_stalled": auth,
            "ordinary_by_route_while_stalled": by_route(ordinary), "recovery_ms": recovery_ms,
            "first_successful_retry": first_recovery, "both_new_workers_verified_with_delay": recovered}


def oversize_probe(origin, extension, slots):
    """Проверка 422 вне нагрузки; остаточный отказ admission фиксируется отдельно."""
    retries = []
    for attempt in range(3):
        row = fetch(origin,"load-oversize",extension)
        if not (slots and row["status"] == 503 and row["admission_status"] == "REJECTED"):
            break
        if attempt == 2:
            break
        retries.append(row)
        # Соблюдаем штатный Retry-After (до 10 секунд), не маскируя отказ приложения.
        sleep(min(10,max(1,row["retry_after_s"] or 1)))
    row["admission_retries"] = retries
    return row


def run_profile(origin, memories, slots=0, rounds=ROUNDS):
    for memory in memories:
        memory["phase"] = "site_only"
    first = regular_routes(origin, 1)
    warm = regular_routes(origin, rounds)
    report = {"site_only_first_batch": summary(first), "site_only": summary(warm),
              "site_only_by_route": by_route(warm), "mixed": {}}
    workload = (("notes100", "pdf"), ("load-table", "docx"),
                ("load-media", "pdf"), ("load-media", "docx"))
    for memory in memories:
        memory["phase"] = "warmup"
    verify_status([fetch(origin, *entry) for entry in workload])
    for n in (1, 2, 4, 8):
        for memory in memories:
            memory["phase"] = f"mixed_{n}"
        result = mix(origin, workload, n, rounds=rounds)
        report["mixed"][str(n)] = result
        documents = result["documents"]
        if slots:
            assert set(documents["statuses"]) <= {200, 503} and documents["statuses"].get(200, 0) >= rounds
            assert all(sample["documents"]["max_simultaneous_successful_handlers"] <= slots
                       for sample in result["rounds"])
            pids = {row["pid"] for row in documents["requests"]} - {None}
            assert pids.isdisjoint(row["pid"] for row in result["ordinary"]["requests"])
        else:
            assert documents["statuses"] == {200: n * rounds}, documents
    # Отдельно воспроизводим занятость библиотечного вызова; это не замер продукта.
    for memory in memories:
        memory["phase"] = "synthetic_delay"
    delayed = mix(origin, (("notes100", "pdf", "busy"),), 8)
    report["synthetic_library_delay"] = delayed
    if not slots:
        assert max(sample["documents"]["max_simultaneous_successful_handlers"]
                   for sample in delayed["rounds"]) == 4, delayed
    else:
        assert max(sample["documents"]["max_simultaneous_successful_handlers"]
                   for sample in delayed["rounds"]) == slots, delayed
        assert delayed["documents"]["statuses"] == {200: slots * 3, 503: (8 - slots) * 3}, delayed
    for memory in memories:
        memory["phase"] = "oversize"
    oversize = [oversize_probe(origin,ext,slots) for ext in ("docx", "pdf")]
    verify_status(oversize, 422)
    report["oversize"] = summary(oversize)
    for memory in memories:
        memory["phase"] = "post_overload"
    regular_routes(origin)
    recovered = [fetch(origin, "small", ext) for ext in ("docx", "pdf")]
    verify_status(recovered)
    report["post_overload_retry"] = summary(recovered)
    return report


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class CsrfField(HTMLParser):
    token = None

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "input" and values.get("name") == "csrf_token":
            self.token = values.get("value")


def successful_login(origin):
    # Полноценный POST с обычной формой и CSRF; одноразовый стендовый пароль
    # остаётся только в памяти родительского процесса и не попадает в отчёт.
    opener = build_opener(HTTPCookieProcessor(CookieJar()))
    form = CsrfField()
    started = perf_counter()
    with opener.open(origin + LOGIN, timeout=10) as response:
        form.feed(response.read().decode("utf-8"))
    assert form.token
    data = urlencode({"csrf_token": form.token, "username_or_email": LOGIN_USER,
                      "password": LOGIN_PASSWORD}).encode()
    with opener.open(Request(origin + LOGIN, data=data), timeout=10) as response:
        assert response.geturl().endswith(config.ADMIN_ROUTE_PREFIX)
        assert response.status == 200 and response.read()
        return {"status": response.status, "pid": header_number(response, "X-CI-PID"),
                "login_and_dashboard_ms": round((perf_counter() - started) * 1000, 3)}


def route_probe(origin, path, *, method="GET"):
    opener = build_opener(NoRedirect())
    try:
        response = opener.open(Request(origin + path, method=method), timeout=12)
    except HTTPError as error:
        response = error
    with response:
        payload = response.read()
        return {"path": path, "method": method, "status": response.status,
                "pid": header_number(response, "X-CI-PID"),
                "retry_after_s": header_number(response, "Retry-After"),
                "mime": response.headers.get("Content-Type"), "bytes": len(payload),
                "signature": "pdf" if payload.startswith(b"%PDF-") else
                    "docx" if payload.startswith(b"PK\x03\x04") else
                    "bib" if payload.startswith(b"@") else
                    "ris" if payload.startswith(b"TY  -") else None}


def topology_contract(origin, web_pid, export_pid):
    web = children(web_pid)
    exported = children(export_pid)
    path = "/article/export-ci-small/export/"
    cases = (
        (path + "pdf", "GET", 200, exported, "pdf"),
        (path + "docx", "GET", 200, exported, "docx"),
        (path + "pdf", "HEAD", 200, exported, None),
        (path + "docx", "POST", 405, exported, None),
        (path + "pdf/", "GET", 404, web, None),
        (path + "PDF", "GET", 404, web, None),
        ("/export-ci-category/export-ci-small/export/pdf", "GET", 404, web, None),
        ("/article/export-ci-load-draft/export/pdf", "GET", 404, exported, None),
        ("/article/export-ci-load-draft/export/docx", "GET", 404, exported, None),
        (path + "cite.bib", "GET", 200, web, "bib"),
        ("/article/source-ci-article-126/export/sources.ris", "GET", 200, web, "ris"),
        (PUBLIC_ROUTES["source"] + "export/bib", "GET", 200, web, "bib"),
        (PUBLIC_ROUTES["source"] + "export/ris", "GET", 200, web, "ris"),
        (LOGIN, "GET", 200, web, None),
    )
    results = []
    for url, method, status, pids, signature in cases:
        row = route_probe(origin, url, method=method)
        assert row["status"] == status and row["pid"] in pids and row["signature"] == signature, row
        results.append(row)
    redirect = route_probe(origin, config.ADMIN_ROUTE_PREFIX)
    assert redirect["status"] in {302, 303, 308} and redirect["pid"] in web, redirect
    return results + [redirect]


def unavailable_contract(origin, web_pid):
    path = "/article/export-ci-small/export/"
    results = [route_probe(origin, path + ext) for ext in ("pdf", "docx", "cite.bib", "cite.ris")]
    for row in results[:2]:
        assert row["status"] == 503 and row["retry_after_s"] and row["pid"] is None, row
    for row in results[2:]:
        assert row["status"] == 200 and row["pid"] in children(web_pid), row
    return {"exports_and_citations": results, "ordinary": summary(regular_routes(origin, 1))}


def repeated_documents(origin, groups, slots):
    def snapshot():
        return {name: aggregate_group(read_group(pid)) for name, pid in groups.items()}

    result = [{"stage": "before", "memory_kib": snapshot()}]
    for cycle in range(CYCLES):
        for label, ext in (("load-media", "pdf"), ("load-media", "docx"),
                           ("load-table", "pdf"), ("load-table", "docx")):
            verify_status(batch(origin, [(label, ext)] * max(1, slots)))
        # Короткая пауза, не принудительный GC и не перезапуск воркеров.
        sleep(0.15)
        result.append({"stage": cycle + 1, "memory_kib": snapshot()})
    return result


def unisolated(*, rounds, role=None):
    tag = f"{PROFILE_NAME}-0"
    with serve(SYNC, role, cache_tag=tag) as (web, memory, master, _), serve_nginx(web) as origin:
        profile = run_profile(origin, [memory], rounds=rounds)
        memory["phase"] = "synthetic_cooperative_stall"
        apparent_limit = fetch(origin, "small", "pdf", "stall")
        verify_status([apparent_limit], 422)
        assert apparent_limit["latency_ms"] >= 16_000, apparent_limit
        profile["cooperative_only_stall"] = apparent_limit
        if PROFILE_NAME == "head":
            memory["phase"] = "repeated_documents"
            profile["repeated_documents"] = repeated_documents(origin, {"web": master}, 0)
    profile["memory_web"] = finalize_metrics(memory)
    return profile


def isolated(slots):
    port = free_port()
    tag = f"{PROFILE_NAME}-{slots}"
    settings = EXPORT | {"workers": slots}
    with serve(SYNC, "web", cache_tag=tag) as (web, normal_mem, web_pid, _):
        advertised_export = f"http://127.0.0.1:{port}"
        with serve_nginx(web, advertised_export, slots=slots) as origin:
            with serve(settings, "export", port=port, cache_tag=tag) as (export, document_mem, master, logs):
                assert export == advertised_export
                misrouted = fetch(web, "small", "pdf")
                verify_status([misrouted], 503)
                profile = run_profile(origin, [normal_mem, document_mem], slots=slots)
                profile["routes"] = topology_contract(origin, web_pid, master)
                profile["misrouted_direct_web"] = misrouted
                normal_mem["phase"] = document_mem["phase"] = "hard_stop"
                profile["hard_stop"] = hard_stop(origin, master, logs, slots)
                normal_mem["phase"] = document_mem["phase"] = "repeated_documents"
                profile["repeated_documents"] = repeated_documents(origin, {"web": web_pid, "export": master}, slots)
            normal_mem["phase"] = "export_pool_stopped"
            profile["export_pool_stopped"] = unavailable_contract(origin, web_pid)
            normal_mem["phase"] = "export_pool_restarted"
            with serve(settings, "export", port=port, cache_tag=tag) as (_, _, restarted_pid, _):
                recovered = fetch(origin, "small", "pdf")
                verify_status([recovered])
                assert recovered["pid"] in children(restarted_pid)
                profile["export_pool_restarted"] = recovered
    profile["memory_web"] = finalize_metrics(normal_mem)
    profile["memory_export"] = finalize_metrics(document_mem)
    return profile


def main():
    require_ci()
    assert config.redis.ping()
    OUT.mkdir(parents=True, exist_ok=True)
    assert PROFILE_NAME in {"head", "baseline"}
    if PROFILE_NAME == "head":
        seed_stress_variants()
    with SessionFactory() as db:
        source_id = db.query(ResearchSource.id).filter_by(archive_code="АРХ-ПРИЁМКА-000").one()[0]
        PUBLIC_ROUTES["source"] = f"/sources/{source_id}/"
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=APP_ROOT, text=True).strip()
    report = {"revision": revision, "variant": PROFILE_NAME,
              "scope": "Linux loopback CI; same synthetic PostgreSQL 16/Redis 7 fixture; not production",
              "resources_at_start": host_resources(),
              "ordinary": PUBLIC_ROUTES, "web_configuration": SYNC,
              "export_template": EXPORT, "rss_note": "Pool sum RSS double-counts pages; PSS apportions them.",
              "uss_note": "Private_Clean + Private_Dirty + Private_Hugetlb from smaps_rollup.",
              "cpu_note": "Group proc ticks / wall window; 1.0 equals one logical CPU; sampling approximate.",
              "rounds": ROUNDS if PROFILE_NAME == "head" else 3,
              "configurations": {}}
    profiles = report["configurations"]

    def record(config, result):
        profiles[config] = result
        save()
        print("A01.5-R01", revision, PROFILE_NAME, config,
              {n: (group["documents"]["statuses"], group["ordinary"]["latency"])
               for n, group in result["mixed"].items()}, flush=True)

    def save():
        (OUT / f"scientific-export-gunicorn-profile-{PROFILE_NAME}.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if PROFILE_NAME == "head":
        record("4+0", unisolated(rounds=ROUNDS, role="local"))
        for slots in (1, 2):
            record(f"4+{slots}", isolated(slots))
    else:
        record("4+0", unisolated(rounds=3))
    report["resources_at_end"] = host_resources()
    save()


if __name__ == "__main__":
    main()
