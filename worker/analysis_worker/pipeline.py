from __future__ import annotations

from contextlib import nullcontext
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from queue import LifoQueue
from tempfile import TemporaryDirectory
from time import perf_counter
import json
import logging

from . import SCHEMA_VERSION
from .audio import decode, level_curves, loudness
from .recurrence import loop_matches, separated_bed_excerpt, short_hooks

LOG = logging.getLogger(__name__)

DEFAULTS = {
    "rhythm": "analysis_worker.models:BeatThis",
    "key": "analysis_worker.models:SKey",
    "structure": "analysis_worker.models:AllInOne",
    "stems": "analysis_worker.mss:Mss",
    "cues": "analysis_worker.models:CueDetr",
}


class Feature:
    def __init__(self, name: str, config: dict):
        self.config = config
        self.loader = config.get("loader", DEFAULTS[name])
        instances = int(config.get("instances", 1))
        if not 1 <= instances <= 4 or (instances != 1 and self.loader != DEFAULTS["stems"]):
            raise ValueError("Only built-in MSS supports more than one model instance (up to four)")
        self.instances = LifoQueue(instances)
        for _ in range(instances):
            self.instances.put(None)
        runtime_settings = {"instances"}
        if self.loader == DEFAULTS["stems"]:
            # FP32 backends use the same model. Switching devices does not invalidate existing tracks.
            runtime_settings.update(("device", "gpuCompilerDirectory"))
        self.fingerprint = {
            "loader": self.loader, "config": {key: value for key, value in config.items() if key not in runtime_settings},
            "assets": [self.asset_identity(config[key]) for key in ("checkpoint", "processor") if key in config],
        }

    @staticmethod
    def asset_identity(path: str) -> list:
        root = Path(path)
        if not root.exists():
            return ["missing"]
        files = (root,) if root.is_file() else sorted(p for p in root.rglob("*") if p.is_file())
        return [(str(p.relative_to(root.parent)), p.stat().st_size, p.stat().st_mtime_ns) for p in files]

    def analyze(self, audio, **options):
        instance = self.instances.get()
        try:
            if instance is None:
                module, function = self.loader.split(":", 1)
                instance = getattr(import_module(module), function)(self.config)
            return instance.analyze(audio, **options)
        finally:
            self.instances.put(instance)


class Pipeline:
    def __init__(self, config: dict):
        self.ffmpeg = config.get("ffmpeg", "ffmpeg")
        self.limit = int(config.get("maxSeconds", 1200))
        self.roots = tuple(Path(root).resolve(strict=True) for root in config.get("mediaRoots", []))
        self.max_upload = int(config.get("maxUploadBytes", 0))
        if (not self.roots and self.max_upload <= 0) or self.limit <= 0:
            raise ValueError("A media root or upload allowance and a positive duration limit are required")
        self.features = {name: Feature(name, value) for name, value in config.get("models", {}).items()}
        structure = self.features.get("structure")
        self.reuse_stems = bool(structure and structure.config.get("reuseMss"))
        if self.reuse_stems and (
            structure.loader != DEFAULTS["structure"]
            or structure.config.get("backend") != "portable"
            or "stems" not in self.features
            or self.features["stems"].loader != DEFAULTS["stems"]
        ):
            raise ValueError("reuseMss requires the portable All-In-One backend and built-in MSS")
        versions = {name: feature.fingerprint for name, feature in self.features.items()}
        self.fingerprint = sha256(json.dumps({"schema": SCHEMA_VERSION, "models": versions}, sort_keys=True).encode()).hexdigest()

    def analyze(self, request: dict) -> dict:
        path = Path(request["path"])
        if not path.is_absolute():
            raise ValueError("Media path must be absolute")
        path = path.resolve(strict=True)
        if not path.is_file() or not any(path.is_relative_to(root) for root in self.roots):
            raise ValueError("Media file is outside the configured roots")
        return self.analyze_file(path, request.get("revision"))

    def analyze_file(self, path: Path, revision: str | None) -> dict:
        before = path.stat()
        audio = decode(self.ffmpeg, path, self.limit)
        features = {"dsp": {**level_curves(audio), **loudness(self.ffmpeg, audio)}}
        model_status = {}
        timings = {}
        order = ("rhythm", "key", "stems", "structure", "cues") if self.reuse_stems else DEFAULTS
        temporary = TemporaryDirectory(prefix="music-analysis-stems-") if self.reuse_stems else nullcontext()
        with temporary as workspace:
            for name in order:
                feature = self.features.get(name)
                if feature is None:
                    model_status[name] = {"status": "disabled"}
                    continue
                options = {}
                if workspace and (
                    name == "stems" or (name == "structure" and "stems" in features)
                ):
                    options["stems_directory"] = Path(workspace) / "stems"
                start = perf_counter()
                try:
                    # Validate the result before it reaches the HTTP serializer.
                    value = feature.analyze(audio, **options)
                    json.dumps(value, allow_nan=False)
                    features[name] = value
                    model_status[name] = {"status": "complete", "backend": feature.loader}
                except Exception as error:
                    LOG.exception("Model %s failed", name)
                    model_status[name] = {"status": "failed", "error": type(error).__name__, "backend": feature.loader}
                finally:
                    timings[name] = round(perf_counter() - start, 2)
            if workspace and "stems" in features:
                start = perf_counter()
                try:
                    directory = Path(workspace) / "stems"
                    features["shortHooks"] = short_hooks(
                        audio.duration, features, lambda start, end: separated_bed_excerpt(directory, start, end)
                    )
                except Exception:
                    LOG.exception("Short hook matching failed")
                timings["shortHooks"] = round(perf_counter() - start, 2)
        if "rhythm" in features:
            start = perf_counter()
            try:
                features["loopMatches"] = loop_matches(audio, features["rhythm"])
            except Exception:
                LOG.exception("Loop matching failed")
            timings["loopMatches"] = round(perf_counter() - start, 2)
        LOG.info("Analysis model times (seconds) for %.1fs of audio: %s", audio.duration, timings)
        after = path.stat()
        if (after.st_mtime_ns, after.st_size) != (before.st_mtime_ns, before.st_size):
            raise ValueError("Media changed during analysis")
        return {
            "schemaVersion": SCHEMA_VERSION, "pipeline": self.fingerprint, "revision": revision,
            "duration": round(audio.duration, 4), "timeUnit": "seconds", "sampleRate": audio.rate,
            "status": "partial" if any(m["status"] == "failed" for m in model_status.values()) else "complete",
            "features": features, "models": model_status,
        }
