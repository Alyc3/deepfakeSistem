"""Fusión calibrada: de las señales de los detectores a un dictamen de video.

Sin dependencias de los modelos (no importa torch), como app.video_rule: la
comparten producción, la evaluación y las pruebas.

En lugar de umbrales escritos a mano, combina las señales con una regresión
logística ajustada sobre videos etiquetados (scripts/fit_fusion.py). El ajuste
vive en models/fusion.json; mientras ese archivo no exista, el dictamen de
video lo sigue dando app.video_rule.

Decisiones del diseño:

- Pesos nunca negativos. Cada detector mide indicios de manipulación: que uno
  "reste" solo puede deberse a un atajo de la muestra (calidad, filtros), como
  el detector de difusión facial, que puntúa más alto lo auténtico.
- Una señal ausente (video sin rostro) no aporta ni a favor ni en contra.
- La probabilidad supone tantos auténticos como manipulados: no hereda la
  proporción del catálogo con que se ajustó.
- Cada señal se acota a Z_LIMIT desviaciones: una lectura anómala de un solo
  detector no basta para dictaminar con certeza casi absoluta.
- Entre los dos umbrales el sistema no dictamina: "Suspect".
"""

import json
import math
from pathlib import Path
from statistics import fmean, median

from app.video_rule import SWAP_SUSTAIN_FRAMES, sustained_level

FUSION_PATH = Path(__file__).resolve().parent.parent / "models" / "fusion.json"

FACE_DETECTORS = ("face_forgery", "face_synthesis")
# Detectores que pueden participar, en el orden en que se informan.
DETECTORS = ("video_generated", "face_forgery", "face_synthesis", "temporal_trace", "scene_generated", "faceswap_dfdc")
# Lecturas por video de los detectores más lentos. Con 16 y 4 el acierto es el mismo
# (diferencia de AUC −0,000, IC 95 % ±0,008, en 400 videos) y tardan un tercio más.
FACE_FRAMES, SCENE_FRAMES = 12, 3
READINGS = {"face_forgery": FACE_FRAMES, "face_synthesis": FACE_FRAMES, "scene_generated": SCENE_FRAMES}

CAVEAT_INCONCLUSIVE = (
    "Las señales de los detectores no bastan para un dictamen: la probabilidad "
    "conjunta de manipulación queda en la franja en la que, sobre los videos de "
    "calibración, el sistema no alcanza la precisión exigida. Requiere revisión "
    "humana del rostro, sus bordes y la coherencia física de la escena."
)
CAVEAT_NO_FACE = (
    "No se detectó ningún rostro: el dictamen se apoya solo en el encuadre y no "
    "descarta una manipulación facial."
)


Z_LIMIT = 3.0   # más allá, la calibración casi no tiene videos que respalden la lectura


def spread(count: int, wanted: int) -> list[int]:
    """Hasta `wanted` posiciones distintas repartidas por todo `range(count)`, extremos incluidos."""
    if count <= 0 or wanted <= 0:
        return []
    if count <= wanted:
        return list(range(count))
    if wanted == 1:
        return [count // 2]
    return [round(i * (count - 1) / (wanted - 1)) for i in range(wanted)]


def logit(probability: float) -> float:
    p = min(max(probability, 1e-4), 1 - 1e-4)
    return math.log(p / (1 - p))


def sigmoid(value: float) -> float:
    return 1 / (1 + math.exp(-value)) if value >= 0 else math.exp(value) / (1 + math.exp(value))


def video_signals(readings: dict) -> dict:
    """Una señal por detector a partir de sus lecturas (`{clave: [valor, …]}`).

    Los detectores nuevos entregan logits (el temporal, su puntuación tipificada)
    y se promedian, como en sus artículos. Los heredados entregan probabilidades y
    conservan su agregado de producción. Sin lecturas, la señal es None.
    """
    signals = {}
    for key in DETECTORS:
        values = readings.get(key)
        if values is None:
            continue
        if not values:
            signals[key] = None
        elif key == "scene_generated":
            signals[key] = logit(median(values))
        elif key == "faceswap_dfdc":
            signals[key] = logit(sustained_level(values, SWAP_SUSTAIN_FRAMES))
        else:
            signals[key] = fmean(values)
    return signals


class Fusion:
    """Ajuste cargado: `detectors[clave] = {mean, std, weight, slope, offset}`."""

    def __init__(self, data: dict):
        unknown = set(data["detectors"]) - set(DETECTORS)
        if unknown:
            raise ValueError(f"fusion.json usa detectores desconocidos: {sorted(unknown)}")
        if not 0 <= data["real_below"] <= data["fake_above"] <= 1:
            raise ValueError("fusion.json: los umbrales no están ordenados entre 0 y 1")
        self.data = data
        self.fitted = data["detectors"]
        # Un peso nulo no cambia el dictamen: ese detector ni se ejecuta.
        self.detectors = tuple(k for k in DETECTORS if k in self.fitted and self.fitted[k]["weight"] > 0)
        if not self.detectors:
            raise ValueError("fusion.json: ningún detector tiene peso")

    def probability(self, signals: dict) -> float:
        total = self.data["intercept"]
        for key in self.detectors:
            value = signals.get(key)
            if value is not None:
                f = self.fitted[key]
                total += f["weight"] * min(max((value - f["mean"]) / f["std"], -Z_LIMIT), Z_LIMIT)
        return sigmoid(total)

    def detector_probability(self, key: str, value: float) -> float:
        """Lectura de UN detector en la escala común 0-1 (para el informe y los mapas)."""
        f = self.fitted[key]
        return sigmoid(f["slope"] * value + f["offset"])

    def verdict(self, signals: dict):
        """(etiqueta, confianza 0-100, nota | None)."""
        if all(signals.get(key) is None for key in self.detectors):
            return "Suspect", 50.0, CAVEAT_INCONCLUSIVE
        p = self.probability(signals)
        facial = [key for key in FACE_DETECTORS if key in self.detectors]
        no_face = bool(facial) and all(signals.get(key) is None for key in facial)
        note = CAVEAT_NO_FACE if no_face else None
        if p >= self.data["fake_above"]:
            return "Fake", round(p * 100, 2), None
        if p <= self.data["real_below"]:
            return "Real", round((1 - p) * 100, 2), note
        return "Suspect", round(p * 100, 2), " ".join(filter(None, (CAVEAT_INCONCLUSIVE, note)))


def load(path: Path = FUSION_PATH):
    """El ajuste vigente, o None si todavía no se ha calibrado."""
    return Fusion(json.loads(path.read_text(encoding="utf-8"))) if path.is_file() else None
