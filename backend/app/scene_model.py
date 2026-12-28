"""Sonda De Escena Generada: el encuadre completo, no solo el rostro.

Un video generado por IA se delata también —y a veces únicamente— en el fondo, la ropa,
la iluminación o las texturas. Conjunto SigLIP2-SO400M + DINOv2-L afinado sobre OpenFake
(~100 000 imágenes, más de 25 generadores), licencia MIT.

https://huggingface.co/Bombek1/ai-image-detector-siglip-dinov2

scripts/fetch_models.py fusiona los adaptadores LoRA una única vez: aquí se cargan dos
ViT corrientes. La arquitectura se construye con la configuración local, sin red.
"""

import json
from functools import lru_cache

import timm
import torch
from PIL import Image
from torch import nn
from torchvision import transforms
from transformers import AutoImageProcessor, SiglipVisionConfig, SiglipVisionModel

from app.detector_runtime import MODELS, load_mapped, logger, pick_device, square_grid

FOLDER = MODELS / "Sonda_De_Escena_Generada"
WEIGHTS = FOLDER / "model.safetensors"


class SceneDetector(nn.Module):
    def __init__(self, config: dict):
        super().__init__()
        self.siglip = SiglipVisionModel(SiglipVisionConfig.from_pretrained(FOLDER / "siglip"))
        self.dinov2 = timm.create_model(config["dinov2_model"], pretrained=False, num_classes=0, img_size=config["image_size"])
        width = self.siglip.config.hidden_size + self.dinov2.num_features
        self.head = nn.Sequential(nn.LayerNorm(width), nn.Linear(width, 512), nn.GELU(), nn.Dropout(0.3),
                                  nn.Linear(512, 256), nn.GELU(), nn.Dropout(0.3), nn.Linear(256, 1))

    def forward(self, siglip_pixels, dinov2_pixels):
        """(probabilidad de escena generada, tokens de parche de la torre SigLIP)."""
        seen = self.siglip(pixel_values=siglip_pixels)
        features = torch.cat([seen.pooler_output, self.dinov2(dinov2_pixels)], dim=-1)
        return torch.sigmoid(self.head(features)).item(), seen.last_hidden_state


@lru_cache(maxsize=1)
def load():
    from safetensors.torch import load_file

    config = json.loads((FOLDER / "config.json").read_text(encoding="utf-8"))
    device = pick_device(3.5)
    model = load_mapped(lambda: SceneDetector(config), load_file(WEIGHTS), device)
    resize = transforms.Compose([
        transforms.Resize((config["image_size"],) * 2, interpolation=transforms.InterpolationMode.BICUBIC),
        transforms.ToTensor(),
        transforms.Normalize(mean=[0.485, 0.456, 0.406], std=[0.229, 0.224, 0.225]),
    ])
    logger.info("Sonda de escena (SigLIP2 + DINOv2) cargada en %s", device)
    return model, AutoImageProcessor.from_pretrained(FOLDER / "siglip"), resize, device


def available() -> bool:
    return WEIGHTS.is_file()


@torch.inference_mode()
def score(image: Image.Image):
    """(probabilidad 0-1, activaciones [C, 27, 27]) del encuadre completo."""
    model, processor, resize, device = load()
    image = image.convert("RGB")
    siglip_pixels = processor(images=image, return_tensors="pt")["pixel_values"].to(device)
    value, tokens = model(siglip_pixels, resize(image).unsqueeze(0).to(device))
    return value, square_grid(tokens[0])
