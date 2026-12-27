"""Utilidades comunes de los detectores que se cargan bajo demanda."""

import logging
import math
from pathlib import Path

import torch

logger = logging.getLogger("certiface.detectors")

MODELS = Path(__file__).resolve().parent.parent / "models"


def pick_device(needed_gib: float) -> torch.device:
    """CUDA si queda VRAM holgada para el modelo; si no, CPU."""
    if torch.cuda.is_available() and torch.cuda.mem_get_info()[0] >= needed_gib * 2**30:
        return torch.device("cuda")
    return torch.device("cpu")


def square_grid(tokens: torch.Tensor) -> torch.Tensor:
    """Tokens de parche [N, C] de un ViT de entrada cuadrada → [C, g, g] (para EigenCAM)."""
    side = math.isqrt(tokens.shape[0])
    return tokens.reshape(side, side, -1).permute(2, 0, 1)
