"""Detector De Video Generado: ¿salió este fotograma de un generador de video?

WaveRep (Corvi et al., «Seeing What Matters», NeurIPS 2025, GRIP-UNINA): un
DINOv2 ViT-B/14 con registros entrenado con fotogramas de video H.264. Es lo que
le faltaba a la sonda de escena, entrenada con imágenes sueltas: la compresión
del propio video no le parece un indicio de generación.

https://github.com/grip-unina/WaveRep-SyntheticVideoDetection — licencia de
GRIP-UNINA, solo para uso informativo y sin ánimo de lucro, citando a los autores.

Mira píxeles sin reescalar (las huellas que busca desaparecen al reducir), en un
recorte central de 504 px. No admite cuantización int8: probada, pasa a condenar
el video auténtico de ejemplo de los autores.
"""

from functools import lru_cache

import timm
import torch
from PIL import Image
from torchvision import transforms

from app.detector_runtime import MODELS, logger, pick_device, square_grid

WEIGHTS = MODELS / "Detector_De_Video_Generado.pth"
CROP = 504
FRAMES = 8   # fotogramas por video (el modelo más caro por lectura: ~8 s en un portátil)

_transform = transforms.Compose([
    transforms.CenterCrop((CROP, CROP)),
    transforms.ToTensor(),
    transforms.Normalize(mean=[0.485, 0.456, 0.406], std=[0.229, 0.224, 0.225]),
])


@lru_cache(maxsize=1)
def _load():
    model = timm.create_model("vit_base_patch14_reg4_dinov2", num_classes=1, pretrained=False, img_size=CROP)
    model.load_state_dict(torch.load(WEIGHTS, map_location="cpu", weights_only=True))
    device = pick_device(1.5)
    logger.info("Detector de video generado (WaveRep) cargado en %s", device)
    return model.to(device).eval(), device


def available() -> bool:
    return WEIGHTS.is_file()


def crop_box(size) -> tuple[int, int, int, int]:
    """Región del encuadre que ve el modelo (en un video pequeño, el encuadre entero)."""
    width, height = size
    w, h = min(width, CROP), min(height, CROP)
    x, y = (width - w) // 2, (height - h) // 2
    return x, y, x + w, y + h


@torch.inference_mode()
def score(image: Image.Image):
    """(logit, activaciones [C, 36, 36]). Logit > 0: generado."""
    model, device = _load()
    tokens = model.forward_features(_transform(image.convert("RGB")).unsqueeze(0).to(device))
    return model.forward_head(tokens)[0, -1].item(), square_grid(tokens[0, model.num_prefix_tokens:])
