"""작업별 LLM과 호출 기록 (pipeline/llm_tasks.py)."""
import argparse
import asyncio
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml

from onair_engine.domain import (
    GenerationJob,
    Material,
    Prompt,
    Script,
    StationConfig,
    StationProfile,
)
from onair_engine.engine import EngineSettings, StationEngine, StationRejected
from onair_engine.main import apply_llm_args, load_config
from onair_engine.pipeline.llm import DummyLlmClient, LlmError, OpenAiLlmClient
from onair_engine.pipeline.llm_tasks import (
    STATION_TASKS,
    TASKS,
    LlmRouter,
    LlmSpec,
    TracedLlm,
    check_tasks,
    llm_job,
)
from onair_engine.pipeline.pipeline import GenerationPipeline
from onair_engine.prompt_data import CHAT, RECENT, data_block
from onair_engine.scenario import runner
from onair_engine.telemetry import Telemetry
from onair_engine.transport import StdoutTransport

ROOT = Path(__file__).resolve().parents[1]
RULES = ROOT / "config" / "safety_rules.yaml"
PROMPT = Prompt(system="당신은 DJ다.\n" + data_block(RECENT, "- 안녕하세요."),
                user="멘트를 작성하라.\n" + data_block(CHAT, "라면 먹어요"))
OPENAI = LlmSpec("openai", model="gpt-x", reasoning_effort="low")


@pytest.fixture
def telemetry(tmp_path):
    t = Telemetry(tmp_path / "m.sqlite", "st_t")
    yield t
    t.close()


@pytest.fixture
def server():
    """고정 응답을 돌려주는 openai 호환 서버 — reply를 바꿔 쓰고 requests를 본다."""
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            httpd.requests.append({"auth": self.headers["Authorization"], "json": body})
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(httpd.reply).encode())

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    httpd.requests, httpd.reply = [], _reply("안녕하세요.")
    httpd.url = f"http://127.0.0.1:{httpd.server_port}/v1"
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()


def _reply(content, finish_reason="stop", **usage):
    return {"choices": [{"message": {"content": content}, "finish_reason": finish_reason}], "usage": usage}


def _rows(path) -> list[dict]:
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in db.execute("SELECT * FROM llm_log ORDER BY rowid")]
    finally:
        db.close()


# --- 작업별 설정 ---

@pytest.mark.parametrize("raw, message", [
    ({"song_fits": {"model": "m"}}, "모르는 작업"),
    ({"song_fit": {"modle": "m"}}, "모르는 설정"),
    ({"song_fit": {}}, "비었습니다"),
    ({"song_fit": {"llm": "gpt"}}, "gpt"),
    ({"song_fit": {"base_url": "http://x/v1"}}, "model이 필요"),
    ({"song_fit": {"llm": "openai"}}, "model이 필요"),
    ({"song_fit": {"llm": "gemini", "base_url": "http://x/v1"}}, "openai 호환"),
    (["song_fit"], "꼴"),
])
def test_bad_task_settings_fail_when_read(raw, message):
    with pytest.raises((ValueError, TypeError), match=message):
        check_tasks(raw)


def test_only_the_named_task_uses_the_other_model(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "main")
    router = LlmRouter(OPENAI, {"song_fit": {"model": "small"}})
    script, fit = router.client("script"), router.client("song_fit")
    assert (script.model, fit.model) == ("gpt-x", "small")
    assert fit.reasoning_effort == "low"  # 모델만 바꾸면 나머지는 기본 LLM 그대로다
    assert all(router.client(t) is script for t in TASKS if t != "song_fit")


def test_other_server_does_not_inherit_provider_settings():
    router = LlmRouter(OPENAI, {"song_fit": {"base_url": "http://x/v1", "model": "small", "timeout_sec": 3}})
    fit = router.client("song_fit")
    assert (fit.reasoning_effort, fit._timeout) == (None, 3.0)


