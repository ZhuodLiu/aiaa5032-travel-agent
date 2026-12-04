"""Exercise the localhost API, real graph, and a test-only OpenAI endpoint."""

import http.client
import json
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from ui.model_demo.serve import Demo, DemoServer


@contextmanager
def running(server):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
        if isinstance(server, DemoServer):
            server.demo.close()


def request(port, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request(
            "GET" if body is None else "POST",
            path,
            body=json.dumps(body, ensure_ascii=False).encode() if body is not None else None,
            headers={"Content-Type": "application/json", **(headers or {})},
        )
        response = conn.getresponse()
        raw = response.read()
        return response.status, json.loads(raw) if "json" in response.getheader("Content-Type") else raw
    finally:
        conn.close()


def poll(port, jid, predicate):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        code, row = request(port, "/api/jobs/" + jid)
        assert code == 200
        if predicate(row):
            return row
        time.sleep(0.02)
    pytest.fail(f"job did not reach the expected state: {row}")


@pytest.fixture
def data(tmp_path, mini_db, task):
    data = tmp_path / "data"
    (data / "travelplanner").mkdir(parents=True)
    (data / "travelplanner.sqlite").symlink_to(mini_db.path)
    (data / "travelplanner/validation.jsonl").write_text(json.dumps(task) + "\n")
    return data


def test_offline_static_and_no_implicit_model_endpoint(data, tmp_path):
    assets = tmp_path / "web"
    assets.mkdir()
    (assets / "index.html").write_text("offline page")
    demo = Demo(data, env={})
    with running(DemoServer(("127.0.0.1", 0), demo, assets)) as port:
        assert request(port, "/") == (200, b"offline page")
        status = request(port, "/api/status")[1]
        assert status["localAvailable"] and not status["available"]
        assert request(port, "/api/start", {"text": "Plan a vacation."})[0] == 503
        assert request(port, "/api/jobs", {"text": "Hi"}, {"Origin": "https://other.example"})[0] == 403
        assert request(port, "/api/start", {"taskId": "../../secret"})[0] == 400
        assert request(port, "/serve.py")[0] == 404


def test_private_codespace_origin_and_course_fixture(data, monkeypatch):
    monkeypatch.setenv("CODESPACES", "true")
    monkeypatch.setenv("CODESPACE_NAME", "triptrace-example")
    monkeypatch.setenv("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN", "app.github.dev")
    (data / "sample-data.json").write_text(json.dumps({"kind": "course_sample"}))
    demo = Demo(data, env={})
    with running(DemoServer(("127.0.0.1", 0), demo)) as port:
        preview = f"triptrace-example-{port}.app.github.dev"
        origin = f"https://{preview}"
        for host in (preview, f"localhost:{port}", f"127.0.0.1:{port}"):
            code, status = request(port, "/api/status", headers={"Host": host, "Origin": origin})
            assert code == 200 and status["dataMode"] == "course_sample"
        assert (
            request(port, "/api/status", headers={"Host": preview, "Origin": "https://unrelated.example"})[0]
            == 403
        )
        assert request(port, "/api/status", headers={"Host": "other-8765.app.github.dev"})[0] == 403


def test_external_model_live_progress_then_same_session_and_failures(data):
    entered, release = threading.Event(), threading.Event()
    messages = []
    fail = threading.Event()

    class Endpoint(BaseHTTPRequestHandler):
        def send_json(self, code, value):
            raw = json.dumps(value).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path == "/v1/models" and self.headers["Authorization"] == "Bearer test-only-secret":
                self.send_json(200, {"data": [{"id": "qwen3-test"}]})
            else:
                self.send_json(401, {})

        def do_POST(self):
            assert self.path == "/v1/chat/completions"
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            messages.append(json.loads(body["messages"][1]["content"]))
            if fail.is_set():
                self.send_json(503, {"error": {"message": "private-upstream-diagnostic"}})
                return
            if len(messages) == 1:
                entered.set()
                assert release.wait(5)
                ops = [
                    {
                        "op": "set_trip",
                        "org": "Alpha",
                        "dest": "Beta",
                        "days": 3,
                        "dates": ["2022-03-01", "2022-03-02", "2022-03-03"],
                        "people_number": 2,
                        "source": "from Alpha to Beta",
                    },
                    {"op": "set_budget", "value": 1000, "source": "$1,000"},
                ]
            else:
                ops = [{"op": "set_budget", "value": 900, "source": "$900"}]
            self.send_json(
                200,
                {
                    "id": "local-test",
                    "model": "qwen3-test",
                    "object": "chat.completion",
                    "created": 1,
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {"role": "assistant", "content": json.dumps({"ops": ops})},
                        }
                    ],
                    "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
                },
            )

        def log_message(self, *args):
            pass

    with running(ThreadingHTTPServer(("127.0.0.1", 0), Endpoint)) as model_port:
        env = {
            "LLM_MODEL": "qwen3-test",
            "LLM_BASE_URL": f"http://127.0.0.1:{model_port}/v1",
            "LLM_API_KEY": "test-only-secret",
        }
        with running(DemoServer(("127.0.0.1", 0), Demo(data, env))) as port:
            assert request(port, "/api/status")[1]["available"]
            code, submitted = request(port, "/api/jobs", {"taskId": "validation-000"})
            assert code == 202
            sid = submitted["sessionId"]
            try:
                assert entered.wait(4)
                partial = poll(port, submitted["jobId"], lambda r: bool(r["events"]))
                assert partial["status"] == "running"
                assert [(e["node"], e["kind"]) for e in partial["events"]] == [("parse", "start")]
                assert request(port, "/api/jobs", {"text": "One more change", "sessionId": sid})[0] == 409
            finally:
                release.set()
            row = poll(port, submitted["jobId"], lambda r: r["status"] == "done")
            assert {e["module"] for e in row["events"]} == {"A", "B", "C", "D"}
            assert row["turn"]["goldStatus"] is None
            assert row["turn"]["outcome"] == "success" and len(row["turn"]["days"]) == 3
            assert row["turn"]["tokens"] == 20 and "given_trip" not in messages[0]
            code, result = request(port, "/api/turn", {"sessionId": sid, "text": "Set the budget to $900."})
            assert code == 200 and result["turn"]["turn"] == 1 and result["turn"]["budget"] == 900
            assert messages[1]["current_state"] is not None
            assert (
                request(port, "/api/jobs", {"sessionId": sid, "text": "x", "engine": "local_rules"})[0] == 409
            )
            fail.set()
            code, err = request(port, "/api/turn", {"sessionId": sid, "text": "Change it."})
            assert (
                code == 503
                and "private-upstream-diagnostic" not in str(err)
                and "test-only-secret" not in str(err)
            )
            assert request(port, "/api/turn", {"sessionId": sid, "text": "Another turn"})[0] == 410


