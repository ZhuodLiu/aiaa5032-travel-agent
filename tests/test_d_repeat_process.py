from concurrent.futures import ProcessPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from openai import APIConnectionError

from scripts import run_experiment


def _exercise_repeat(checkpoints, resume):
    args = SimpleNamespace(resume=resume, official=False, gold_score=False)
    harness = SimpleNamespace(llm=SimpleNamespace(), db=None)
    tasks = [{"task_id": "first", "index": 0}, {"task_id": "second", "index": 1}]

    def run_dialogue(_h, task_id, _row, _scenarios, repeat, *_):
        if task_id == "first" and resume:
            raise AssertionError("completed dialogue reran")
        if task_id == "second" and not resume:
            req = httpx.Request("POST", "https://private.example/endpoint", headers={"Authorization": "secret-test"})
            raise APIConnectionError(request=req, message="error at private.example with secret-test")
        return [{"task_id": task_id, "repeat": repeat, "turn": 0, "outcome": "success"}]

    with patch.object(run_experiment, "Harness", return_value=harness), patch.object(
        run_experiment, "run_dialogue", side_effect=run_dialogue
    ):
        return run_experiment._repeat_process({}, tasks, {}, [{}, {}], 2, checkpoints, args, "test")


def test_failed_repeat_crosses_process_boundary_and_resumes(tmp_path):
    with ProcessPoolExecutor(max_workers=1) as pool:
        with pytest.raises(RuntimeError, match=r"^repeat 2 failed: openai\.APIConnectionError$") as error:
            pool.submit(_exercise_repeat, tmp_path, False).result(timeout=30)
        remote_traceback = str(error.value.__cause__)
        assert "private.example" not in remote_traceback and "secret-test" not in remote_traceback
        saved = tmp_path / "r2-task0001.json"
        before = saved.read_bytes()
        assert not (tmp_path / "r2-task0002.json").exists()
        rows = pool.submit(_exercise_repeat, tmp_path, True).result(timeout=30)
    assert [r["task_id"] for r in rows] == ["first", "second"]
    assert saved.read_bytes() == before
