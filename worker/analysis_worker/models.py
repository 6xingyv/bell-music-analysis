from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol

import numpy as np

from .audio import Audio


class Analyzer(Protocol):
    def analyze(self, audio: Audio) -> dict: ...


def seconds(values) -> list[float]:
    return [round(float(value), 4) for value in values]


class BeatThis:
    def __init__(self, config: dict):
        from beat_this.inference import Audio2Frames
        from beat_this.model.postprocessor import Postprocessor

        self.model = Audio2Frames(str(Path(config["checkpoint"]).resolve(strict=True)), device=config.get("device", "cpu"))
        self.decode = Postprocessor(type="minimal")

    def analyze(self, audio: Audio) -> dict:
        beat_logits, downbeat_logits = self.model(audio.mono(22050), 22050)
        beat_times, downbeats = self.decode(beat_logits, downbeat_logits)
        beat_times = np.asarray(beat_times, dtype=float)
        intervals = np.diff(beat_times)
        valid = intervals[(intervals > 0.15) & (intervals < 2)]
        median = np.median(valid) if len(valid) else None
        logits = beat_logits.detach().float().cpu().numpy().reshape(-1)
        indices = np.clip(np.rint(50 * beat_times).astype(int), 0, len(logits) - 1)
        confidence = float(np.mean(1 / (1 + np.exp(-np.clip(logits[indices], -30, 30))))) if len(indices) else None
        tempo = []
        for i in range(len(intervals)):
            window = intervals[max(0, i - 3) : i + 4]
            window = window[(window > 0.15) & (window < 2)]
            if len(window):
                tempo.append({"at": round(float(beat_times[i]), 4), "bpm": round(float(60 / np.median(window)), 3)})
        return {
            "bpm": round(float(60 / median), 3) if median else None, "beats": seconds(beat_times),
            "downbeats": seconds(downbeats), "localTempo": tempo,
            "confidence": round(confidence, 4) if confidence is not None else None,
        }