@pytest.mark.db
def test_free_chinese_local_request_without_model_reaches_reference_validator():
    text = "2022年3月13日至3月15日，1人从华盛顿到默特尔海滩，预算3000美元。"
    demo = Demo(env={})
    with running(DemoServer(("127.0.0.1", 0), demo)) as port:
        code, res = request(port, "/api/start", {"text": text, "engine": "local_rules"})
        assert code == 200
        turn = res["turn"]
        assert turn["request"] == text and turn["outcome"] == "success", turn["question"]
        assert turn["tokens"] == 0 and turn["budget"] == 3000 and turn["cost"] <= 3000
        assert len(turn["days"]) == 3 and turn["days"][1]["attractions"]
        assert any(
            e["node"] == "validate" and e["kind"] == "complete" and "pass" in e["detail"]
            for e in turn["events"]
        )
        code, res = request(
            port, "/api/turn", {"sessionId": res["sessionId"], "text": "预算减少25%，保留酒店。"}
        )
        assert code == 200 and res["turn"]["budget"] == 2250 and res["turn"]["turn"] == 1


def test_local_clarification_is_real_graph_outcome_and_can_resume(data):
    with running(DemoServer(("127.0.0.1", 0), Demo(data, {}))) as port:
        code, res = request(port, "/api/start", {"text": "我想去旅行。", "engine": "local_rules"})
        assert code == 200 and res["turn"]["outcome"] == "clarify" and res["turn"]["question"]
        assert {e["module"] for e in res["turn"]["events"]} == {"A", "D"}
        code, follow = request(
            port,
            "/api/turn",
            {
                "sessionId": res["sessionId"],
                "text": "从Alpha到Beta，2022年3月1日至3月3日，2人，预算1000美元。",
            },
        )
        assert code == 200 and follow["turn"]["outcome"] == "success"


def test_revision_guard_is_optional_and_fixed_per_conversation(data):
    body = {"text": "从Alpha到Beta，2022年3月1日至3月3日，2人，预算1000美元。", "engine": "local_rules"}
    with running(DemoServer(("127.0.0.1", 0), Demo(data, {}))) as port:
        assert request(port, "/api/status")[1]["supportsRevisionGuard"] is True
        for invalid in ("true", 1, None):
            assert request(port, "/api/jobs", {**body, "revisionGuard": invalid})[0] == 400
        for enabled in (False, True):
            code, first = request(port, "/api/start", {**body, **({"revisionGuard": True} if enabled else {})})
            assert code == 200 and first["turn"]["outcome"] == "success"
            follow = {"sessionId": first["sessionId"], "text": "Keep the hotel."}
            assert request(port, "/api/jobs", {**follow, "revisionGuard": not enabled})[0] == 409
            code, response = request(port, "/api/turn", follow)
            assert code == 200 and response["turn"]["outcome"] == "success"
            nodes = {e["node"] for e in response["turn"]["events"]}
            assert ("revision_guard" in nodes) == enabled