def test_main_key_is_not_sent_to_another_server(monkeypatch, server):
    monkeypatch.setenv("OPENAI_API_KEY", "main-secret")
    monkeypatch.setenv("LOCAL_KEY", "local-secret")
    route = {"base_url": server.url, "model": "small"}
    asyncio.run(LlmRouter(OPENAI, {"song_fit": route}).client("song_fit").generate(PROMPT))
    asyncio.run(LlmRouter(OPENAI, {"song_fit": {**route, "api_key_env": "LOCAL_KEY"}})
                .client("song_fit").generate(PROMPT))
    assert [r["auth"] for r in server.requests] == [None, "Bearer local-secret"]


def test_missing_key_variable_fails_at_start(monkeypatch):
    monkeypatch.delenv("LOCAL_KEY", raising=False)
    router = LlmRouter(OPENAI, {"song_fit": {"base_url": "http://x/v1", "model": "m", "api_key_env": "LOCAL_KEY"}})
    with pytest.raises(RuntimeError, match="LOCAL_KEY"):
        router.client("song_fit")


def _config(tmp_path, **pipeline) -> Path:
    raw = yaml.safe_load((ROOT / "config" / "station.example.yaml").read_text(encoding="utf-8"))
    raw["station"]["profile"] = str(ROOT / raw["station"]["profile"])
    raw["pipeline"].update(pipeline)
    path = tmp_path / "station.yaml"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    return path


def test_config_file_settings(tmp_path):
    _, settings = load_config(ROOT / "config" / "station.example.yaml")
    assert (settings.llm_trace, settings.llm_tasks) == ("full", {})
    _, settings = load_config(_config(tmp_path, llm_trace=False, llm_tasks={"song_fit": {"model": "m"}}))
    assert (settings.llm_trace, settings.llm_tasks) == ("off", {"song_fit": {"model": "m"}})
    with pytest.raises(ValueError, match="llm_trace"):
        load_config(_config(tmp_path, llm_trace="all"))
    with pytest.raises(ValueError, match="모르는 작업"):
        load_config(_config(tmp_path, llm_tasks={"nope": {"model": "m"}}))


@pytest.mark.parametrize("llm, kept", [("dummy", False), ("openai", True)])
def test_dummy_run_does_not_call_task_models(llm, kept):
    settings = EngineSettings(llm_tasks={"song_fit": {"llm": "gemini"}})
    apply_llm_args(settings, argparse.Namespace(llm=llm, llm_model=None, llm_base_url=None,
                                                llm_reasoning_effort=None))
    assert bool(settings.llm_tasks) is kept


def test_scenario_reads_the_task_file(tmp_path):
    path = tmp_path / "tasks.yaml"
    path.write_text("song_fit: {model: small}\n", encoding="utf-8")
    tasks = runner._llm_tasks_file(str(path))
    args = argparse.Namespace(llm=None, llm_model=None, llm_base_url=None, llm_reasoning_effort=None,
                              tts="sim", llm_tasks=tasks)
    settings = runner._settings(args, tmp_path)
    assert (settings.llm_tasks, settings.llm_trace) == ({"song_fit": {"model": "small"}}, "full")
    assert runner._llm_meta(args)["tasks"] == tasks
    path.write_text("nope: {model: small}\n", encoding="utf-8")
    with pytest.raises(argparse.ArgumentTypeError, match="모르는 작업"):
        runner._llm_tasks_file(str(path))


# --- 호출 기록 ---

def test_trace_off_returns_the_client_itself(telemetry):
    assert isinstance(LlmRouter(LlmSpec("dummy"), telemetry=telemetry).client("script"), DummyLlmClient)
    with pytest.raises(ValueError, match="llm_trace"):
        LlmRouter(LlmSpec("dummy"), trace="all")


