"""Detector de labios y voz: ¿la boca se mueve con lo que se oye?

Es la señal multimodal del sistema: la única que mira la imagen y escucha el audio a la
vez. Usa SyncNet (Chung y Zisserman, Oxford VGG; licencia MIT), la medida con la que se
sigue comprobando la sincronía labial. Lleva la boca y la voz a un mismo espacio y compara
cada instante con la voz de ese momento y con la de hasta 0,6 s antes o después. Si son la
misma escena, una posición encaja mucho mejor que las demás: esa ventaja es la «confianza».

Solo cuenta el DESAJUSTE. Que los labios encajen no prueba nada: los avatares modernos
están mejor sincronizados que muchas personas reales. Por eso la lectura es 0 desde
SYNCED en adelante y, sin voz suficiente, no hay lectura.

Un doblaje, una voz en off o un audio desplazado también desajustan los labios. Ninguno
es una falsificación del rostro: el perito debe descartarlos.
"""

import io
from functools import lru_cache
from typing import NamedTuple

import cv2
import numpy as np
import torch
from PIL import Image
from torch import nn

from app.detector_runtime import MODELS, load_mapped, logger, pick_device
from app.preprocessing import largest_face

WEIGHTS = MODELS / "Detector_De_Labios_Y_Voz.safetensors"

FPS, RATE = 25, 16_000          # los de SyncNet
STEP = RATE // FPS              # muestras de audio por fotograma
SECONDS, MIN_SECONDS = 8, 3     # tramo que se analiza y mínimo para intentarlo
SHIFT = 15                      # desfases que se comparan, en fotogramas, a cada lado
SYNCED = 3.0                    # confianza habitual para dar por sincronizado un video
VOICED = 0.6                    # parte del tramo con voz que hace falta para opinar
MAX_SIDE = 720
BATCH = 10


class Track(NamedTuple):
    """Voz del video y el tramo elegido: el que más voz tiene."""
    audio: np.ndarray   # int16, mono, 16 kHz; la muestra 0 coincide con el primer fotograma
    start: int          # fotograma (a 25 por segundo) en que empieza el tramo
    voiced: float       # parte del tramo con voz, de 0 a 1


def _conv(kind, norm, *args, **options):
    return kind(*args, **options), norm(args[1]), nn.ReLU()


class SyncNet(nn.Module):
    """Los nombres de las capas son los del archivo de pesos original."""

    def __init__(self):
        super().__init__()
        audio = lambda *a, **k: _conv(nn.Conv2d, nn.BatchNorm2d, *a, **k)
        image = lambda *a, **k: _conv(nn.Conv3d, nn.BatchNorm3d, *a, **k)
        self.netcnnaud = nn.Sequential(
            *audio(1, 64, 3, 1, 1), nn.MaxPool2d(1, 1), *audio(64, 192, 3, 1, 1), nn.MaxPool2d(3, (1, 2)),
            *audio(192, 384, 3, padding=1), *audio(384, 256, 3, padding=1), *audio(256, 256, 3, padding=1),
            nn.MaxPool2d(3, 2), *audio(256, 512, (5, 4)))
        self.netcnnlip = nn.Sequential(
            *image(3, 96, (5, 7, 7), (1, 2, 2)), nn.MaxPool3d((1, 3, 3), (1, 2, 2)),
            *image(96, 256, (1, 5, 5), (1, 2, 2), (0, 1, 1)), nn.MaxPool3d((1, 3, 3), (1, 2, 2), (0, 1, 1)),
            *image(256, 256, (1, 3, 3), padding=(0, 1, 1)), *image(256, 256, (1, 3, 3), padding=(0, 1, 1)),
            *image(256, 256, (1, 3, 3), padding=(0, 1, 1)), nn.MaxPool3d((1, 3, 3), (1, 2, 2)), *image(256, 512, (1, 6, 6)))
        self.netfcaud, self.netfclip = (
            nn.Sequential(nn.Linear(512, 512), nn.BatchNorm1d(512), nn.ReLU(), nn.Linear(512, 1024)) for _ in range(2))

    def forward(self, mouths, sounds):
        return self.netfclip(self.netcnnlip(mouths).flatten(1)), self.netfcaud(self.netcnnaud(sounds).flatten(1))


def available() -> bool:
    return WEIGHTS.is_file()


@lru_cache(maxsize=1)
def load():
    from safetensors.torch import load_file

    device = pick_device(1.5)
    model = load_mapped(SyncNet, load_file(WEIGHTS), device)
    logger.info("Detector de labios y voz (SyncNet) cargado en %s", device)
    return model, device