class SKey:
    def __init__(self, config: dict):
        checkpoint = Path(config["checkpoint"]).resolve(strict=True)
        if config.get("backend", "onnx" if checkpoint.suffix == ".onnx" else "pytorch") == "pytorch":
            import torch
            from skey.key_detection import load_checkpoint, load_model_components

            device = torch.device(config.get("device", "cpu"))
            weights = load_checkpoint(checkpoint)
            self.rate = int(weights["audio"]["sr"])
            transform, classifier, crop = load_model_components(weights, device)

            def predict(pcm):
                wave = torch.from_numpy(pcm).reshape(1, 1, -1).to(device)
                with torch.inference_mode():
                    logits = classifier(crop(transform(wave), torch.zeros(1, device=device)))
                return logits.mean(dim=0).cpu().numpy()

            self.predict = predict
        else:
            import onnxruntime as ort

            self.rate = 22050
            provider = config.get("provider", "CPUExecutionProvider")
            if provider not in ort.get_available_providers():
                raise RuntimeError(f"ONNX Runtime provider unavailable: {provider}")
            providers = [provider] if provider == "CPUExecutionProvider" else [provider, "CPUExecutionProvider"]
            session = ort.InferenceSession(str(checkpoint), providers=providers)
            input_name = config.get("input", "audio")
            output_name = config.get("output", "scores")
            self.predict = lambda pcm: session.run([output_name], {input_name: pcm[None, :]})[0]
        # S-Key/HyPlayer labels start at A major and B minor.
        chromatic = "C C# D D# E F F# G G# A A# B".split()
        self.labels = config.get("labels", [f"{chromatic[(i + 9) % 12]}:major" for i in range(12)]
                                 + [f"{chromatic[(i + 11) % 12]}:minor" for i in range(12)])
        if len(self.labels) != 24:
            raise ValueError("S-Key needs 24 output labels")
        self.window = max(3, int(config.get("windowSeconds", 24)))

    def key(self, pcm: np.ndarray) -> dict | None:
        if len(pcm) < 3 * self.rate:
            return None
        peak = float(np.max(np.abs(pcm)))
        if peak < 1e-6:
            return None
        score = self.predict(pcm / peak).reshape(-1)
        if len(score) != 24 or not np.all(np.isfinite(score)):
            raise ValueError("Invalid S-Key output")
        ranking = np.argsort(score)
        return {"key": self.labels[int(ranking[-1])], "confidence": round(float(score[ranking[-1]] - score[ranking[-2]]), 5)}

    def analyze(self, audio: Audio) -> dict:
        pcm = audio.mono(self.rate)
        cap = 240 * self.rate
        start = max(0, (len(pcm) - cap) // 2)
        step = self.rate * self.window
        local = []
        for offset in range(0, len(pcm), step):
            window = pcm[offset : offset + step]
            key = self.key(window)
            if key is not None:
                local.append({"start": offset / self.rate, "end": (offset + len(window)) / self.rate, **key})
        return {"global": self.key(pcm[start : start + cap]), "local": local}


class AllInOne:
    def __init__(self, config: dict):
        self.backend = config.get("backend", "official")
        self.model = config.get("model", "harmonix-all")
        self.device = config.get("device", "cpu")
        if self.backend == "portable":
            from allin1_infer import AllInOneSession

            self.session = AllInOneSession(model=self.model, device=self.device).load()
        elif self.backend == "official":
            from allin1 import analyze

            self.run = analyze
        else:
            raise ValueError(f"Unknown All-In-One backend: {self.backend}")

    def analyze(self, audio: Audio, stems_directory: Path | None = None) -> dict:
        with TemporaryDirectory(prefix="music-structure-") as directory:
            root = Path(directory)
            options = {"demix_dir": root / "stems", "spec_dir": root / "spectrograms"}
            if self.backend == "portable":
                if stems_directory is not None:
                    from allin1_infer import StemProvider

                    class SharedStems(StemProvider):
                        def get_stems(self, identifier, output_dir):
                            return stems_directory

                    options["stem_provider"] = SharedStems()
                    # The caller owns the stem files. Keep them until analysis returns.
                    options["keep_byproducts"] = True
                result = self.session.infer(str(audio.path), multiprocess=False, **options)
            else:
                result = self.run(str(audio.path), model=self.model, device=self.device, **options)
        return {
            "stemSource": "mss" if stems_directory is not None else "demucs",
            "segments": [{"start": round(float(s.start), 4), "end": round(float(s.end), 4), "type": s.label}
                         for s in result.segments],
        }


class CueDetr:
    def __init__(self, config: dict):
        from transformers import DetrForObjectDetection, DetrImageProcessor

        self.device = config.get("device", "cpu")
        processor = Path(config["processor"]).resolve(strict=True)
        model = Path(config["checkpoint"]).resolve(strict=True)
        self.processor = DetrImageProcessor.from_pretrained(str(processor), local_files_only=True)
        self.model = DetrForObjectDetection.from_pretrained(
            str(model), local_files_only=True, use_pretrained_backbone=False,
        ).eval().to(self.device)
        self.threshold = float(config.get("threshold", 0.9))
        self.minimum_gap = float(config.get("minimumGapSeconds", 2))

    def analyze(self, audio: Audio) -> dict:
        import librosa
        import torch
        from matplotlib import colormaps

        mels = librosa.feature.melspectrogram(y=audio.mono(22050), sr=22050, n_fft=2048, hop_length=512)
        db = librosa.power_to_db(mels, ref=np.max)[::-1]
        span = float(np.ptp(db))
        if span == 0:
            return {"points": []}
        rgb = colormaps["viridis"]((db - float(db.min())) / span, bytes=True)[:, :, :3]
        width = 355
        padded = np.pad(rgb, ((0, 0), (266, width), (0, 0)), mode="linear_ramp")
        starts = list(range(0, rgb.shape[1] + 266, 89))
        candidates = []
        for idx in range(0, len(starts), 8):
            offsets = starts[idx : idx + 8]
            images = [padded[:, pos : pos + width] for pos in offsets]
            inputs = self.processor(images, do_resize=False, return_tensors="pt").to(self.device)
            with torch.inference_mode():
                output = self.model(**inputs)
                targets = torch.tensor([[rgb.shape[0], width]] * len(images), device=self.device)
                detections = self.processor.post_process_object_detection(output, self.threshold, targets)
            for pos, detections_for_window in zip(offsets, detections):
                boxes = detections_for_window["boxes"].cpu().numpy()
                scores = detections_for_window["scores"].cpu().numpy()
                for box, score in zip(boxes, scores):
                    position = (float(box[0] + box[2]) / 2 + pos - 266) * 512 / 22050
                    if 0 <= position <= audio.duration:
                        candidates.append((position, float(score)))
        selected: list[tuple[float, float]] = []
        for position, score in sorted(candidates, key=lambda item: item[1], reverse=True):
            if all(abs(position - previous) >= self.minimum_gap for previous, _ in selected):
                selected.append((position, score))
        return {"points": [{"at": round(position, 4), "confidence": round(score, 4)} for position, score in sorted(selected)]}
