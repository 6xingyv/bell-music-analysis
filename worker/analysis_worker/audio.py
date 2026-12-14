from __future__ import annotations

from dataclasses import dataclass, field
from math import gcd
from pathlib import Path
import re
import subprocess

import numpy as np
from scipy.signal import resample_poly


@dataclass
class Audio:
    path: Path
    stereo: np.ndarray
    rate: int = 48000
    _mono: dict[int, np.ndarray] = field(default_factory=dict)

    @property
    def duration(self) -> float:
        return len(self.stereo) / self.rate

    def mono(self, rate: int) -> np.ndarray:
        if rate not in self._mono:
            signal = self.stereo.mean(axis=1)
            if rate != self.rate:
                div = gcd(rate, self.rate)
                signal = resample_poly(signal, rate // div, self.rate // div)
            self._mono[rate] = signal.astype(np.float32, copy=False)
        return self._mono[rate]


def ffmpeg_input(ffmpeg: str, path: Path) -> list[str]:
    return [ffmpeg, "-nostdin", "-hide_banner", "-protocol_whitelist", "file,pipe", "-i", str(path), "-map", "0:a:0"]


def decode(ffmpeg: str, path: Path, max_seconds: int) -> Audio:
    args = ffmpeg_input(ffmpeg, path)
    raw = subprocess.run(
        args + ["-v", "error", "-t", str(max_seconds + 1), "-ar", "48000", "-ac", "2", "-f", "f32le", "pipe:1"],
        capture_output=True, check=True, timeout=max(60, max_seconds // 2),
    ).stdout
    pcm = np.frombuffer(raw, dtype="<f4").reshape(-1, 2)
    if not len(pcm):
        raise ValueError("Audio contains no samples")
    if len(pcm) > max_seconds * 48000:
        raise ValueError("Audio exceeds the worker duration limit")
    if not np.isfinite(pcm).all():
        raise ValueError("Audio contains non-finite samples")
    return Audio(path, pcm)


def loudness(ffmpeg: str, audio: Audio) -> dict:
    stderr = subprocess.run(
        ffmpeg_input(ffmpeg, audio.path) + ["-v", "info", "-af", "ebur128=peak=true:framelog=verbose", "-f", "null", "-"],
        capture_output=True, text=True, errors="replace", check=True, timeout=max(60, int(audio.duration / 2)),
    ).stderr.rsplit("Summary:", 1)[-1]

    def read(label: str, unit: str):
        match = re.search(rf"^\s*{label}:\s*([-+\w.]+)\s*{unit}", stderr, re.MULTILINE)
        if not match:
            raise ValueError(f"FFmpeg omitted the EBU R128 field {label}")
        value = float(match[1])
        return round(value, 3) if np.isfinite(value) else None

    return {"integratedLufs": read("I", "LUFS"), "truePeakDbtp": read("Peak", "dBFS"), "loudnessRangeLu": read("LRA", "LU")}


def level_curves(audio: Audio, step: float = 0.1) -> dict:
    hop = round(step * audio.rate)
    count = (len(audio.stereo) + hop - 1) // hop
    nfft = 2048
    window = np.hanning(nfft)
    bins = np.fft.rfftfreq(nfft, 1 / audio.rate)
    edges = [0, 60, 250, 1000, 4000, 12000, audio.rate / 2 + 1]
    masks = [(bins >= lo) & (bins < hi) for lo, hi in zip(edges, edges[1:])]
    levels: list[float] = []
    spectrum: list[list[float]] = []
    for index in range(count):
        frame = audio.stereo[index * hop : (index + 1) * hop]
        level = 10 * np.log10(max(float(np.mean(np.square(frame))), 1e-12))
        levels.append(round(level, 3))
        # Cover the whole measurement interval, not one sample of it.
        offsets = range(0, len(frame), nfft // 2)
        frames = np.zeros((len(offsets), nfft, 2), dtype=np.float32)
        for j, offset in enumerate(offsets):
            chunk = frame[offset : offset + nfft]
            frames[j, : len(chunk)] = chunk
        power = np.mean(np.abs(np.fft.rfft(frames * window[None, :, None], axis=1)) ** 2, axis=(0, 2)) / np.sum(window**2)
        spectrum.append([round(10 * np.log10(max(float(power[mask].sum()), 1e-12)), 3) for mask in masks])
    silence: list[dict] = []
    start = None
    for i, value in enumerate(levels + [0]):
        if value < -55 and start is None:
            start = i
        elif value >= -55 and start is not None:
            if i - start >= 3:
                silence.append({"start": round(start * step, 4), "end": round(min(audio.duration, i * step), 4)})
            start = None
    audible = [value for value in levels if value > -55]
    dynamic = None
    if audible:
        quiet, loud = np.percentile(audible, [10, 95])
        dynamic = round(float(loud - quiet), 3)
    return {
        "rmsDbfs": {"step": step, "values": levels},
        "dynamicRangeDb": dynamic,
        "spectrumDb": {"step": step, "edgesHz": [0, 60, 250, 1000, 4000, 12000, 24000], "values": spectrum},
        "silence": silence,
    }