def test_full_trace_keeps_raw_output_and_tokens(tmp_path, telemetry, server):
    server.reply = _reply("**DJ 밤:** 안녕하세요.", prompt_tokens=900, completion_tokens=130,
                          completion_tokens_details={"reasoning_tokens": 40},
                          prompt_tokens_details={"cached_tokens": 512})
    router = LlmRouter(OPENAI, {"script": {"base_url": server.url, "model": "small"}},
                       telemetry=telemetry, trace="full")

    async def run():
        with llm_job("job_1", "talk_block"):
            return await router.client("script").generate(PROMPT)

    assert asyncio.run(run()).text == "안녕하세요."  # 부르는 쪽이 받는 것은 그대로다
    row, = _rows(tmp_path / "m.sqlite")
    assert row["output"] == "**DJ 밤:** 안녕하세요."  # 다듬기 전 원문
    assert (row["system"], row["user"]) == (PROMPT.system, PROMPT.user)
    assert (row["tokens_in"], row["tokens_out"], row["tokens_reasoning"], row["tokens_cached"]) == (900, 130, 40, 512)
    assert (row["station_id"], row["task"], row["method"], row["job_id"], row["step"]) == (
        "st_t", "script", "generate", "job_1", "talk_block")
    assert (row["llm"], row["model"], row["base_url"], row["result"]) == ("openai", "small", server.url, "ok")
    assert row["labels"] == f"{RECENT}, {CHAT}"
    assert row["latency_sec"] >= 0 and row["error"] is None


def test_usage_trace_leaves_out_text(tmp_path, telemetry, server):
    server.reply = _reply("비밀", prompt_tokens=10, completion_tokens=2)
    router = LlmRouter(OPENAI, {"song_fit": {"base_url": server.url, "model": "small"}},
                       telemetry=telemetry, trace="usage")
    asyncio.run(router.client("song_fit").complete(PROMPT, max_tokens=50))
    row, = _rows(tmp_path / "m.sqlite")
    assert (row["system"], row["user"], row["output"]) == (None, None, None)
    assert (row["tokens_in"], row["method"]) == (10, "complete")


def _traced(inner, telemetry) -> TracedLlm:
    return TracedLlm(inner, "script", LlmSpec("dummy"), telemetry, full=True)


@pytest.mark.parametrize("reply, result", [
    (_reply("안녕하세요. 오늘은", finish_reason="length", completion_tokens=5), "truncated"),
    (_reply("", finish_reason="content_filter", completion_tokens=0), "refused"),
    (_reply("REJECT", completion_tokens=1), "refused"),
])
def test_result_tells_how_the_call_ended(tmp_path, telemetry, server, reply, result):
    server.reply = reply
    asyncio.run(_traced(OpenAiLlmClient("m", base_url=server.url), telemetry).generate(PROMPT))
    assert _rows(tmp_path / "m.sqlite")[0]["result"] == result


def test_failed_call_keeps_the_tokens_it_spent(tmp_path, telemetry, server):
    server.reply = _reply("", finish_reason="length", completion_tokens=1000)
    with pytest.raises(LlmError, match="reasoning_effort"):
        asyncio.run(_traced(OpenAiLlmClient("m", base_url=server.url), telemetry).generate(PROMPT))
    row, = _rows(tmp_path / "m.sqlite")
    assert (row["result"], row["tokens_out"]) == ("error", 1000)
    assert "reasoning_effort" in row["error"]


def test_cancelled_call_is_recorded(tmp_path, telemetry):
    async def run():
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(_traced(DummyLlmClient(delay_sec=30), telemetry).generate(PROMPT), 0.05)

    asyncio.run(run())
    assert _rows(tmp_path / "m.sqlite")[0]["result"] == "cancelled"


def test_concurrent_calls_do_not_mix(tmp_path, telemetry, server):
    """동시에 도는 호출의 출력과 멘트가 서로 섞이지 않는다."""
    class Echo(OpenAiLlmClient):
        async def _call(self, prompt, max_tokens):
            await asyncio.sleep(0.05 if prompt.user == "a" else 0.01)
            server.reply = _reply(prompt.user)
            return await super()._call(prompt, max_tokens)

    llm = _traced(Echo("m", base_url=server.url), telemetry)

    async def one(name):
        with llm_job(f"job_{name}", "talk"):
            await llm.complete(Prompt(system="", user=name), max_tokens=10)

    async def run():
        await asyncio.gather(one("a"), one("b"))

    asyncio.run(run())
    assert {(r["job_id"], r["user"], r["output"]) for r in _rows(tmp_path / "m.sqlite")} == {
        ("job_a", "a", "a"), ("job_b", "b", "b")}


