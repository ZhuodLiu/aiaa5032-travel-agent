"""Local travel-planning demo. From the repository: python ui/model_demo/serve.py --port 8765."""

from __future__ import annotations

import argparse
import importlib.util
import json
import mimetypes
import os
import re
import secrets
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

STATIC = Path(__file__).resolve().parent
ROOT = STATIC.parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FILES = {"index.html", "style.css", "app.js", "demo-data.js", "insights.js"}
ENGINES = {"model", "local_rules"}
SESSION_TTL = 1800
MAX_SESSIONS = 12
MAX_JOBS = 64
MAX_PENDING = 4


class Problem(Exception):
    def __init__(self, code: int, message: str):
        self.code, self.message = code, message
        super().__init__(message)


@dataclass
class SessionEntry:
    engine: str
    task_id: str
    directory: tempfile.TemporaryDirectory
    revision_guard: bool = False
    session: Any = None
    busy: bool = False
    touched: float = field(default_factory=time.monotonic)


@dataclass
class Job:
    session_id: str
    status: str = "queued"
    events: list = field(default_factory=list)
    turn: dict | None = None
    error: Problem | None = None
    done: threading.Event = field(default_factory=threading.Event)
    touched: float = field(default_factory=time.monotonic)


class Demo:
    def __init__(self, data_dir: Path = ROOT / "data", env=None):
        env = os.environ if env is None else env
        self.data = data_dir
        self.model = env.get("LLM_MODEL", "").strip()
        self.url = env.get("LLM_BASE_URL", "").strip().rstrip("/")
        self.key = env.get("LLM_API_KEY", "").strip()
        self.extra_body = env.get("LLM_EXTRA_BODY", "")
        self.jobs: dict[str, Job] = {}
        self.sessions: dict[str, SessionEntry] = {}
        self.lock = threading.RLock()
        # Z3 uses a shared default native context. Run turns serially while HTTP polling stays responsive.
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="travel-demo")

    def local_reason(self):
        if not (self.data / "travelplanner.sqlite").is_file():
            return "本机缺少 TravelPlanner 数据库。"
        if any(importlib.util.find_spec(dep) is None for dep in ("langgraph", "yaml", "z3", "pydantic")):
            return "当前 Python 环境缺少项目运行依赖。"
        return ""

    def model_reason(self, probe=True):
        if not self.url or not self.model:
            return "请配置 LLM_BASE_URL 和 LLM_MODEL，连接实际模型服务。"
        try:
            url = urlsplit(self.url)
            _ = url.port
        except ValueError:
            return "模型服务地址配置无效。"
        if (
            url.scheme not in {"https", "http"}
            or not url.hostname
            or url.username is not None
            or url.password is not None
            or url.query
            or url.fragment
        ):
            return "模型服务地址配置无效。"
        local = url.hostname in {"localhost", "127.0.0.1", "::1"}
        if not local and not self.key:
            return "远程模型服务尚未配置访问密钥。"
        if importlib.util.find_spec("openai") is None:
            return "当前 Python 环境缺少模型客户端。"
        if probe:
            try:
                import httpx

                headers = {"Authorization": "Bearer " + self.key} if self.key else {}
                r = httpx.get(
                    self.url + "/models",
                    headers=headers,
                    timeout=3.0,
                    trust_env=not local,
                    follow_redirects=False,
                )
                if r.status_code in (401, 403):
                    return "模型服务未接受当前访问凭据。"
                r.raise_for_status()
                if not any(m.get("id") == self.model for m in r.json()["data"]):
                    return "模型服务未列出指定模型。"
            except Exception:
                return "暂时无法连接已配置的模型服务。"
        return ""

    def status(self):
        local = self.local_reason()
        reason = local or self.model_reason()
        marker = self.data / "sample-data.json"
        data_mode = "travelplanner"
        if marker.is_file() and json.loads(marker.read_text(encoding="utf8")).get("kind") == "course_sample":
            data_mode = "course_sample"
        return {
            "available": not reason,
            "localAvailable": not local,
            "dataMode": data_mode,
            "supportsRevisionGuard": True,
            "model": self.model,
            "reason": reason or "模型服务已连接。",
            "localReason": local,
        }

    def original_request(self, task_id):
        if not isinstance(task_id, str) or not re.fullmatch(r"validation-[0-9]{3}", task_id):
            raise Problem(400, "题目编号无效。")
        index = int(task_id.split("-")[1])
        try:
            with (self.data / "travelplanner" / "validation.jsonl").open(encoding="utf8") as rows:
                row = next((json.loads(v) for i, v in enumerate(rows) if i == index), None)
        except (OSError, ValueError):
            raise Problem(503, "本机缺少可读取的原题数据。") from None
        if row is None:
            raise Problem(404, "找不到这道原题。")
        return row["query"]

    def _discard(self, sid):
        entry = self.sessions.pop(sid, None)
        if entry:
            entry.directory.cleanup()

    def prune(self):
        with self.lock:
            now = time.monotonic()
            for sid, entry in list(self.sessions.items()):
                if not entry.busy and now - entry.touched > SESSION_TTL:
                    self._discard(sid)
            for jid, job in list(self.jobs.items()):
                if job.done.is_set() and (now - job.touched > SESSION_TTL or len(self.jobs) >= MAX_JOBS):
                    del self.jobs[jid]

    def submit(self, body):
        if not isinstance(body, dict) or set(body) - {"text", "taskId", "sessionId", "engine", "revisionGuard"}:
            raise Problem(400, "请求格式无效。")
        sid = body.get("sessionId")
        if "sessionId" in body and (not isinstance(sid, str) or not re.fullmatch(r"[a-f0-9]{32}", sid)):
            raise Problem(400, "会话编号无效。")
        if "taskId" in body:
            if sid or "text" in body:
                raise Problem(400, "请选择原题，或输入自己的需求。")
            text = self.original_request(body["taskId"])
        else:
            text = body.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > 4000:
            raise Problem(400, "请输入 1 至 4000 个字符的旅行需求。")
        with self.lock:
            self.prune()
            entry = self.sessions.get(sid)
            if sid is not None and entry is None:
                raise Problem(410, "会话已失效，请重新开始。")
            engine = body.get("engine", entry.engine if entry else "model")
            if not isinstance(engine, str) or engine not in ENGINES:
                raise Problem(400, "请选择可用的运行模式。")
            if entry and entry.engine != engine:
                raise Problem(409, "切换运行模式需要开启新会话。")
            guard = body.get("revisionGuard", entry.revision_guard if entry else False)
            if not isinstance(guard, bool):
                raise Problem(400, "修改前核对必须设置为开启或关闭。")
            if entry and entry.revision_guard != guard:
                raise Problem(409, "切换 D 修改前核对需要开启新会话。")
            if entry and entry.busy:
                raise Problem(409, "上一轮还在运行。")
            reason = self.local_reason() or (self.model_reason(probe=False) if engine == "model" else "")
            if reason:
                raise Problem(503, reason)
            if sum(e.busy for e in self.sessions.values()) >= MAX_PENDING:
                raise Problem(429, "本机任务队列已满，请稍后再试。")
            if entry is None:
                if len(self.sessions) >= MAX_SESSIONS:
                    self._discard(
                        min(
                            (k for k, e in self.sessions.items() if not e.busy),
                            key=lambda k: self.sessions[k].touched,
                        )
                    )
                sid = secrets.token_hex(16)
                entry = SessionEntry(
                    engine,
                    body.get("taskId", f"live-{sid}"),
                    tempfile.TemporaryDirectory(prefix="travel-demo-"),
                    revision_guard=guard,
                )
                self.sessions[sid] = entry
            elif entry.session is not None and len(entry.session.results) >= 32:
                raise Problem(409, "本会话已达 32 轮，请开启新会话。")
            entry.busy = True
            jid = secrets.token_hex(16)
            job = self.jobs[jid] = Job(sid)
            self.worker.submit(self._run, job, entry, text.strip())
            return jid, job

    def make_session(self, entry):
        from common.config import load_config
        from common.db import TravelDB
        from common.llm import LLMClient
        from modules.d_harness import Harness

        config = load_config("full_e2e")
        if entry.revision_guard:
            config.setdefault("features", {}).update(revision_guard=True, precise_revisions=True)
        llm = None
        if entry.engine == "model":
            try:
                extra = json.loads(self.extra_body) if self.extra_body else {}
                if not isinstance(extra, dict):
                    raise ValueError()
                if "qwen3" in self.model.lower():
                    extra.setdefault("chat_template_kwargs", {}).setdefault("enable_thinking", False)
            except (ValueError, AttributeError):
                raise Problem(503, "模型请求参数配置有误。") from None
            llm = LLMClient(
                model=self.model,
                base_url=self.url,
                api_key=self.key or "local-no-key",
                cache_dir=None,
                max_retries=0,
                extra_body=extra,
            )
        else:
            config["modules"]["constraint_manager"] = "rules"
            # A, B, C and D in this configuration make no LLM calls.
            llm = LLMClient(cache_dir=None, extra_body={})
        h = Harness(
            config, db=TravelDB(self.data / "travelplanner.sqlite"), llm=llm, trace_dir=entry.directory.name
        )
        if entry.engine == "local_rules":
            from modules.a_constraints.managers import RuleConstraintManager
            from ui.model_demo.local_language import adapt_local_request

            class LocalRules(RuleConstraintManager):
                def _interpret(self, message, user_message, prev, ctx):
                    normalized, question = adapt_local_request(message, initial=prev is None)
                    if (
                        question
                        and prev is None
                        and message != user_message
                        and re.search(r"[\u3400-\u9fff]", user_message)
                    ):
                        normalized, current_question = adapt_local_request(user_message, initial=True)
                        if current_question is None:
                            question = None
                    if question:
                        ops = [{"op": "clarify", "question": question}]
                        return self._apply(ops, message, prev, ctx), 1
                    return super()._interpret(normalized, user_message, prev, ctx)

            h.a = LocalRules(db=h.db, **config["params"]["constraint_manager"])
        return h.session(
            entry.task_id
        )  # Only the user's words enter A, including when starting from a saved question.

    def _run(self, job, entry, text):
        started_graph = False
        try:
            with self.lock:
                job.status = "running"
            if entry.engine == "model" and (reason := self.model_reason()):
                raise Problem(503, reason)
            if entry.session is None:
                entry.session = self.make_session(entry)
            session = entry.session
            from ui.model_demo.export_demo import TITLES, day_view, event_summary

            def emit(event):
                with self.lock:
                    job.events.append(event)

            # Tasks announce node entry before the work starts. The original tracer records its result.
            progress = {}
            with session.trace_path.open("a+", encoding="utf8") as trace:
                trace.seek(0, 2)
                started_graph = True
                for task in session.graph.stream(
                    {"user_message": text, "turn_meta": {}}, session.config, stream_mode="tasks"
                ):
                    for line in trace:
                        raw = json.loads(line)
                        event = event_summary(raw, session.h.db, progress)
                        if raw["kind"] == "solve" and raw["data"]["status"] == "error":
                            event["detail"] = "求解器报告错误。"
                        event.update(node=raw["kind"], kind="complete")
                        emit(event)
                    name = task.get("name")
                    if "input" in task and name in TITLES:
                        module, title = TITLES[name]
                        emit(
                            {
                                "module": module,
                                "title": title,
                                "detail": "正在执行",
                                "node": name,
                                "kind": "start",
                            }
                        )
            res = session.state()["result"]
            session.results.append(res)
            days = [day_view(session.h.db, d.model_dump()) for d in res.plan.days] if res.plan else []
            turn = {
                "turn": res.turn,
                "request": text,
                "outcome": res.outcome,
                "goldStatus": None,
                "cost": res.validation.recomputed_cost if res.plan and res.validation else None,
                "budget": res.spec.budget() if res.spec else None,
                "changed": res.changed_slots,
                "tools": res.budget.tool_calls,
                "tokens": res.budget.llm_tokens,
                "days": days,
                "events": list(job.events),
                "question": "\n".join(res.questions) or None,
                "response": res.message,
                "engine": entry.engine,
            }
            with self.lock:
                job.turn, job.status = turn, "done"
        except Exception as exc:
            err = (
                exc
                if isinstance(exc, Problem)
                else Problem(
                    503,
                    "本轮运行中断，请检查模型连接并重新开始。"
                    if entry.engine == "model"
                    else "本地运行中断，请检查项目依赖和数据库并重新开始。",
                )
            )
            with self.lock:
                job.error, job.status = err, "error"
                if started_graph or entry.session is None:
                    self._discard(job.session_id)
        finally:
            with self.lock:
                entry.touched = job.touched = time.monotonic()
                entry.busy = False
                job.done.set()

    def snapshot(self, jid):
        with self.lock:
            job = self.jobs.get(jid)
            if not job:
                raise Problem(404, "找不到这次运行。")
            out = {"status": job.status, "events": list(job.events)}
            if job.turn is not None:
                out["turn"] = job.turn
            if job.error:
                out["error"] = job.error.message
            return out

    def close(self):
        self.worker.shutdown(wait=True)
        with self.lock:
            for sid in list(self.sessions):
                self._discard(sid)


