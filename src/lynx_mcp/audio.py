"""Audio measurement: ITU-R BS.1770-4 loudness, EBU R 128 range, true peak, spectrum, stereo and silence."""
from __future__ import annotations

import math
import struct
from pathlib import Path

import numpy as np

FLOOR = -120.0
BANDS = (("sub", 20, 60), ("bass", 60, 120), ("low_mids", 120, 350), ("mids", 350, 2000),
         ("high_mids", 2000, 5000), ("presence", 5000, 10000), ("air", 10000, 20000))
# Integrated loudness and true-peak ceiling each destination publishes or normalises to.
TARGETS = {"spotify": (-14.0, -1.0), "youtube": (-14.0, -1.0), "tidal": (-14.0, -1.0), "amazon": (-14.0, -2.0),
           "apple_music": (-16.0, -1.0), "broadcast_ebu": (-23.0, -1.0), "podcast": (-16.0, -1.0)}


def db(value: float) -> float:
    return round(20 * math.log10(value), 2) if value > 1e-6 else FLOOR


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    """(frames x channels as float64, sample rate) of a PCM or float WAV."""
    data = Path(path).read_bytes()
    if data[:4] not in (b"RIFF", b"RF64") or data[8:12] != b"WAVE":
        raise ValueError(f"{path} is not a WAV file")
    position, fmt, body = 12, None, None
    while position + 8 <= len(data):
        name, size = data[position:position + 4], struct.unpack_from("<I", data, position + 4)[0]
        start = position + 8
        if name == b"fmt ":
            fmt = struct.unpack_from("<HHIIHH", data, start)
            if fmt[0] == 0xFFFE:  # extensible: the real format is in the sub-format GUID
                fmt = (struct.unpack_from("<H", data, start + 24)[0],) + fmt[1:]
        elif name == b"data":
            body = memoryview(data)[start:min(start + size, len(data))]
            break
        position = start + size + (size & 1)
    if fmt is None or body is None:
        raise ValueError(f"{path} has no audio")
    kind, channels, rate, _, _, bits = fmt
    usable = len(body) - len(body) % (channels * bits // 8)
    body = body[:usable]
    if kind == 3 and bits in (32, 64):
        samples = np.frombuffer(body, f"<f{bits // 8}").astype(np.float64)
    elif kind == 1 and bits == 16:
        samples = np.frombuffer(body, "<i2") / 32768.0
    elif kind == 1 and bits == 24:
        raw = np.frombuffer(body, np.uint8).reshape(-1, 3)
        wide = np.zeros((len(raw), 4), np.uint8)
        wide[:, 1:] = raw
        samples = wide.view("<i4").ravel() / 2147483648.0
    elif kind == 1 and bits == 32:
        samples = np.frombuffer(body, "<i4") / 2147483648.0
    else:
        raise ValueError(f"{path}: unsupported WAV format ({bits}-bit, type {kind})")
    return samples.reshape(-1, channels), rate


def _k_weight(audio: np.ndarray, rate: int) -> np.ndarray:
    """BS.1770's two filters, applied as their exact frequency response (zero-padded, so nothing wraps around)."""
    size = 1
    while size < len(audio) + rate:
        size *= 2
    z = np.exp(-2j * np.pi * np.fft.rfftfreq(size))

    def response(b, a):
        return (b[0] + b[1] * z + b[2] * z * z) / (a[0] + a[1] * z + a[2] * z * z)

    # shelf: +4 dB above about 1.7 kHz
    k = math.tan(math.pi * 1681.974450955533 / rate)
    vh, q = 10 ** (3.999843853973347 / 20), 0.7071752369554196
    vb = vh ** 0.4996667741545416
    a0 = 1 + k / q + k * k
    shelf = response([(vh + vb * k / q + k * k) / a0, 2 * (k * k - vh) / a0, (vh - vb * k / q + k * k) / a0],
                     [1, 2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0])
    # high-pass: about 38 Hz
    k, q = math.tan(math.pi * 38.13547087602444 / rate), 0.5003270373238773
    a0 = 1 + k / q + k * k
    highpass = response([1, -2, 1], [1, 2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0])
    spectrum = np.fft.rfft(audio, size, axis=0) * (shelf * highpass)[:, None]
    return np.fft.irfft(spectrum, size, axis=0)[:len(audio)]


def write_wav(path, audio: np.ndarray, rate: int) -> None:
    """A 16-bit file with dither, which every player opens."""
    import wave
    noise = np.random.default_rng(0)
    shaped = audio * 32766 + noise.random(audio.shape) - noise.random(audio.shape)
    with wave.open(str(path), "wb") as file:
        file.setnchannels(audio.shape[1])
        file.setsampwidth(2)
        file.setframerate(rate)
        file.writeframes(np.clip(np.round(shaped), -32768, 32767).astype("<i2").tobytes())


def _blocks(power: np.ndarray, rate: int, seconds: float, hop: float) -> np.ndarray:
    """Mean K-weighted power of overlapping windows (channels already summed)."""
    size, step = round(seconds * rate), round(hop * rate)
    if len(power) < size:
        return np.array([])
    total = np.concatenate(([0.0], np.cumsum(power)))
    starts = np.arange(0, len(power) - size + 1, step)
    return (total[starts + size] - total[starts]) / size


def _lufs(power) -> np.ndarray:
    return -0.691 + 10 * np.log10(np.maximum(power, 1e-15))


def true_peak(audio: np.ndarray, size: int = 65536, margin: int = 1024) -> float:
    """The highest level between the samples, by 4x band-limited oversampling."""
    best = 0.0
    padded = np.pad(audio, ((margin, margin), (0, 0)))
    for start in range(0, len(audio), size):
        part = padded[start:start + size + 2 * margin]
        if np.max(np.abs(part), initial=0.0) * 2 < best:  # inter-sample peaks beyond +6 dB do not occur in practice
            continue
        n = len(part)
        up = np.fft.irfft(np.fft.rfft(part, axis=0), 4 * n, axis=0) * 4
        best = max(best, float(np.max(np.abs(up[4 * margin:4 * (n - margin)]), initial=0.0)))
    return max(best, float(np.max(np.abs(audio), initial=0.0)))


def loudness(audio: np.ndarray, rate: int) -> dict:
    power = np.sum(_k_weight(audio[:, :2], rate) ** 2, axis=1)
    momentary, short = _blocks(power, rate, 0.4, 0.1), _blocks(power, rate, 3.0, 0.1)
    result: dict = {"integrated_lufs": None, "momentary_max_lufs": None, "short_term_max_lufs": None, "loudness_range_lu": None}
    heard = momentary[_lufs(momentary) > -70] if len(momentary) else momentary
    if len(heard):
        gate = _lufs(np.mean(heard)) - 10
        result["integrated_lufs"] = round(float(_lufs(np.mean(heard[_lufs(heard) > gate]))), 2)
        result["momentary_max_lufs"] = round(float(_lufs(momentary.max())), 2)
    heard = short[_lufs(short) > -70] if len(short) else short
    if len(heard):
        result["short_term_max_lufs"] = round(float(_lufs(short.max())), 2)
        levels = _lufs(heard[_lufs(heard) > _lufs(np.mean(heard)) - 20])
        result["loudness_range_lu"] = round(float(np.percentile(levels, 95) - np.percentile(levels, 10)), 2)
    return result


def measure(audio: np.ndarray, rate: int) -> dict:
    """Loudness, peaks, dynamics and stereo image of one piece of audio."""
    if not len(audio):
        raise ValueError("There is no audio to measure")
    peak = float(np.max(np.abs(audio)))
    rms = float(np.sqrt(np.mean(audio ** 2)))
    result = {"seconds": round(len(audio) / rate, 2), **loudness(audio, rate), "true_peak_dbtp": db(true_peak(audio)),
              "sample_peak_db": db(peak), "rms_db": db(rms), "crest_factor_db": round(db(peak) - db(rms), 2) if rms > 1e-6 else None,
              "full_scale_samples": int(np.count_nonzero(np.abs(audio) >= 0.99999)), "silent": peak < 1e-4}
    if audio.shape[1] >= 2 and rms > 1e-6:
        left, right = audio[:, 0], audio[:, 1]
        size = math.sqrt(float(np.sum(left ** 2)) * float(np.sum(right ** 2)))
        middle, side = np.sqrt(np.mean((left + right) ** 2)) / 2, np.sqrt(np.mean((left - right) ** 2)) / 2
        result["stereo"] = {
            "correlation": round(float(np.sum(left * right)) / size, 3) if size > 1e-9 else None,
            "side_to_mid_db": round(db(float(side)) - db(float(middle)), 2),
            "left_minus_right_db": round(db(float(np.sqrt(np.mean(left ** 2)))) - db(float(np.sqrt(np.mean(right ** 2)))), 2)}
    return result


def spectrum(audio: np.ndarray, rate: int) -> dict:
    """Energy per band relative to the whole, and the strongest frequencies."""
    mono_power, size = None, 8192
    if len(audio) < size:
        audio = np.pad(audio, ((0, size - len(audio)), (0, 0)))
    window = np.hanning(size)[:, None]
    starts = range(0, len(audio) - size + 1, size // 2)
    for start in starts:
        part = np.sum(np.abs(np.fft.rfft(audio[start:start + size, :2] * window, axis=0)) ** 2, axis=1)
        mono_power = part if mono_power is None else mono_power + part
    freqs = np.fft.rfftfreq(size, 1 / rate)
    heard = (freqs >= 20) & (freqs <= 20000)
    total = float(np.sum(mono_power[heard]))
    if total <= 1e-12:
        return {"bands_db": {name: FLOOR for name, _, _ in BANDS}, "centroid_hz": None, "strongest_hz": []}
    bands = {}
    for name, low, high in BANDS:
        share = float(np.sum(mono_power[(freqs >= low) & (freqs < high)])) / total
        bands[name] = round(10 * math.log10(share), 1) if share > 1e-12 else FLOOR
    peaks = [i for i in range(2, len(freqs) - 2) if heard[i] and mono_power[i] == max(mono_power[i - 2:i + 3])]
    peaks.sort(key=lambda i: -mono_power[i])
    top = float(mono_power[peaks[0]]) if peaks else 1.0
    return {"bands_db": bands, "centroid_hz": round(float(np.sum(freqs[heard] * mono_power[heard])) / total),
            "strongest_hz": [{"hz": round(float(freqs[i])), "relative_db": round(10 * math.log10(mono_power[i] / top), 1)}
                             for i in peaks[:6] if mono_power[i] > top * 1e-6]}


def silences(audio: np.ndarray, rate: int, threshold_db: float = -60.0, minimum: float = 0.5) -> list[dict]:
    """Stretches quieter than the threshold, in seconds."""
    hop = max(1, rate // 100)
    count = -(-len(audio) // hop)
    level = np.max(np.abs(audio), axis=1)
    level = np.pad(level, (0, count * hop - len(level))).reshape(count, hop).max(axis=1)
    quiet = np.concatenate(([False], level < 10 ** (threshold_db / 20), [False]))
    edges = np.flatnonzero(quiet[1:] != quiet[:-1])
    found = [(a * hop / rate, min(b * hop, len(audio)) / rate) for a, b in zip(edges[::2], edges[1::2])]
    return [{"start": round(a, 2), "end": round(b, 2), "seconds": round(b - a, 2)} for a, b in found if b - a >= minimum]
