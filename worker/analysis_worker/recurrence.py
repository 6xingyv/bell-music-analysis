from __future__ import annotations

from math import gcd
from pathlib import Path
import wave

import numpy as np
from scipy import signal

from .audio import Audio


def unit(values: np.ndarray) -> np.ndarray:
    return values / np.maximum(np.linalg.norm(values, axis=-1, keepdims=True), 1e-12)


def loop_matches(audio: Audio, rhythm: dict) -> list[dict]:
    """Compare two- and four-bar phrases on the detected beat grid."""
    beats, bars = (np.unique(np.asarray(rhythm.get(key, []), dtype=float)) for key in ("beats", "downbeats"))
    if len(beats) < 32 or len(bars) < 10 or (rhythm.get("confidence") or 0) < 0.55:
        return []
    head = bars[(bars >= 2) & (bars <= min(30, audio.duration * 0.18))]
    tail = bars[(bars >= audio.duration - min(60, audio.duration * 0.25)) & (bars <= audio.duration - 6)]
    if not len(head) or not len(tail):
        return []

    rate, hop, window = 16000, 160, 4096
    head_end = min(audio.duration, float(head[-1]) + 22)
    tail_start = max(0, np.floor((tail[0] - 0.25) * 100) / 100)
    frequencies = np.fft.rfftfreq(window, 1 / rate)
    audible = (frequencies >= 42) & (frequencies < 5000)
    hz = frequencies[audible]

    def excerpt(start: float, end: float) -> np.ndarray:
        mono = audio.stereo[round(start * audio.rate):round(end * audio.rate)].mean(axis=1)
        div = gcd(rate, audio.rate)
        pcm = signal.resample_poly(mono, rate // div, audio.rate // div)
        _, _, fft = signal.stft(pcm, rate, nperseg=window, noverlap=window - hop)
        return np.abs(fft[audible].T) ** 2

    early_power = excerpt(0, head_end)
    power = np.concatenate((early_power, excerpt(tail_start, audio.duration)), axis=0)
    midi = 69 + 12 * np.log2(hz / 440)
    pitch_distance = np.abs((midi[:, None] - np.arange(12)[None, :] + 6) % 12 - 6)
    pitch_basis = np.exp(-0.5 * (pitch_distance / 0.4) ** 2).astype(np.float32)
    profiles = []
    for low, high, weight in ((42, 175, 0.43), (175, 2000, 0.36), (175, 3800, 0.18)):
        band = (hz >= low) & (hz < high)
        profiles.append(unit((power[:, band] @ pitch_basis[band]) ** 0.55) * weight)
    edges = (0, 75, 160, 320, 640, 1200, 2600, 5000)
    bands = np.stack([(power[:, (hz >= a) & (hz < b)].sum(axis=1)) ** 0.5 for a, b in zip(edges, edges[1:])], axis=-1)
    bands /= np.maximum(bands.mean(axis=0), 1e-8)
    attacks = np.maximum(0, np.diff(bands, axis=0, prepend=bands[:1]))
    features = np.concatenate((*profiles, unit(bands ** 0.6) * 0.28, unit(attacks ** 0.65) * 0.25), axis=-1)

    def phrase(at: float, shift: float = 0, late: bool = False) -> np.ndarray | None:
        first = int(np.argmin(abs(beats - at)))
        ticks = beats[first:first + 17]
        if len(ticks) != 17 or abs(ticks[0] - at) > 0.12 or np.any(np.diff(ticks) > 1.2):
            return None
        points = np.interp((np.arange(128) + shift) / 8, np.arange(17), ticks)
        offset, limit = (len(early_power), len(features)) if late else (0, len(early_power))
        bins = np.rint((points - (tail_start if late else 0)) * rate / hop).astype(int)[:, None] + np.arange(-2, 3)
        frames = features[np.clip(bins + offset, offset, limit - 1)].mean(axis=1)
        return frames

    def same(a: np.ndarray, b: np.ndarray) -> float:
        return float(unit(a.ravel()) @ unit(b.ravel()))

    intro = [(at, phrase(at)) for at in head]
    matches = []
    for out in tail:
        frames = phrase(out, late=True)
        shifted = phrase(out, shift=4, late=True)
        if frames is None or shifted is None:
            continue
        for entry, reference in intro:
            if reference is None:
                continue
            short = same(frames[:64], reference[:64])
            long = same(frames, reference)
            contrast = long - same(shifted, reference)
            if short >= 0.92 and long >= 0.92 and contrast >= 0.035:
                matches.append({"outgoing": round(float(out), 3), "incoming": round(float(entry), 3),
                                "score": round(min(short, long), 4)})
    return sorted(matches, key=lambda match: (-match["score"], match["incoming"], match["outgoing"]))[:160]


def short_hooks(duration: float, features: dict, bed_excerpt) -> list[dict]:
    """Find a melodic pickup near a coda when fewer than two bars remain."""
    rhythm = features.get("rhythm", {})
    if (rhythm.get("confidence") or 0) < 0.55:
        return []
    sections = features.get("structure", {}).get("segments", [])
    anchors = [s["start"] for s in sections if s["type"] in ("end", "outro") and
               duration - 7.0 <= s["start"] <= duration - 0.8]
    vocal = features.get("stems", {})
    curve = np.asarray(vocal.get("vocalEnergyRatio", []), dtype=float)
    step = vocal.get("step", 0)
    if not anchors or not len(curve) or step <= 0:
        return []

    def voice(start: float, end: float) -> float:
        values = curve[max(0, round(start / step)):round(end / step)]
        return float(values.mean()) if len(values) else 0

    entries = [beat for beat in rhythm.get("downbeats", []) if 3 <= beat <= min(27, duration * .18)
               and voice(beat - .65, beat - .12) >= .24 and voice(beat + .1, beat + .7) < .09]
    if not entries:
        return []

    rate, hop = 16000, 80

    def chroma(start: float, end: float) -> np.ndarray:
        pcm, source_rate = bed_excerpt(start, end)
        div = gcd(rate, source_rate)
        pcm = signal.resample_poly(pcm, rate // div, source_rate // div)
        hz, _, spec = signal.stft(pcm, rate, nperseg=2048, noverlap=2048 - hop)
        band = (hz >= 110) & (hz <= 4000)
        midi = 69 + 12 * np.log2(hz[band] / 440)
        distance = np.abs((midi[:, None] - np.arange(12)[None, :] + 6) % 12 - 6)
        basis = np.exp(-0.5 * (distance / .40) ** 2).astype(np.float32)
        power = np.abs(spec[band].T) ** 2
        notes = (power @ basis) ** .65
        # Flat or nearly inaudible intervals do not provide a melodic anchor.
        notes[power.sum(axis=1) < 1e-9] = 0
        return unit(notes)

    matches = []
    for anchor in anchors:
        start = anchor - .32
        tail = chroma(start, min(duration, anchor + 1.25))
        for entry in entries:
            head = chroma(entry - .15, entry + .77)
            reference = unit(head[30:150].ravel())
            if np.count_nonzero(reference) < 600:
                continue
            rows = np.arange(30, 85)
            if rows[-1] + 120 > len(tail):
                continue
            scores = unit(tail[rows[:, None] + np.arange(120)].reshape(len(rows), -1)) @ reference
            k = int(np.argmax(scores))
            score = float(scores[k])
            # Reject a stationary chord that scores equally well at every offset.
            if score < .872 or score - float(np.median(scores)) < .010:
                continue
            outgoing = start + rows[k] * hop / rate
            matches.append({"outgoing": round(float(outgoing), 3), "incoming": round(entry, 3),
                            "score": round(score, 4)})
    return sorted(matches, key=lambda match: -match["score"])[:8]


def separated_bed_excerpt(directory: Path, start: float, end: float) -> tuple[np.ndarray, int]:
    tracks = []
    for name in ("bass", "other"):
        with wave.open(str(directory / f"{name}.wav"), "rb") as audio:
            rate = audio.getframerate()
            first = round(start * rate)
            audio.setpos(first)
            tracks.append(np.frombuffer(audio.readframes(round(end * rate) - first), dtype="<i2").astype(np.float32))
    return (tracks[0] + tracks[1]) / 32768, rate