class DemoServer(ThreadingHTTPServer):
    def __init__(self, address, demo, assets=STATIC):
        self.demo, self.assets = demo, assets
        super().__init__(address, Handler)
        self.local_hosts = {f"{host}:{self.server_port}" for host in ("127.0.0.1", "localhost")}
        if self.server_port == 80:
            self.local_hosts.update(("127.0.0.1", "localhost"))
        self.preview_host = None
        if os.environ.get("CODESPACES") == "true":
            name = os.environ.get("CODESPACE_NAME", "")
            domain = os.environ.get("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN", "")
            dns_label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
            if re.fullmatch(dns_label, name) and re.fullmatch(rf"{dns_label}(?:\.{dns_label})+", domain):
                self.preview_host = f"{name}-{self.server_port}.{domain}"

    def allows(self, host, origin):
        if self.preview_host and host in (self.preview_host, self.preview_host + ":443"):
            return origin is None or origin == f"https://{self.preview_host}"
        if host not in self.local_hosts:
            return False
        return origin in (None, f"http://{host}") or (
            self.preview_host is not None and origin == f"https://{self.preview_host}"
        )

    def service_actions(self):
        self.demo.prune()


class Handler(BaseHTTPRequestHandler):
    def _send(self, body, status=200, mime="application/json; charset=utf-8"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode("utf8")
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def dispatch(self):
        try:
            host = self.headers.get("Host", "").lower()
            if not self.server.allows(host, self.headers.get("Origin")):
                raise Problem(403, "仅接受工作台同源访问。")
            path = urlsplit(self.path).path
            demo = self.server.demo
            if self.command == "GET":
                if path == "/api/status":
                    return self._send(demo.status())
                if m := re.fullmatch(r"/api/jobs/([a-f0-9]{32})", path):
                    return self._send(demo.snapshot(m[1]))
                name = "index.html" if path == "/" else path.removeprefix("/")
                if name not in FILES or not (self.server.assets / name).is_file():
                    raise Problem(404, "文件不存在。")
                return self._send(
                    (self.server.assets / name).read_bytes(),
                    mime=(mimetypes.guess_type(name)[0] or "application/octet-stream") + "; charset=utf-8",
                )
            if path not in {"/api/jobs", "/api/start", "/api/turn"}:
                raise Problem(404, "接口不存在。")
            if self.headers.get_content_type() != "application/json":
                raise Problem(415, "请使用 JSON 请求。")
            length = self.headers.get("Content-Length", "")
            if not length.isdecimal() or len(length) > 6 or not 0 < int(length) <= 24576:
                raise Problem(400, "请求正文无效或过长。")
            try:
                body = json.loads(self.rfile.read(int(length)))
            except (ValueError, UnicodeError):
                raise Problem(400, "JSON 正文无效。") from None
            if not isinstance(body, dict):
                raise Problem(400, "请输入有效的请求。")
            if (path == "/api/turn" and not body.get("sessionId")) or (
                path == "/api/start" and "sessionId" in body
            ):
                raise Problem(400, "会话参数无效。")
            jid, job = demo.submit(body)
            if path == "/api/jobs":
                return self._send({"jobId": jid, "sessionId": job.session_id}, 202)
            job.done.wait()
            if job.error:
                raise job.error
            self._send({"sessionId": job.session_id, "turn": job.turn})
        except Problem as exc:
            self._send({"error": exc.message}, exc.code)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            self._send({"error": "本机服务暂时无法处理请求。"}, 500)

    do_GET = do_POST = dispatch

    def log_message(self, fmt, *args):
        pass  # Request URLs may include session capabilities.


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--data-dir", type=Path, default=Path(os.environ.get("TRIPTRACE_DATA_DIR", ROOT / "data"))
    )
    args = parser.parse_args()
    demo = Demo(args.data_dir)
    try:
        with DemoServer(("127.0.0.1", args.port), demo) as server:
            print(f"旅行规划演示 http://127.0.0.1:{server.server_port}", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        demo.close()


if __name__ == "__main__":
    main()
