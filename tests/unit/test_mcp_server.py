"""MCP server (M109): tools driven through an in-process MCP client.

The gateway is faked at the HTTP layer, so the SDK's request building and
error mapping are exercised too.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from pathlib import Path

import httpx
import pytest

pytest.importorskip("mcp")
pytest.importorskip("dalston_mcp")

from dalston_mcp.config import MAX_WAIT_SECONDS, Config, load_config  # noqa: E402
from dalston_mcp.formatting import (  # noqa: E402
    fit,
    paragraph_blocks,
    render_transcript,
    segment_blocks,
)
from dalston_mcp.paths import PathNotAllowedError, resolve_audio_path  # noqa: E402
from dalston_mcp.server import build_server  # noqa: E402
from dalston_sdk import AsyncDalston  # noqa: E402
from dalston_sdk.types import Segment, Transcript  # noqa: E402
from mcp import Client  # noqa: E402

JOB_ID = "11111111-1111-1111-1111-111111111111"


def _job(status: str = "completed", segments: int = 3, **extra) -> dict:
    body: dict = {
        "id": JOB_ID,
        "status": status,
        "created_at": "2026-01-01T10:00:00Z",
        "display_name": "meeting.wav",
    }
    if status == "completed":
        segs = [
            {
                "id": i,
                "start": float(i * 5),
                "end": float(i * 5 + 4),
                "text": f"Sentence number {i}.",
                "speaker": f"SPEAKER_{i % 2:02d}" if extra.get("speakers") else None,
            }
            for i in range(segments)
        ]
        body.update(
            text=" ".join(s["text"] for s in segs),
            segments=segs,
            language_code="en",
        )
    body.update({k: v for k, v in extra.items() if k != "speakers"})
    return body


class FakeGateway:
    """Answers the handful of routes the tools use and records requests."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.submit: dict = _job()
        self.jobs: list[dict] = []  # successive answers to GET job
        self.models: list[dict] = []
        self.pull: dict = {"message": "Download started", "status": "downloading"}

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path, method = request.url.path, request.method
        if method == "POST" and path == "/v1/audio/transcriptions":
            if "status_code" in self.submit:
                return httpx.Response(self.submit["status_code"], json=self.submit)
            return httpx.Response(200, json=self.submit)
        if method == "GET" and path == f"/v1/audio/transcriptions/{JOB_ID}":
            if not self.jobs:
                return httpx.Response(
                    404,
                    json={"error": {"code": "not_found", "message": "Job not found"}},
                )
            answer = self.jobs.pop(0) if len(self.jobs) > 1 else self.jobs[0]
            return httpx.Response(200, json=answer)
        if method == "GET" and path == "/v1/audio/transcriptions":
            return httpx.Response(
                200,
                json={
                    "jobs": [_job() | {"audio_duration_seconds": 75.0}],
                    "cursor": "next-page",
                    "has_more": True,
                },
            )
        if method == "GET" and path == "/v1/models":
            return httpx.Response(200, json={"data": self.models})
        if method == "POST" and path.endswith("/pull"):
            model = path.removeprefix("/v1/models/").removesuffix("/pull")
            if model == "nope":
                return httpx.Response(
                    404,
                    json={
                        "error": {
                            "code": "not_found",
                            "message": "Model not found: nope. Did you mean: whisper-base?",
                        }
                    },
                )
            return httpx.Response(200, json=self.pull | {"model_id": "org/model"})
        if method == "GET" and path.startswith("/v1/models/"):
            return httpx.Response(200, json=self.models[0])
        if path == "/health":
            return httpx.Response(200, json={"status": "healthy"})
        if path == "/v1/engines":
            return httpx.Response(500, json={"error": {"message": "boom"}})
        return httpx.Response(404, json={"detail": "no route"})


@pytest.fixture
def gateway() -> FakeGateway:
    return FakeGateway()


@pytest.fixture
def audio(tmp_path: Path) -> Path:
    path = tmp_path / "recordings" / "meeting.wav"
    path.parent.mkdir()
    path.write_bytes(b"RIFF....WAVE")
    return path


def _server(gateway: FakeGateway, allowed: Path, **config):
    sdk = AsyncDalston(base_url="http://dalston.test")
    handler = config.pop("handler", gateway.handler)
    sdk._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cfg = Config(
        server_url="http://dalston.test",
        api_key=None,
        allowed_dirs=(allowed,),
        wait_seconds=config.pop("wait_seconds", 5),
        **config,
    )
    return build_server(cfg, client=sdk, ensure_local_server=False)


