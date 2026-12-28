"""Detectores faciales: intercambio, reanimación o síntesis del rostro.

Dos modelos de los mismos autores con idéntica arquitectura (PE-Core-L y una capa
lineal) y la misma entrada. Relevan al B7 de DFDC (2020), que da falsas alarmas en
perfiles y rostros pequeños:

- `face_forgery` — Detector De Rostro Manipulado: GenD (WACV 2026), licencia MIT.
  https://github.com/yermandy/GenD
- `face_synthesis` — Detector De Rostro Sintético: TwinD (2026), entrenado además
  para rostros generados enteros. Pesos CC BY-NC 4.0 (uso no comercial) y acceso
  con cuenta de Hugging Face; por eso es OPCIONAL.
  https://github.com/yermandy/TwinD

El recorte debe ser el de su entrenamiento: rostro alineado por los ojos, la
nariz y la boca, con la caja ampliada 1,3 veces, a 224 px. Los puntos los da
YuNet; los autores usan SCRFD, cuyos pesos son otra descarga para lo mismo.
"""

from functools import lru_cache

import cv2
import numpy as np
import timm
import torch
from PIL import Image
from torch import nn
from torchvision import transforms

from app.detector_runtime import MODELS, logger, pick_device, release_memory, square_grid

WEIGHTS = {
    "face_forgery": MODELS / "Detector_De_Rostro_Manipulado.safetensors",
    "face_synthesis": MODELS / "Detector_De_Rostro_Sintetico.safetensors",
}
INPUT = 224
SCALE = 1.3
# Posición de los 5 puntos en el rostro alineado (fracción del lado).
_TEMPLATE = np.array([[0.34, 0.46], [0.66, 0.46], [0.5, 0.64], [0.37, 0.82], [0.63, 0.82]], dtype=np.float32)

_transform = transforms.Compose([
    transforms.Resize(INPUT, interpolation=transforms.InterpolationMode.BICUBIC),
    transforms.ToTensor(),
    transforms.Normalize(mean=[0.5] * 3, std=[0.5] * 3),
])


class FaceDetector(nn.Module):
    def __init__(self, normalize: bool):
        super().__init__()
        self.normalize = normalize   # GenD clasifica el vector normalizado; TwinD, tal cual
        self.backbone = timm.create_model("vit_pe_core_large_patch14_336", pretrained=False, dynamic_img_size=True)
        self.backbone.head = nn.Identity()
        self.head = nn.Linear(self.backbone.num_features, 2)  # (auténtico, manipulado)

    def forward(self, x):
        """(logit de manipulación, tokens). x: [1, 3, 224, 224]."""
        tokens = self.backbone.forward_features(x)
        features = self.backbone.forward_head(tokens)
        real, fake = self.head(nn.functional.normalize(features, dim=1) if self.normalize else features)[0].tolist()
        return fake - real, tokens


@lru_cache(maxsize=2)
def _load(key: str):
    from safetensors.torch import load_file

    # GenD se publicó con otros nombres para las mismas dos piezas.
    state = {name.replace("feature_extractor.backbone.", "backbone.").replace("model.linear.", "head."): tensor
             for name, tensor in load_file(WEIGHTS[key]).items()}
    model = FaceDetector(normalize=key == "face_forgery")
    # assign: en CPU los pesos son el propio archivo mapeado, no otra copia en memoria (1,3 GB).
    model.load_state_dict(state, assign=True)
    device = pick_device(2.5)
    model.to(device).eval()
    release_memory()
    logger.info("Detector facial %s cargado en %s", key, device)
    return model, device


def available(key: str) -> bool:
    return WEIGHTS[key].is_file()


def align(image: Image.Image, landmarks: np.ndarray):
    """(rostro alineado, matriz fotograma → rostro), o None si los puntos no lo permiten."""
    pairs = np.triu_indices(5, k=1)

    def distances(points):
        return np.linalg.norm(points[:, None] - points[None], axis=-1)[pairs]

    side = int(np.round(np.mean(distances(landmarks) / distances(_TEMPLATE)) * SCALE))
    if side < 8:
        return None
    margin = (SCALE - 1) / 2
    target = ((_TEMPLATE + margin) * side / SCALE).astype(np.float32)
    matrix = cv2.estimateAffinePartial2D(landmarks.astype(np.float32), target, method=cv2.LMEDS)[0]
    if matrix is None:
        return None
    face = cv2.warpAffine(np.asarray(image.convert("RGB")), matrix, (side, side), flags=cv2.INTER_LINEAR)
    return Image.fromarray(face), matrix


@torch.inference_mode()
def score(face: Image.Image, key: str = "face_forgery"):
    """(logit, activaciones [C, 16, 16]) de un rostro ya alineado. Más alto: más indicios."""
    model, device = _load(key)
    value, tokens = model(_transform(face).unsqueeze(0).to(device))
    return value, square_grid(tokens[0, model.backbone.num_prefix_tokens:])
