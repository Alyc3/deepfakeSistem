"""Detector Temporal: el ritmo que dejan los generadores de video en el tiempo.

CaDet (Show Lab, NUS, 2026): los generadores decodifican los fotogramas por
grupos, y esa cadencia deja un rastro que el video de cámara no tiene. Dos
modelos DINOv3 ViT-L/16 miran 8 fotogramas del primer segundo: uno entrenado con
ese rastro y otro con el contenido.

https://github.com/showlab/vae-rhythm — código MIT. Pesos bajo la licencia de DINOv3
(Meta): permite investigar y derivar, y obliga a reconocer su uso al publicar.

scripts/fetch_models.py fusiona los adaptadores una única vez: aquí se cargan dos
ViT corrientes, sin peft ni las 96 descomposiciones SVD del código original.
"""

import io
import json
from functools import lru_cache

import cv2
import numpy as np
import timm
import torch
import torch.nn.functional as F
from PIL import Image
from torch import nn

from app.detector_runtime import MODELS, logger, pick_device, release_memory

FOLDER = MODELS / "Detector_Temporal"
FILES = tuple(FOLDER / name for name in ("artifact.safetensors", "semantic.safetensors", "calibration.json"))
CLIP = 31                       # fotogramas consecutivos que necesita
_BLOCKS = (8, 12, 16)           # bloques cuyas estadísticas alimentan la cabeza de artefactos
_MEAN = torch.tensor([0.485, 0.456, 0.406]).view(1, 3, 1, 1)
_STD = torch.tensor([0.229, 0.224, 0.225]).view(1, 3, 1, 1)


def _backbone():
    return timm.create_model("vit_large_patch16_dinov3", pretrained=False, num_classes=0)


class ArtifactPath(nn.Module):
    def __init__(self):
        super().__init__()
        self.vision = _backbone()
        width = 3 * 1024 * len(_BLOCKS)
        self.head = nn.Sequential(nn.Dropout(0.2), nn.Linear(1024, 1))
        self.head_b = nn.Sequential(nn.LayerNorm(width), nn.Linear(width, 256), nn.GELU(), nn.Dropout(0.2), nn.Linear(256, 1))

    def forward(self, x):
        """[T, 3, 224, 224] → (logit genérico, logit de artefactos) del clip."""
        seen, prefix = {}, self.vision.num_prefix_tokens
        hooks = [self.vision.blocks[b - 1].register_forward_hook(lambda _m, _i, out, b=b: seen.__setitem__(b, out)) for b in _BLOCKS]
        try:
            cls = self.vision.forward_features(x)[:, 0]
        finally:
            for hook in hooks:
                hook.remove()
        stats = torch.cat([part for b in _BLOCKS for part in
                           (seen[b][:, 0], seen[b][:, prefix:].mean(1), seen[b][:, prefix:].std(1))], -1)
        return self.head(cls.mean(0)).item(), self.head_b(stats.mean(0)).item()


class SemanticPath(nn.Module):
    def __init__(self):
        super().__init__()
        self.backbone = _backbone()
        self.head = nn.Linear(1024, 2)

    def forward(self, x):
        """[T, 3, 224, 224] → logit de la probabilidad media de los fotogramas."""
        logits = self.head(self.backbone.forward_features(x)[:, 0])
        z = (logits[:, 1] - logits[:, 0]).double()
        return (torch.logsumexp(F.logsigmoid(z), 0) - torch.logsumexp(F.logsigmoid(-z), 0)).item()


@lru_cache(maxsize=1)
def _load():
    from safetensors.torch import load_file

    device = pick_device(4.0)
    models = []
    for kind, path in ((ArtifactPath, FILES[0]), (SemanticPath, FILES[1])):
        model = kind()
        # Con el archivo ya en fp32, los pesos se usan mapeados desde el disco, sin copiarlos.
        model.load_state_dict({k: v.float() for k, v in load_file(path).items()}, assign=True)
        models.append(model.to(device).eval())
    release_memory()
    logger.info("Detector temporal (CaDet) cargado en %s", device)
    return *models, json.loads(FILES[2].read_text(encoding="utf-8")), device


def available() -> bool:
    return all(path.is_file() for path in FILES)


def clip_frames(frames: list[Image.Image]) -> np.ndarray:
    """Preparación de CaDet: 8 fotogramas de 256 px, con su paso por JPEG. uint8 [8, 256, 256, 3]."""
    picked = frames[::2][:16]
    if len(picked) < 16:
        picked = [picked[i] for i in np.round(np.linspace(0, len(picked) - 1, 16)).astype(int)]
    out = []
    for image in picked[::2]:
        side = min(image.size)
        x, y = (image.width - side) // 2, (image.height - side) // 2
        square = image.convert("RGB").crop((x, y, x + side, y + side)).resize((256, 256), Image.BICUBIC)
        buffer = io.BytesIO()
        square.save(buffer, "JPEG", quality=95)
        out.append(np.asarray(Image.open(buffer).convert("RGB")))
    return np.stack(out)


def _tensor(frames: np.ndarray) -> torch.Tensor:
    x = torch.from_numpy(np.ascontiguousarray(frames)).permute(0, 3, 1, 2).float() / 255.0
    return (x - _MEAN) / _STD


@torch.inference_mode()
def score(frames: list[Image.Image]) -> float:
    """Puntuación del clip, en desviaciones típicas sobre los videos auténticos de los autores."""
    artifact, semantic, calibration, device = _load()
    clip = clip_frames(frames)
    heads, fusion = calibration["heads"], calibration["fusion"]
    a, b = artifact(_tensor(clip[:, 16:240, 16:240]).to(device))
    trace = (a - heads["A_mean"]) / heads["A_std"] + (b - heads["B_mean"]) / heads["B_std"]
    small = np.stack([cv2.resize(f, (224, 224), interpolation=cv2.INTER_CUBIC) for f in clip])
    content = semantic(_tensor(small).to(device))
    return sum((value - fusion[key][0]) / fusion[key][1] for key, value in (("sem", content), ("art", trace)))
