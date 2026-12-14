from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
import wave

import numpy as np

from .audio import Audio
from .mss_runtime import create_runner


class Mss:
    RATE = 48000
    FFT = 2048
    HOP = 512
    CHUNK = 8
    STEMS = ("vocals", "drums", "bass", "other")

    def __init__(self, config: dict):
        model = Path(config["checkpoint"]).resolve(strict=True)
        self.runner = create_runner(model, config)
        self.window = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(self.FFT) / self.FFT)).astype("f4")
        self.vocal_floor = float(config.get("vocalFloorDbfs", -55))

    def analyze(self, audio: Audio, stems_directory: Path | None = None) -> dict:
        if stems_directory is None:
            return self._analyze(audio, None)
        from soxr import ResampleStream

        stems_directory.mkdir()
        with ExitStack() as stack:
            outputs = [
                stack.enter_context(wave.open(str(stems_directory / f"{stem}.wav"), "wb"))
                for stem in self.STEMS
            ]
            for output in outputs:
                output.setparams((1, 2, 44100, 0, "NONE", "not compressed"))
            resampler = ResampleStream(self.RATE, 44100, len(outputs), dtype="float32", quality="HQ")

            def write(pcm, last):
                samples = resampler.resample_chunk(pcm, last=last)
                pcm16 = np.rint(samples * 32768).clip(-32768, 32767).astype("<i2")
                for i, output in enumerate(outputs):
                    output.writeframesraw(pcm16[:, i].tobytes())

            return self._analyze(audio, write)

    def _analyze(self, audio: Audio, write_stems) -> dict:
        if audio.rate != self.RATE:
            raise ValueError("MSS expects 48 kHz PCM")
        n = len(audio.stereo)
        span = self.CHUNK * self.HOP
        buckets = (n + 4799) // 4800
        energy = np.zeros((4, buckets))
        counts = np.zeros(buckets, dtype=int)
        self.runner.reset()
        accumulation = np.zeros((4, self.FFT, 2), dtype=np.float32)
        norm = np.zeros(self.FFT, dtype=np.float32)
        window_squared = self.window**2
        tail = np.zeros((span + self.FFT, 2), dtype=np.float32)
        mono = np.empty((span, len(self.STEMS)), dtype=np.float32) if write_stems else None
        specs = np.empty((1, self.CHUNK, 4, self.FFT // 2), dtype=np.float32)
        for base in range(0, n, span):
            windows_end = base + (self.CHUNK - 1) * self.HOP + self.FFT
            data = audio.stereo[base:windows_end]
            if windows_end > n:
                tail[:len(data)] = data
                tail[len(data):].fill(0)
                data = tail
            for row in range(self.CHUNK):
                at = row * self.HOP
                spectrum = np.fft.rfft(data[at : at + self.FFT] * self.window[:, None], axis=0)[:-1]
                specs[0, row, 0::2] = spectrum.real.T
                specs[0, row, 1::2] = spectrum.imag.T
            prediction = self.runner.invoke(specs)[0].reshape(self.CHUNK, 4, 4, -1)
            for row, stems in enumerate(prediction):
                at = base + row * self.HOP
                if at >= n:
                    break
                spectrum = stems[:, 0::2, :] + 1j * stems[:, 1::2, :]
                waveform = np.fft.irfft(spectrum, n=self.FFT, axis=-1).transpose(0, 2, 1)
                accumulation += waveform * self.window[None, :, None]
                norm += window_squared
                size = min(n - at, self.HOP)
                pcm = accumulation[:, :size] / np.maximum(norm[None, :size, None], 1e-8)
                if mono is not None:
                    start = row * self.HOP
                    mono[start:start + size] = pcm.mean(axis=2).T
                power = np.square(pcm).mean(axis=2)
                boundary = min(size, 4800 - at % 4800)
                energy[:, at // 4800] += power[:, :boundary].sum(axis=1)
                counts[at // 4800] += boundary
                if boundary < size:
                    energy[:, at // 4800 + 1] += power[:, boundary:].sum(axis=1)
                    counts[at // 4800 + 1] += size - boundary
                accumulation[:, :-self.HOP] = accumulation[:, self.HOP :]
                accumulation[:, -self.HOP :] = 0
                norm[:-self.HOP] = norm[self.HOP :]
                norm[-self.HOP :] = 0
            if mono is not None:
                remaining = n - base
                write_stems(mono[:min(remaining, span)], remaining <= span)
        mean_power = energy / np.maximum(counts, 1)
        db = 10 * np.log10(np.maximum(mean_power, 1e-12))
        dominant = mean_power[0] / np.maximum(mean_power.sum(axis=0), 1e-12)
        active = (db[0] >= self.vocal_floor) & (dominant >= 0.1)
        return {
            "inferenceDevice": self.runner.device,
            "step": 0.1, "energyDbfs": {stem: np.round(db[i], 3).tolist() for i, stem in enumerate(self.STEMS)},
            "vocalActivity": active.tolist(), "vocalEnergyRatio": np.round(dominant, 4).tolist(),
        }
