from __future__ import annotations

import argparse
import shutil
from concurrent.futures import ThreadPoolExecutor
import hmac
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore

from . import SCHEMA_VERSION
from .pipeline import Pipeline

LOG = logging.getLogger("analysis_worker")
MAX_BODY = 65536
MAX_BATCH = 8


def create_server(host: str, port: int, token: str, pipeline: Pipeline, parallelism: int):
    if not token or not 1 <= parallelism <= 16:
        raise ValueError("A bearer token and parallelism between 1 and 16 are required")
    available = BoundedSemaphore(parallelism)

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(30)
            super().setup()

        def json(self, status: HTTPStatus, value: dict):
            body = json.dumps(value, allow_nan=False, separators=(",", ":")).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def authorized(self) -> bool:
            supplied = self.headers.get("Authorization", "")
            allowed = hmac.compare_digest(supplied.encode(), f"Bearer {token}".encode())
            if not allowed:
                self.json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
            return allowed

        def do_GET(self):
            if not self.authorized():
                return
            if self.path not in ("/health", "/v1/models"):
                self.json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                return
            self.json(HTTPStatus.OK, {
                "schemaVersion": SCHEMA_VERSION, "pipeline": pipeline.fingerprint,
                "parallelism": parallelism,
                "models": {name: {"backend": feature.loader} for name, feature in pipeline.features.items()},
            })

        def do_POST(self):
            if not self.authorized():
                return
            if self.path == "/v1/analyze/upload" and pipeline.max_upload > 0:
                self.upload()
                return
            if self.path not in ("/v1/analyze", "/v1/analyze/batch"):
                self.json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= MAX_BODY:
                    raise ValueError("invalid content length")
                request = json.loads(self.rfile.read(size))
                items = request if self.path.endswith("/batch") else [request]
                if not isinstance(items, list) or not 0 < len(items) <= MAX_BATCH:
                    raise ValueError("invalid batch")
                if any(not isinstance(i, dict) or not isinstance(i.get("path"), str) for i in items):
                    raise ValueError("invalid item")
            except (ValueError, TypeError):
                self.json(HTTPStatus.BAD_REQUEST, {"error": "invalid_request"})
                return
            if not available.acquire(blocking=False):
                self.json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "busy"})
                return
            slots = 1
            try:
                if self.path.endswith("/batch"):
                    while slots < min(len(items), parallelism) and available.acquire(blocking=False):
                        slots += 1
                    if slots == 1:
                        results = [self.analyze(item)[1] for item in items]
                    else:
                        with ThreadPoolExecutor(max_workers=slots) as pool:
                            results = [result for _, result in pool.map(self.analyze, items)]
                    self.json(HTTPStatus.OK, {"items": results})
                else:
                    status, body = self.analyze(items[0])
                    self.json(status, body)
            finally:
                available.release(slots)

        def upload(self):
            try:
                remaining = int(self.headers.get("Content-Length", 0))
                extension = self.headers.get("X-Media-Extension", "").lower()
                revision = self.headers.get("X-Media-Revision", "")
                if not 0 < remaining <= pipeline.max_upload or len(revision) > 128:
                    raise ValueError("invalid uploaded length")
                if extension and (not extension.isascii() or not extension[1:].isalnum() or not extension.startswith(".") or len(extension) > 12):
                    raise ValueError("invalid extension")
            except ValueError:
                self.json(HTTPStatus.BAD_REQUEST, {"error": "invalid_upload"})
                return
            if not available.acquire(blocking=False):
                self.json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "busy"})
                return
            try:
                with TemporaryDirectory(prefix="music-analysis-") as folder:
                    path = Path(folder) / ("audio" + extension)
                    with path.open("xb") as stream:
                        while remaining > 0:
                            chunk = self.rfile.read(min(remaining, 1024 * 1024))
                            if not chunk:
                                raise ValueError("incomplete upload")
                            stream.write(chunk)
                            remaining -= len(chunk)
                    result = pipeline.analyze_file(path, revision)
                self.json(HTTPStatus.OK, result)
            except (OSError, subprocess.SubprocessError, ValueError) as error:
                LOG.warning("Upload analysis failed: %s", type(error).__name__)
                self.json(HTTPStatus.UNPROCESSABLE_ENTITY, {"error": "analysis_failed"})
            finally:
                available.release()

        @staticmethod
        def analyze(request):
            try:
                return HTTPStatus.OK, pipeline.analyze(request)
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                LOG.warning("Analysis rejected: %s", type(error).__name__)
                return HTTPStatus.UNPROCESSABLE_ENTITY, {"error": "analysis_failed", "revision": request.get("revision")}
            except Exception:
                LOG.exception("Analysis request failed")
                return HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "internal_error", "revision": request.get("revision")}

    return ThreadingHTTPServer((host, port), Handler)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Bell's Jellyfin music analysis worker")
    parser.add_argument("--config", type=Path)
    parser.add_argument("--media-root", action="append", type=Path)
    parser.add_argument("--token-file", type=Path)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=8731, type=int)
    parser.add_argument("--parallelism", default=1, type=int)
    parser.add_argument("--analyze", type=Path, nargs="+")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    config = {}
    if args.config:
        config = json.loads(args.config.read_text(encoding="utf-8-sig"))
        base = args.config.resolve().parent
        config["mediaRoots"] = [str(base / root) for root in config.get("mediaRoots", [])]
        for model in config.get("models", {}).values():
            for key in ("checkpoint", "processor", "gpuCompilerDirectory"):
                if model.get(key):
                    model[key] = str(base / model[key])
        executable = config.get("ffmpeg", "ffmpeg")
        if "/" in executable or "\\" in executable:
            config["ffmpeg"] = str(base / executable)
    if args.media_root:
        config["mediaRoots"] = [str(path.resolve()) for path in args.media_root]
    if not config.get("mediaRoots") and not config.get("maxUploadBytes"):
        parser.error("Specify --media-root or configure mediaRoots or maxUploadBytes")
    if not shutil.which(config.get("ffmpeg", "ffmpeg")):
        parser.error("FFmpeg not found. Set ffmpeg in the Worker configuration or add it to PATH.")
    for root in config.get("mediaRoots", []):
        if not Path(root).is_dir():
            parser.error(f"Media directory is unavailable: {root}")
    pipeline = Pipeline(config)
    if args.analyze:
        if not 1 <= args.parallelism <= 16:
            parser.error("parallelism must be between 1 and 16")
        with ThreadPoolExecutor(max_workers=args.parallelism) as pool:
            requests = ({"path": str(path.resolve())} for path in args.analyze)
            for result in pool.map(pipeline.analyze, requests):
                print(json.dumps(result, allow_nan=False))
        return
    token = (args.token_file.read_text(encoding="utf-8-sig") if args.token_file
             else os.environ.get("MUSIC_ANALYSIS_TOKEN", "")).strip()
    if not token:
        parser.error("Set MUSIC_ANALYSIS_TOKEN or pass --token-file")
    with create_server(args.host, args.port, token, pipeline, args.parallelism) as server:
        LOG.info("Worker listening on %s:%d", args.host, args.port)
        server.serve_forever()


if __name__ == "__main__":
    main()
