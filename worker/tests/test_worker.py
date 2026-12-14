from __future__ import annotations

from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import json
import shutil
import unittest
import wave

import numpy as np

from analysis_worker.__main__ import create_server
from analysis_worker.pipeline import Pipeline
from analysis_worker.recurrence import short_hooks


class ShortHookTest(unittest.TestCase):
    def test_matches_a_pickup_without_requiring_following_bars(self):
        rate = 16000
        duration = 160.184
        pcm = np.zeros(round(duration * rate), dtype=np.float32)
        for start in (13.06, 154.72):
            for offset, hz in ((0.0, 294), (0.14, 440), (0.28, 349), (0.42, 523)):
                t = np.arange(round(.145 * rate)) / rate
                note = .25 * np.sin(2 * np.pi * hz * t) * np.hanning(len(t))
                first = round((start + offset) * rate)
                pcm[first:first + len(note)] += note
        voice = np.zeros(round(duration * 10))
        voice[124:129] = .85
        features = {
            "rhythm": {"confidence": .99, "downbeats": [13.06, 151.1, 153.22, 154.82]},
            "structure": {"segments": [{"start": 154.8, "type": "end"}]},
            "stems": {"step": .1, "vocalEnergyRatio": voice.tolist()},
        }
        matches = short_hooks(duration, features, lambda a, b: (pcm[round(a * rate):round(b * rate)], rate))
        self.assertEqual(1, len(matches))
        self.assertEqual(13.06, matches[0]["incoming"])
        self.assertAlmostEqual(154.72, matches[0]["outgoing"], places=2)


def write_tone(path: Path) -> None:
    t = np.arange(48000) / 48000
    pcm = np.repeat((8000 * np.sin(2 * np.pi * 440 * t))[:, None], 2, axis=1)
    with wave.open(str(path), "wb") as audio:
        audio.setparams((2, 2, 48000, 48000, "NONE", ""))
        audio.writeframes(pcm.astype("<i2").tobytes())


@unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg is required")
class WorkerTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "library"
        self.root.mkdir()
        self.tone = self.root / "tone.wav"
        write_tone(self.tone)
        self.pipeline = Pipeline({"mediaRoots": [str(self.root)]})

    def test_dsp_and_pipeline_fingerprint(self):
        result = self.pipeline.analyze({"path": str(self.tone), "revision": "abc"})
        self.assertEqual("complete", result["status"])
        self.assertEqual("abc", result["revision"])
        self.assertEqual("seconds", result["timeUnit"])
        self.assertEqual(self.pipeline.fingerprint, result["pipeline"])
        dsp = result["features"]["dsp"]
        self.assertEqual(10, len(dsp["rmsDbfs"]["values"]))
        self.assertTrue(-14 < dsp["truePeakDbtp"] < -10)
        self.assertEqual([], dsp["silence"])
        self.assertEqual("disabled", result["models"]["rhythm"]["status"])

    def test_outside_library_is_rejected(self):
        other = self.root.parent / "elsewhere.wav"
        write_tone(other)
        with self.assertRaisesRegex(ValueError, "outside"):
            self.pipeline.analyze({"path": str(other)})

    def test_http_auth_and_partial_batch_response(self):
        with create_server("127.0.0.1", 0, "test-token", self.pipeline, 1) as server:
            runner = Thread(target=server.serve_forever, daemon=True)
            runner.start()
            try:
                connection = HTTPConnection("127.0.0.1", server.server_port, timeout=15)
                connection.request("GET", "/v1/models")
                response = connection.getresponse()
                self.assertEqual(401, response.status)
                response.read()
                connection.request(
                    "POST", "/v1/analyze/batch",
                    json.dumps([{"path": str(self.tone)}, {"path": str(self.root / "missing.wav")}]),
                    {"Authorization": "Bearer test-token", "Content-Type": "application/json"},
                )
                response = connection.getresponse()
                self.assertEqual(200, response.status)
                items = json.loads(response.read())["items"]
                self.assertEqual("complete", items[0]["status"])
                self.assertEqual("analysis_failed", items[1]["error"])
                connection.close()
            finally:
                server.shutdown()
                runner.join()

    def test_http_upload_without_shared_paths(self):
        pipeline = Pipeline({"maxUploadBytes": 1024 * 1024})
        with create_server("127.0.0.1", 0, "test-token", pipeline, 1) as server:
            runner = Thread(target=server.serve_forever, daemon=True)
            runner.start()
            try:
                connection = HTTPConnection("127.0.0.1", server.server_port, timeout=15)
                connection.request(
                    "POST", "/v1/analyze/upload", self.tone.read_bytes(),
                    {"Authorization": "Bearer test-token", "X-Media-Extension": ".wav", "X-Media-Revision": "uploaded"},
                )
                response = connection.getresponse()
                self.assertEqual(200, response.status)
                result = json.loads(response.read())
                self.assertEqual("uploaded", result["revision"])
                self.assertEqual(1.0, result["duration"])
                connection.close()
            finally:
                server.shutdown()
                runner.join()