# --------------------------------------------------------------------- lectura
def read_audio(video_bytes: bytes, rate: int = RATE) -> np.ndarray | None:
    """Audio mono (int16) que empieza y acaba con la imagen; None si el video no lo tiene."""
    import av

    pieces, offset = [], None
    with av.open(io.BytesIO(video_bytes)) as container:
        if not container.streams.audio or not container.streams.video:
            return None
        stream, video = container.streams.audio[0], container.streams.video[0]
        first = float(video.start_time * video.time_base) if video.start_time is not None else 0.0
        resampler = av.AudioResampler(format="s16", layout="mono", rate=rate)
        for frame in container.decode(stream):
            if offset is None:
                offset = round(((frame.time or 0.0) - first) * rate)
            pieces += [part.to_ndarray().reshape(-1) for part in resampler.resample(frame)]
        if pieces:
            pieces += [part.to_ndarray().reshape(-1) for part in resampler.resample(None)]
        length = float(container.duration / av.time_base) if container.duration else None
    if not pieces:
        return None
    audio = np.concatenate(pieces)
    audio = np.pad(audio, (offset, 0)) if offset > 0 else audio[-offset:]
    return audio[:round(length * rate)] if length else audio


def read_track(video_bytes: bytes) -> Track | None:
    """Audio del video y su tramo con más voz; None si no hay audio o es demasiado corto."""
    audio = read_audio(video_bytes)
    if audio is None or len(audio) < MIN_SECONDS * RATE:
        return None

    # Hay voz donde la energía supera una parte de la habitual del propio video.
    blocks = audio[:len(audio) // STEP * STEP].reshape(-1, STEP).astype(float)
    energy = np.sqrt((blocks ** 2).mean(axis=1))
    active = (energy > max(np.percentile(energy, 95) * 0.15, 60)).astype(float)
    wanted = min(SECONDS * FPS, len(active))
    share = np.convolve(active, np.ones(wanted), "valid") / wanted
    start = int(np.argmax(share))
    return Track(audio, start, float(share[start]))


def read_window(video_bytes: bytes, start: int) -> list[np.ndarray]:
    """Fotogramas BGR del tramo, a 25 por segundo sea cual sea el ritmo del video."""
    import av

    frames, last, image = [], None, None
    with av.open(io.BytesIO(video_bytes)) as container:
        stream = container.streams.video[0]
        stream.thread_type = "AUTO"
        first = float(stream.start_time * stream.time_base) if stream.start_time is not None else 0.0
        if start:
            container.seek(int((first + start / FPS) / stream.time_base), stream=stream)
        scale = min(1, MAX_SIDE / max(stream.width, stream.height))
        size = {"width": int(stream.width * scale) // 2 * 2, "height": int(stream.height * scale) // 2 * 2}

        def emit(until):
            """Repite el último fotograma visto hasta el instante `until`."""
            nonlocal image
            while last is not None and len(frames) < SECONDS * FPS and (start + len(frames) + 0.5) / FPS <= until:
                if image is None:
                    image = last.reformat(**size, format="bgr24", interpolation="BICUBIC").to_ndarray()
                frames.append(image)

        for frame in container.decode(stream):
            if frame.time is None:
                continue
            emit(frame.time - first)
            if len(frames) == SECONDS * FPS:
                return frames
            last, image = frame, None
        if last is not None:
            emit(last.time - first + 1 / FPS)
    return frames


def crop_mouths(frames: list[np.ndarray]) -> np.ndarray | None:
    """Recorte del rostro de cada fotograma, como en SyncNet: uint8 [T, 224, 224, 3] en BGR."""
    found = []
    for i in range(0, len(frames), 5):
        face = largest_face(Image.fromarray(frames[i][:, :, ::-1]))
        if face:
            x, y, w, h = face[0]
            found.append((i, x + w / 2, y + h / 2, max(w, h) / 2))
    if len(found) < max(2, len(frames) / 10):
        return None
    track = np.array(found)
    boxes = np.array([np.median(track[max(0, i - 1):i + 2, 1:], axis=0) for i in range(len(track))])
    boxes = np.stack([np.interp(np.arange(len(frames)), track[:, 0], boxes[:, k]) for k in range(3)], axis=1)
    crops = []
    for frame, (cx, cy, half) in zip(frames, boxes):
        margin = int(half * 1.8)
        padded = cv2.copyMakeBorder(frame, margin, margin, margin, margin, cv2.BORDER_CONSTANT, value=(110, 110, 110))
        cx, cy = cx + margin, cy + margin
        crops.append(cv2.resize(padded[int(cy - half):int(cy + half * 1.8), int(cx - half * 1.4):int(cx + half * 1.4)], (224, 224)))
    return np.stack(crops)


@lru_cache(maxsize=1)
def _mel_bank() -> tuple[np.ndarray, np.ndarray]:
    """26 filtros mel y la DCT que los reduce a 13 coeficientes."""
    mel = np.linspace(0, 2595 * np.log10(1 + RATE / 2 / 700), 28)
    edges = np.floor(513 * 700 * (10 ** (mel / 2595) - 1) / RATE).astype(int)
    bank = np.zeros((26, 257))
    for j, (low, mid, high) in enumerate(zip(edges, edges[1:], edges[2:])):
        bank[j, low:mid] = (np.arange(low, mid) - low) / (mid - low)
        bank[j, mid:high] = (high - np.arange(mid, high)) / (high - mid)
    cosine = np.cos(np.pi * np.arange(13)[:, None] * (2 * np.arange(26) + 1) / 52) * np.sqrt(2 / 26)
    cosine[0] /= np.sqrt(2)
    return bank, cosine


def mfcc(audio: np.ndarray) -> np.ndarray:
    """MFCC de SyncNet (los de python_speech_features): 100 vectores de 13 por segundo."""
    signal = audio.astype(np.float64)
    signal = np.append(signal[0], signal[1:] - 0.97 * signal[:-1])
    count = 1 + max(0, int(np.ceil((len(signal) - 400) / 160)))
    signal = np.pad(signal, (0, max(0, (count - 1) * 160 + 400 - len(signal))))
    power = np.abs(np.fft.rfft(signal[np.arange(400) + 160 * np.arange(count)[:, None]], 512)) ** 2 / 512
    bank, cosine = _mel_bank()
    tiny = np.finfo(float).eps
    out = np.log(np.maximum(power @ bank.T, tiny)) @ cosine.T
    out *= 1 + 11 * np.sin(np.pi * np.arange(13) / 22)
    out[:, 0] = np.log(np.maximum(power.sum(axis=1), tiny))
    return out


# --------------------------------------------------------------------- lectura del modelo
@torch.inference_mode()
def compare(mouths: np.ndarray, audio: np.ndarray) -> tuple[float, int]:
    """(confianza, desfase en fotogramas) entre los recortes y la voz de ese mismo tramo."""
    model, device = load()
    images = torch.from_numpy(mouths).permute(3, 0, 1, 2).float()
    sounds = torch.from_numpy(mfcc(audio).T).float()[None]
    last = min(len(mouths), len(audio) // STEP) - 5
    seen, heard = [], []
    for start in range(0, last, BATCH):
        picks = range(start, min(last, start + BATCH))
        v, a = model(torch.stack([images[:, i:i + 5] for i in picks]).to(device),
                     torch.stack([sounds[:, :, i * 4:i * 4 + 20] for i in picks]).to(device))
        seen.append(v.float().cpu())
        heard.append(a.float().cpu())
    seen, heard = torch.cat(seen), nn.functional.pad(torch.cat(heard), (0, 0, SHIFT, SHIFT))
    distance = torch.stack([(v - heard[i:i + 2 * SHIFT + 1] + 1e-6).norm(dim=1) for i, v in enumerate(seen)]).mean(dim=0)
    best = int(distance.argmin())
    return float(distance.median() - distance[best]), SHIFT - best


def analyze(video_bytes: bytes, only_voiced: bool = True) -> dict:
    """{confidence, offset, voiced, second}, o {reason} si no hay nada que comparar."""
    track = read_track(video_bytes)
    if track is None:
        return {"reason": "sin audio"}
    heard = {"voiced": round(track.voiced, 4), "second": track.start / FPS}
    if only_voiced and track.voiced < VOICED:
        return {**heard, "reason": "sin voz suficiente"}
    frames = read_window(video_bytes, track.start)
    if len(frames) < MIN_SECONDS * FPS:
        return {**heard, "reason": "tramo demasiado corto"}
    mouths = crop_mouths(frames)
    if mouths is None:
        return {**heard, "reason": "sin rostro"}
    confidence, offset = compare(mouths, track.audio[track.start * STEP:(track.start + len(frames)) * STEP])
    return {**heard, "confidence": round(confidence, 4), "offset": offset}


def mismatch(result: dict) -> float | None:
    """Lectura del detector: 0 si los labios encajan con la voz, hasta SYNCED si no encajan en nada."""
    if "confidence" not in result or result["voiced"] < VOICED:
        return None
    return round(max(0.0, SYNCED - result["confidence"]), 4)


def score(video_bytes: bytes) -> float | None:
    return mismatch(analyze(video_bytes))
