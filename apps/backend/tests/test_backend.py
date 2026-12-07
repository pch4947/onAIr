"""Real HTTP regression checks without extra test dependencies."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import unittest
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, ProxyHandler

from app.scheduler import decide_next_segment


class BackendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        cls.base = f"http://127.0.0.1:{port}"
        cls.client = build_opener(ProxyHandler({}))
        cls.server = subprocess.Popen(
            [sys.executable, "-m", "app"], cwd=Path(__file__).resolve().parents[1],
            env=dict(os.environ, HOST="127.0.0.1", PORT=str(port),
                     ONAIR_STATION_ID="st_api_test", ONAIR_HLS_ENABLED="0",
                     ONAIR_REDIS_URL="redis://127.0.0.1:1/0",
                     STREAM_BUFFER_TARGET_SECONDS="45", REQUEST_RESPONSE_WINDOW_SECONDS="90"),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.addClassCleanup(cls.stop_server)
        for _ in range(100):
            if cls.server.poll() is not None:
                raise RuntimeError("Server exited")
            try:
                cls.client.open(cls.base + "/health", timeout=1).close()
                return
            except URLError:
                time.sleep(0.1)
        raise RuntimeError("Server startup timeout")

    @classmethod
    def stop_server(cls):
        cls.server.terminate()
        cls.server.wait(timeout=10)

    def call(self, path, data=None):
        req = Request(self.base + path, data=None if data is None else json.dumps(data).encode(),
                      headers={"Content-Type": "application/json"})
        try:
            response = self.client.open(req, timeout=3)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response)

    def test_request_and_policy_flow(self):
        self.assertEqual(self.call("/health"), (200, {"ok": True, "service": "onAIr backend"}))
        self.assertEqual(self.call("/api/requests")[0], 404)  # 방송 ID 없는 옛 경로는 지웠다 (다중 방송 7단계)
        self.assertEqual(self.call("/api/stations/st_api_test/requests")[0], 401)
        self.assertEqual(self.call("/api/stations/st_api_test/stream/state")[1]["stream"]["status"], "bootstrapping")
        result = self.call("/api/stations/st_api_test/stream/state")[1]
        self.assertEqual(result["stationStatus"], "unknown")
        self.assertIsNone(result["stationFormat"])
        self.assertIsNone(result["pendingRequestCount"])
        self.assertFalse(result["requestStatsAvailable"])
        self.assertEqual(self.call("/api/scheduler/tick", {})[0], 503)
        self.assertEqual(self.call("/api/stations/st_api_test/requests", {"prompt": "노래 부탁해요"})[0], 401)

    def test_invalid_inputs_and_absent_ingestion(self):
        for body in [{"bufferSeconds": -1}, {"bufferSeconds": "NaN"}, {"bufferTargetSeconds": 0}]:
            self.assertEqual(self.call("/api/scheduler/tick", body)[0], 422)
        self.assertEqual(self.call("/api/segments", {})[0], 404)

    def test_playback_fragment_validation(self):
        fragment = "a" * 32 + "_" + "b" * 32 + "_0.ts"
        status, result = self.call("/api/stations/st_api_test/stream/state?fragment=" + fragment)
        self.assertEqual(status, 200)
        self.assertEqual(result["stream"]["playback"], {
            "fragment": fragment, "status": "unavailable", "segment": None})
        self.assertIsNone(result["stream"]["currentSegment"])
        self.assertNotIn("playback", self.call("/api/stations/st_api_test/stream/state")[1]["stream"])
        for invalid in ["../secret", "", "a" * 129]:
            self.assertEqual(self.call("/api/stations/st_api_test/stream/state?fragment=" + invalid)[0], 422)
        with self.client.open(self.base + "/api/stations/st_api_test/stream/state?fragment=" + fragment) as response:
            self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_cors_and_openapi(self):
        request = Request(self.base + "/api/stations/st_api_test/requests", method="OPTIONS", headers={
            "Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type"})
        with self.client.open(request) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers["Access-Control-Allow-Origin"], "*")
        self.assertEqual(set(self.call("/openapi.json")[1]["paths"]),
                         {"/health", "/health/redis", "/api/scheduler/tick", "/hls/{station_id}/{filename}",
                          "/api/auth/signup", "/api/auth/login", "/api/auth/me",
                          "/api/auth/guest", "/api/auth/admin", "/api/auth/logout",
                          "/api/account", "/api/account/name", "/api/account/password",
                          "/api/account/preferences",
                          "/api/stations/{station_id}/corner-skip", "/api/stations/{station_id}/persona",
                          "/api/stations/{station_id}/format",
                          "/api/stations/{station_id}/decisions", "/api/stations/{station_id}/events",
                          "/api/stations", "/api/stations/mine", "/api/stations/{station_id}", "/api/voices",
                          "/api/stations/{station_id}/stop", "/api/stations/{station_id}/tracks/access",
                          "/api/stations/{station_id}/tracks/queue",
                          "/api/personas/drafts", "/api/personas/check", "/api/board/posts",
                          "/api/board/posts/{post_id}", "/api/board/posts/{post_id}/comments",
                          "/api/board/posts/{post_id}/comments/{comment_id}",
                          "/api/board/posts/{post_id}/like",
                          "/api/board/comments/{comment_id}/like", "/api/board/posts/mine",
                          "/api/board/posts/liked", "/api/board/tracks/search", "/api/stations/{station_id}/replays",
                          "/api/stations/{station_id}/replays/mine", "/api/replays/mine", "/api/replays/bookmarked",
                          "/api/replays/{session_id}/bookmark", "/hls/{station_id}/vod/{session_id}/{filename}",
                          "/api/replays/{session_id}", "/api/stations/{station_id}/presence",
                          "/api/stations/{station_id}/tracks", "/api/stations/{station_id}/tracks/search",
                          "/api/tracks/search",
                          "/api/notifications", "/api/notifications/{notification_id}/read",
                          "/api/notifications/read-all", "/api/notifications/{notification_id}",
                          "/api/stations/{station_id}/stream/state", "/api/stations/{station_id}/dj",
                          "/api/stations/{station_id}/requests",
                          "/api/stations/{station_id}/requests/{request_id}/state",
                          "/api/stations/{station_id}/requests/{request_id}/history",
                          "/api/stations/{station_id}/broadcast/queue",
                          "/api/stations/{station_id}/broadcast/segments/{segment_id}/state",
                          "/api/stations/{station_id}/votes/current", "/api/stations/{station_id}/votes/{vote_id}",
                          "/api/stations/{station_id}/skip", "/api/stations/{station_id}/captions",
                          "/api/me/personas", "/api/me/personas/{preset_id}"})

    def test_urgent_request_and_unsafe_buffer(self):
        args = dict(buffer_seconds=40, estimated_generation_seconds=30,
                    oldest_request_age_seconds=80, pending_request_count=1,
                    buffer_target_seconds=45, response_window_seconds=90)
        decision = decide_next_segment(**args)
        self.assertEqual(decision["action"], "serve_request")
        self.assertEqual(decision["metrics"], {"priority": 1, "underrunRisk": 0.75,
                                             "bufferDeficit": 0.11, "requestPressure": 0.89})
        self.assertEqual(decide_next_segment(**{**args, "buffer_seconds": 5})["action"], "build_buffer")
        self.assertEqual(decide_next_segment(**{**args, "buffer_seconds": 0.5,
            "estimated_generation_seconds": 0, "buffer_target_seconds": 1})["action"], "build_buffer")