def _text(result) -> str:
    return "\n".join(block.text for block in result.content)


class TestToolSurface:
    async def test_seven_tools_with_annotations(self, gateway, tmp_path) -> None:
        async with Client(_server(gateway, tmp_path)) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
        assert set(tools) == {
            "transcribe",
            "get_job",
            "list_jobs",
            "get_transcript",
            "list_models",
            "pull_model",
            "server_status",
        }
        read_only = {n for n, t in tools.items() if t.annotations.read_only_hint}
        assert read_only == set(tools) - {"transcribe", "pull_model"}
        assert not any(t.annotations.destructive_hint for t in tools.values())
        assert all(len(t.description) > 80 for t in tools.values())
        assert "ctx" not in tools["transcribe"].input_schema["properties"]


class TestTranscribe:
    async def test_returns_the_transcript(self, gateway, audio) -> None:
        async with Client(_server(gateway, audio.parent)) as client:
            result = await client.call_tool("transcribe", {"source": str(audio)})
        assert not result.is_error
        text = _text(result)
        assert "Sentence number 0. Sentence number 1." in text
        assert JOB_ID in text and "language: en" in text
        body = gateway.requests[0].content
        assert b'name="model"' in body and b"auto" in body
        assert b"meeting.wav" in body

    async def test_speaker_labels_and_segments_output(self, gateway, audio) -> None:
        gateway.submit = _job(speakers=True)
        async with Client(_server(gateway, audio.parent)) as client:
            text = _text(
                await client.call_tool(
                    "transcribe",
                    {"source": str(audio), "speakers": True, "output": "segments"},
                )
            )
        assert "[0:00-0:04] SPEAKER_00: Sentence number 0." in text
        assert b"diarize" in gateway.requests[0].content

    async def test_srt_is_built_locally(self, gateway, audio) -> None:
        async with Client(_server(gateway, audio.parent)) as client:
            text = _text(
                await client.call_tool(
                    "transcribe", {"source": str(audio), "output": "srt"}
                )
            )
        assert text.startswith("1\n00:00:00,000 --> 00:00:04,000\nSentence number 0.")
        assert len(gateway.requests) == 1

    async def test_url_is_passed_to_the_server_not_read(
        self, gateway, tmp_path
    ) -> None:
        async with Client(_server(gateway, tmp_path)) as client:
            result = await client.call_tool(
                "transcribe", {"source": "https://example.com/a.mp3"}
            )
        assert not result.is_error
        assert (
            b"audio_url=https%3A%2F%2Fexample.com%2Fa.mp3"
            in gateway.requests[0].content
        )

    async def test_wait_budget_hands_back_a_job_id(self, gateway, audio) -> None:
        gateway.submit = _job("running", progress=40, current_stage="transcribe")
        gateway.jobs = [_job("running", progress=60)]
        async with Client(_server(gateway, audio.parent)) as client:
            result = await client.call_tool(
                "transcribe", {"source": str(audio), "wait_seconds": 1}
            )
        text = _text(result)
        assert not result.is_error
        assert "still running" in text and "60% done" in text
        assert f'get_job(job_id="{JOB_ID}"' in text

    async def test_slow_submission_returns_within_the_wait(
        self, gateway, audio
    ) -> None:
        """The local server answers a submission only when the transcript is done."""
        release = asyncio.Event()

        async def slow(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                await release.wait()
            return gateway.handler(request)

        server = _server(gateway, audio.parent, handler=slow)
        async with Client(server) as client:
            started = time.monotonic()
            first = _text(
                await client.call_tool(
                    "transcribe", {"source": str(audio), "wait_seconds": 0}
                )
            )
            assert time.monotonic() - started < 2
            pending_id = re.search(r"pending-[0-9a-f]{8}", first).group(0)
            assert f'get_job(job_id="{pending_id}", wait_seconds=60)' in first

            still = _text(await client.call_tool("get_job", {"job_id": pending_id}))
            assert "Still transcribing" in still

            release.set()
            done = _text(
                await client.call_tool(
                    "get_job", {"job_id": pending_id, "wait_seconds": 5}
                )
            )
            assert "Sentence number 0." in done

            # Collected: from here on the job goes by the server's id.
            gone = await client.call_tool("get_job", {"job_id": pending_id})
            assert gone.is_error and "Transcribe the file again" in _text(gone)
            again = _text(await client.call_tool("get_transcript", {"job_id": JOB_ID}))
            assert "Sentence number 0." in again

    async def test_slow_submission_that_fails_reports_the_error(
        self, gateway, audio
    ) -> None:
        release = asyncio.Event()
        gateway.submit = {
            "status_code": 400,
            "error": {"code": "bad_audio", "message": "Cannot decode audio"},
        }

        async def slow(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                await release.wait()
            return gateway.handler(request)

        async with Client(_server(gateway, audio.parent, handler=slow)) as client:
            first = _text(
                await client.call_tool(
                    "transcribe", {"source": str(audio), "wait_seconds": 0}
                )
            )
            pending_id = re.search(r"pending-[0-9a-f]{8}", first).group(0)
            release.set()
            result = await client.call_tool(
                "get_job", {"job_id": pending_id, "wait_seconds": 5}
            )
        assert result.is_error and "Cannot decode audio" in _text(result)

    async def test_stalled_status_request_does_not_outlast_the_wait(
        self, gateway, audio
    ) -> None:
        gateway.submit = _job(status="running")

        async def stalled(request: httpx.Request) -> httpx.Response:
            if request.method == "GET" and JOB_ID in request.url.path:
                await asyncio.sleep(30)
            return gateway.handler(request)

        async with Client(_server(gateway, audio.parent, handler=stalled)) as client:
            started = time.monotonic()
            result = await client.call_tool(
                "transcribe", {"source": str(audio), "wait_seconds": 2}
            )
        assert time.monotonic() - started < 6
        assert not result.is_error
        assert f'get_job(job_id="{JOB_ID}", wait_seconds=60)' in _text(result)

    async def test_get_job_first_lookup_is_bounded(
        self, gateway, audio, monkeypatch
    ) -> None:
        from dalston_mcp.tools import transcribe as transcribe_tools

        monkeypatch.setattr(transcribe_tools, "_LOOKUP_SECONDS", 1.0)

        async def stalled(request: httpx.Request) -> httpx.Response:
            if request.method == "GET" and JOB_ID in request.url.path:
                await asyncio.sleep(30)
            return gateway.handler(request)

        async with Client(_server(gateway, audio.parent, handler=stalled)) as client:
            started = time.monotonic()
            result = await client.call_tool("get_job", {"job_id": JOB_ID})
        assert time.monotonic() - started < 5
        assert not result.is_error
        assert f'get_job(job_id="{JOB_ID}", wait_seconds=60)' in _text(result)

    async def test_wait_reports_progress_then_finishes(self, gateway, audio) -> None:
        gateway.submit = _job("pending")
        gateway.jobs = [_job("running", progress=50), _job()]
        seen: list[float] = []

        async def on_progress(progress, total, message) -> None:
            seen.append(progress)

        async with Client(_server(gateway, audio.parent)) as client:
            result = await client.call_tool(
                "transcribe", {"source": str(audio)}, progress_callback=on_progress
            )
        assert "Sentence number 0." in _text(result)
        assert seen and seen[-1] == 50.0

    async def test_failed_job_is_a_tool_error(self, gateway, audio) -> None:
        gateway.submit = _job("failed", error="unsupported codec")
        async with Client(_server(gateway, audio.parent)) as client:
            result = await client.call_tool("transcribe", {"source": str(audio)})
        assert result.is_error and "unsupported codec" in _text(result)

    async def test_gateway_error_message_passes_through(self, gateway, audio) -> None:
        gateway.submit = {
            "status_code": 422,
            "error": "lite_model_not_available",
            "message": "Model 'x' is not in the model catalog. Did you mean: whisper-base?",
        }
        async with Client(_server(gateway, audio.parent)) as client:
            result = await client.call_tool(
                "transcribe", {"source": str(audio), "model": "x"}
            )
        text = _text(result)
        assert result.is_error
        assert "HTTP 422" in text and "Did you mean: whisper-base?" in text
        assert "{" not in text

    async def test_path_outside_allow_list_never_reaches_the_server(
        self, gateway, audio, tmp_path
    ) -> None:
        secret = tmp_path / "secret.txt"
        secret.write_text("x")
        async with Client(_server(gateway, audio.parent)) as client:
            result = await client.call_tool("transcribe", {"source": str(secret)})
        assert result.is_error
        assert "DALSTON_MCP_ALLOWED_DIRS" in _text(result)
        assert gateway.requests == []


class TestLongTranscripts:
    async def test_truncates_at_a_segment_boundary_and_pages(
        self, gateway, audio
    ) -> None:
        gateway.submit = _job(segments=400)
        async with Client(_server(gateway, audio.parent, max_chars=1500)) as client:
            first = _text(await client.call_tool("transcribe", {"source": str(audio)}))
            assert "[Truncated at a segment boundary" in first
            offset = int(first.rsplit("offset=", 1)[1].split(")")[0])
            shown = first.split("\n\n[Truncated")[0]
            assert shown.rstrip().endswith(f"Sentence number {offset - 1}.")

            # The fake server has forgotten the job (as the local server does
            # by default); the page comes from the MCP server's memory.
            page = _text(
                await client.call_tool(
                    "get_transcript", {"job_id": JOB_ID, "offset": offset}
                )
            )
        assert page.startswith(f"Segments {offset}-")
        assert f"Sentence number {offset}." in page
        assert "More: get_transcript(" in page

    async def test_time_range(self, gateway, audio) -> None:
        gateway.jobs = [_job(segments=50)]
        async with Client(_server(gateway, audio.parent)) as client:
            page = _text(
                await client.call_tool(
                    "get_transcript",
                    {"job_id": JOB_ID, "start_time": 100, "end_time": 111},
                )
            )
        assert page.startswith("Segments 20-22 of 50.")
        assert "More:" not in page

    async def test_unknown_job_is_an_error(self, gateway, tmp_path) -> None:
        async with Client(_server(gateway, tmp_path)) as client:
            result = await client.call_tool("get_job", {"job_id": JOB_ID})
        assert result.is_error and "Job not found" in _text(result)


class TestJobsAndModels:
    async def test_list_jobs(self, gateway, tmp_path) -> None:
        async with Client(_server(gateway, tmp_path)) as client:
            text = _text(await client.call_tool("list_jobs", {}))
        assert (
            f"{JOB_ID} | completed | 2026-01-01 10:00 | meeting.wav | 1:15 long" in text
        )
        assert 'list_jobs(cursor="next-page")' in text

    async def test_list_models_puts_downloaded_first(self, gateway, tmp_path) -> None:
        gateway.models = [
            {"id": "org/big", "aliases": ["whisper-big"], "stage": "transcribe",
             "status": "not_downloaded", "languages": None},
            {"id": "org/small", "aliases": ["whisper-small", "fast"],
             "stage": "transcribe", "status": "ready", "languages": ["en"],
             "size_bytes": 150_000_000},
            {"id": "org/diar", "aliases": ["diar"], "stage": "diarize",
             "status": "ready"},
        ]  # fmt: skip
        async with Client(_server(gateway, tmp_path)) as client:
            text = _text(await client.call_tool("list_models", {}))
        lines = text.splitlines()
        assert (
            lines[0] == "whisper-small, fast | en | 0.1 GB | downloaded | id: org/small"
        )
        assert lines[1].startswith("whisper-big | multilingual | not downloaded")
        assert len(lines) == 2

    async def test_pull_model_waits_until_ready(self, gateway, tmp_path) -> None:
        gateway.models = [{"id": "org/model", "status": "ready"}]
        async with Client(_server(gateway, tmp_path)) as client:
            result = await client.call_tool("pull_model", {"model": "whisper-turbo"})
        assert "org/model is downloaded and ready" in _text(result)

    async def test_pull_model_hands_back_on_budget(self, gateway, tmp_path) -> None:
        gateway.models = [{"id": "org/model", "status": "downloading"}]
        async with Client(_server(gateway, tmp_path)) as client:
            result = await client.call_tool(
                "pull_model", {"model": "whisper-turbo", "wait_seconds": 0}
            )
        assert not result.is_error and "still downloading" in _text(result)

    async def test_pull_model_stalled_status_does_not_outlast_the_wait(
        self, gateway, tmp_path
    ) -> None:
        gateway.models = [{"id": "org/model", "status": "downloading"}]

        async def stalled(request: httpx.Request) -> httpx.Response:
            if request.method == "GET" and request.url.path.startswith("/v1/models/"):
                await asyncio.sleep(30)
            return gateway.handler(request)

        async with Client(_server(gateway, tmp_path, handler=stalled)) as client:
            started = time.monotonic()
            result = await client.call_tool(
                "pull_model", {"model": "whisper-turbo", "wait_seconds": 1}
            )
        assert time.monotonic() - started < 6
        assert not result.is_error and "still downloading" in _text(result)

    async def test_pull_unknown_model_shows_suggestions(
        self, gateway, tmp_path
    ) -> None:
        async with Client(_server(gateway, tmp_path)) as client:
            result = await client.call_tool("pull_model", {"model": "nope"})
        assert result.is_error and "Did you mean: whisper-base?" in _text(result)

    async def test_server_status_survives_a_failing_engines_route(
        self, gateway, tmp_path
    ) -> None:
        gateway.models = [
            {"id": "org/small", "aliases": ["whisper-small"], "stage": "transcribe",
             "status": "ready"}
        ]  # fmt: skip
        async with Client(_server(gateway, tmp_path)) as client:
            text = _text(await client.call_tool("server_status", {}))
        assert "Health: healthy" in text
        assert "Downloaded transcription models: whisper-small" in text


class TestBootstrap:
    async def test_missing_local_extra_is_named(self, gateway, tmp_path) -> None:
        from dalston_cli.bootstrap import LocalServerError
        from dalston_mcp import bootstrap

        def not_installed(url: str):
            raise LocalServerError("Missing uvicorn", missing_local_extra=True)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(bootstrap, "ensure_local_server", not_installed)
            server = build_server(
                Config("http://127.0.0.1:9", None, (tmp_path,), 1),
            )
            async with Client(server) as client:
                result = await client.call_tool("list_jobs", {})
        assert result.is_error
        assert "dalston-mcp[local]" in _text(result)

    def test_remote_server_is_never_started_locally(self, monkeypatch) -> None:
        from dalston_cli.bootstrap import ensure_local_server

        started = []
        monkeypatch.setattr(
            "dalston_cli.bootstrap.ensure_local_server_ready",
            lambda **kw: started.append(kw),
        )
        result = ensure_local_server("https://dalston.example.com")
        assert result.skipped and started == []


class TestPaths:
    def test_file_inside_allowed_dir(self, audio) -> None:
        assert resolve_audio_path(str(audio), [audio.parent]) == audio.resolve()

    def test_relative_path_is_refused(self, audio) -> None:
        with pytest.raises(PathNotAllowedError, match="not an absolute path"):
            resolve_audio_path("meeting.wav", [audio.parent])

    def test_missing_file(self, audio) -> None:
        with pytest.raises(PathNotAllowedError, match="No such file"):
            resolve_audio_path(str(audio.parent / "nope.wav"), [audio.parent])

    def test_outside_is_refused(self, audio, tmp_path) -> None:
        other = tmp_path / "other.wav"
        other.write_bytes(b"x")
        with pytest.raises(PathNotAllowedError, match="outside the directories"):
            resolve_audio_path(str(other), [audio.parent])

    def test_dotdot_does_not_escape(self, audio, tmp_path) -> None:
        other = tmp_path / "other.wav"
        other.write_bytes(b"x")
        sneaky = f"{audio.parent}/../other.wav"
        with pytest.raises(PathNotAllowedError, match="outside the directories"):
            resolve_audio_path(sneaky, [audio.parent])

    def test_symlink_escape_is_refused(self, audio, tmp_path) -> None:
        target = tmp_path / "private.key"
        target.write_bytes(b"secret")
        link = audio.parent / "innocent.wav"
        os.symlink(target, link)
        with pytest.raises(PathNotAllowedError, match="outside the directories"):
            resolve_audio_path(str(link), [audio.parent])

    def test_symlink_inside_is_fine(self, audio) -> None:
        link = audio.parent / "alias.wav"
        os.symlink(audio, link)
        assert resolve_audio_path(str(link), [audio.parent]) == audio.resolve()

    def test_similar_prefix_is_not_inside(self, audio, tmp_path) -> None:
        sibling = tmp_path / "recordings-private"
        sibling.mkdir()
        (sibling / "a.wav").write_bytes(b"x")
        with pytest.raises(PathNotAllowedError):
            resolve_audio_path(str(sibling / "a.wav"), [audio.parent])

    def test_hidden_directory_needs_to_be_listed(self, tmp_path) -> None:
        hidden = tmp_path / ".ssh"
        hidden.mkdir()
        key = hidden / "id_rsa"
        key.write_bytes(b"x")
        with pytest.raises(PathNotAllowedError, match="hidden directory"):
            resolve_audio_path(str(key), [tmp_path])
        assert resolve_audio_path(str(key), [hidden]) == key.resolve()

    def test_listed_hidden_directory_works_in_any_order(self, tmp_path) -> None:
        hidden = tmp_path / ".recordings"
        hidden.mkdir()
        clip = hidden / "call.wav"
        clip.write_bytes(b"x")
        assert resolve_audio_path(str(clip), [tmp_path, hidden]) == clip.resolve()
        assert resolve_audio_path(str(clip), [hidden, tmp_path]) == clip.resolve()

    def test_listing_one_hidden_directory_does_not_open_another(self, tmp_path) -> None:
        (tmp_path / ".recordings").mkdir()
        nested = tmp_path / ".recordings" / ".cache"
        nested.mkdir()
        clip = nested / "call.wav"
        clip.write_bytes(b"x")
        with pytest.raises(PathNotAllowedError, match="hidden directory"):
            resolve_audio_path(str(clip), [tmp_path, tmp_path / ".recordings"])

    def test_directory_is_not_a_file(self, audio) -> None:
        with pytest.raises(PathNotAllowedError, match="not a file"):
            resolve_audio_path(str(audio.parent), [audio.parent.parent])


class TestFormatting:
    def _segments(self, count: int, speakers: bool = False) -> list[Segment]:
        return [
            Segment(
                id=i,
                text=f"Line {i}.",
                start=i * 2.0,
                end=i * 2.0 + 1.5,
                speaker_id=f"S{i // 3 % 2}" if speakers else None,
            )
            for i in range(count)
        ]

    def test_paragraph_per_speaker_turn(self) -> None:
        blocks = paragraph_blocks(self._segments(7, speakers=True))
        assert [b.text for b in blocks] == [
            "S0: Line 0. Line 1. Line 2.",
            "S1: Line 3. Line 4. Line 5.",
            "S0: Line 6.",
        ]
        assert [b.first_segment for b in blocks] == [0, 3, 6]

    def test_long_monologue_still_has_boundaries(self) -> None:
        blocks = paragraph_blocks(self._segments(500))
        assert len(blocks) > 3
        assert all(len(b.text) <= 800 for b in blocks)

    def test_hour_timestamps(self) -> None:
        segment = Segment(id=0, text="Late.", start=3725.0, end=3730.0)
        assert segment_blocks([segment])[0].text == "[1:02:05-1:02:10] Late."

    def test_fit_never_splits_a_block_and_always_progresses(self) -> None:
        blocks = segment_blocks(self._segments(10))
        text, used = fit(blocks, 45, "\n")
        assert used == 2 and text.count("\n") == 1
        text, used = fit(blocks, 1, "\n")
        assert used == 1

    def test_short_transcript_is_not_truncated(self) -> None:
        transcript = Transcript(text="x", segments=self._segments(3))
        out = render_transcript(transcript, job_id="j", output="text", max_chars=1000)
        assert out == "Line 0. Line 1. Line 2."

    def test_transcript_without_segments(self) -> None:
        transcript = Transcript(text="word " * 100)
        out = render_transcript(transcript, job_id="j", output="text", max_chars=50)
        assert out.startswith("word word") and "no segments to page" in out


class TestConfig:
    def test_defaults(self) -> None:
        config = load_config({})
        assert config.server_url == "http://127.0.0.1:8000"
        assert config.api_key is None
        assert config.allowed_dirs == (Path.home(),)
        assert config.wait_seconds == 120

    def test_from_environment(self, tmp_path) -> None:
        config = load_config(
            {
                "DALSTON_SERVER": "https://stt.example.com/",
                "DALSTON_API_KEY": "placeholder",
                "DALSTON_MCP_ALLOWED_DIRS": f"{tmp_path}{os.pathsep}/srv/audio",
                "DALSTON_MCP_WAIT_SECONDS": "99999",
            }
        )
        assert config.server_url == "https://stt.example.com"
        assert config.allowed_dirs == (tmp_path, Path("/srv/audio"))
        assert config.wait_seconds == MAX_WAIT_SECONDS

    def test_wait_is_clamped_per_call(self) -> None:
        config = load_config({})
        assert config.clamp_wait(None) == 120
        assert config.clamp_wait(-5) == 0
        assert config.clamp_wait(10**6) == MAX_WAIT_SECONDS

    def test_fake_gateway_is_valid_json(self) -> None:
        assert json.loads(json.dumps(_job()))["status"] == "completed"
