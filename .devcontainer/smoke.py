"""Verify the private trial through the same HTTP interface used by the browser."""

import json
import os
from urllib.request import Request, urlopen

PORT = int(os.environ.get("TRIPTRACE_PORT", "8765"))
HOST = f"{os.environ['CODESPACE_NAME']}-{PORT}.{os.environ['GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN']}"


def call(path, body=None):
    request = Request(
        f"http://127.0.0.1:{PORT}{path}",
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json", "Host": HOST, "Origin": f"https://{HOST}"},
    )
    with urlopen(request, timeout=60) as response:
        return json.load(response)


def main():
    status = call("/api/status")
    assert status["dataMode"] == "course_sample" and status["localAvailable"]
    result = call(
        "/api/start",
        {
            "engine": "local_rules",
            "text": "我想从华盛顿去默特尔比奇，2022年3月13日到3月15日，1人，预算1400美元。",
        },
    )
    session = result["sessionId"]
    first = result["turn"]
    update = call("/api/turn", {"sessionId": session, "text": "预算减少25%，保留酒店。"})["turn"]
    last = call("/api/turn", {"sessionId": session, "text": "换掉第2天的早餐。"})["turn"]
    assert [turn["budget"] for turn in (first, update, last)] == [1400, 1050, 1050]
    assert all(turn["outcome"] == "success" and turn["tokens"] == 0 for turn in (first, update, last))
    assert last["changed"] == ["day2.breakfast"]
    assert [day["hotel"] for day in first["days"]] == [day["hotel"] for day in last["days"]]
    assert {event["module"] for event in last["events"]} == {"A", "B", "C", "D"}
    print("Passed three live turns with the private forwarded URL and verified all four modules.")


if __name__ == "__main__":
    main()
