"""Detector de contenido generado: rasgos de los generadores de video en lo que muestra cada fotograma.

Es la rama de contenido de CaDet (Show Lab, NUS, 2026): un DINOv3 ViT-L/16 que mira 8
fotogramas de un mismo segundo, en el centro del video, y promedia lo que dice de cada uno.

CaDet añade otra rama, que busca el ritmo con que los generadores decodifican los
fotogramas. No se usa: la recompresión de las redes sociales altera ese rastro y, en los
400 videos de calibración, el sistema acierta más sin ella (ver models/README.md).

https://github.com/showlab/vae-rhythm — código MIT. Pesos bajo la licencia de DINOv3
(Meta): permite investigar y derivar, y obliga a reconocer su uso al publicar.

scripts/fetch_models.py fusiona los adaptadores una única vez: aquí se carga un ViT
corriente, sin las 96 descomposiciones SVD del código original.
"""

import io
from functools import lru_cache

import cv2
import numpy as np
import timm
import torch
from PIL import Image
from torch import nn

from app.detector_runtime import MODELS, load_mapped, logger, pick_device

WEIGHTS = MODELS / "Detector_De_Contenido_Generado.safetensors"
_MEAN = torch.tensor([0.485, 0.456, 0.406]).view(1, 3, 1, 1)
_STD = torch.tensor([0.229, 0.224, 0.225]).view(1, 3, 1, 1)


class ContentDetector(nn.Module):
    """Los nombres de las capas son los del archivo de pesos original."""

    def __init__(self):
        super().__init__()
        self.backbone = timm.create_model("vit_large_patch16_dinov3", pretrained=False, num_classes=0)
        self.head = nn.Linear(1024, 2)

    def forward(self, x):
        """[T, 3, 224, 224] → un logit por fotograma."""
        logits = self.head(self.backbone.forward_features(x)[:, 0])
        return logits[:, 1] - logits[:, 0]


@lru_cache(maxsize=1)
def load():
    from safetensors.torch import load_file

    device = pick_device(2.0)
    model = load_mapped(ContentDetector, load_file(WEIGHTS), device)
    logger.info("Detector de contenido generado (CaDet) cargado en %s", device)
    return model, device


def available() -> bool:
    return WEIGHTS.is_file()


def prepare(frames: list[Image.Image]) -> torch.Tensor:
    """Preparación de CaDet: cuadrado central de 256 px, con su paso por JPEG, a 224 px."""
    out = []
    for image in frames:
        side = min(image.size)
        x, y = (image.width - side) // 2, (image.height - side) // 2
        square = image.convert("RGB").crop((x, y, x + side, y + side)).resize((256, 256), Image.BICUBIC)
        buffer = io.BytesIO()
        square.save(buffer, "JPEG", quality=95)
        out.append(cv2.resize(np.asarray(Image.open(buffer).convert("RGB")), (224, 224), interpolation=cv2.INTER_CUBIC))
    x = torch.from_numpy(np.stack(out)).permute(0, 3, 1, 2).float() / 255.0
    return (x - _MEAN) / _STD


@torch.inference_mode()
def score(frames: list[Image.Image]) -> float:
    """Logit medio de los fotogramas de preprocessing.clip_indices."""
    model, device = load()
    return model(prepare(frames).to(device)).mean().item()