def test_trace_failure_does_not_break_the_call(tmp_path):
    telemetry = Telemetry(tmp_path / "m.sqlite", "st_t")
    telemetry.close()  # 방송이 끝난 뒤에 돌아온 호출
    assert isinstance(asyncio.run(_traced(DummyLlmClient(delay_sec=0), telemetry).generate(PROMPT)), Script)


# --- 엔진 ---

def _engine(tmp_path, **settings) -> StationEngine:
    return StationEngine(
        StationConfig(station_id="st_t", topic="겨울 간식", broadcast_minutes=10,
                      profile=StationProfile(dj_name="밤", tone="차분한 존댓말", concept="밤 라디오")),
        EngineSettings(audio_dir=tmp_path / "audio", sqlite_path=tmp_path / "m.sqlite",
                       safety_rules_path=RULES, formats_dir=ROOT / "config" / "formats",
                       chat_rules_path=ROOT / "config" / "chat_rules.yaml",
                       news_feeds_path=ROOT / "config" / "news_feeds.yaml", target_buffer_sec=1e9, **settings),
        StdoutTransport())


def test_engine_gives_each_part_its_own_task(tmp_path):
    engine = _engine(tmp_path, llm_trace="full", emit_song_picks=True)
    used = {engine.scheduler.pipeline.llm.task, engine.topic_plan._llm.task, engine.topic_plan._facts_llm.task,
            engine.story_judge._llm.task, engine.song_fit._llm.task, engine.song_picker._llm.task,
            engine.scheduler.tone_judge._llm.task, engine._llms["dilemmas"].task}
    assert used == set(STATION_TASKS)
    engine.telemetry.close()


def test_broadcast_records_scripts_with_their_job(tmp_path):
    engine = _engine(tmp_path, llm_trace="full")
    asyncio.run(asyncio.wait_for(engine.run(max_segments=3), timeout=60))
    rows = _rows(tmp_path / "m.sqlite")
    scripts = [r for r in rows if r["task"] == "script" and r["result"] == "ok"]
    assert len(scripts) >= 3 and all(r["step"] and r["output"] for r in scripts)
    db = sqlite3.connect(tmp_path / "m.sqlite")
    jobs = {j for j, in db.execute("SELECT job_id FROM generation_log WHERE stage = 'llm'")}
    db.close()
    assert {r["job_id"] for r in scripts} <= jobs
    plan = next(r for r in rows if r["task"] == "topic_plan")
    assert plan["job_id"] is None  # 멘트와 무관한 호출


def test_station_is_rejected_when_a_task_model_cannot_start(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(StationRejected, match="llm_unavailable"):
        _engine(tmp_path, llm_tasks={"dilemmas": {"llm": "gemini"}})


def test_hedged_script_calls_share_the_job(tmp_path, telemetry):
    """예비 호출은 새 태스크로 나가지만 같은 멘트의 기록으로 남는다."""
    engine = _engine(tmp_path, llm_trace="full")
    pipeline: GenerationPipeline = engine.scheduler.pipeline
    pipeline.llm.inner.delay_sec = 0.2
    job = GenerationJob(corner_type="talk", step="talk", material=Material(), job_id="job_h")

    async def run():
        with llm_job("job_h", "talk"):
            await pipeline._retry(job, "llm", lambda: pipeline.llm.generate(PROMPT), hedge_after=0.05)
        await asyncio.sleep(0.05)

    asyncio.run(run())
    rows = _rows(tmp_path / "m.sqlite")
    assert sorted(r["result"] for r in rows) == ["cancelled", "ok"]
    assert {r["job_id"] for r in rows} == {"job_h"}
    engine.telemetry.close()

