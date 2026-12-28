"""Utilidades comunes de los detectores que se cargan bajo demanda."""

import ctypes
import logging
import math
import sys
from pathlib import Path

import torch

logger = logging.getLogger("certiface.detectors")

MODELS = Path(__file__).resolve().parent.parent / "models"


def pick_device(needed_gib: float) -> torch.device:
    """CUDA si queda VRAM holgada para el modelo; si no, CPU."""
    if torch.cuda.is_available() and torch.cuda.mem_get_info()[0] >= needed_gib * 2**30:
        return torch.device("cuda")
    return torch.device("cpu")


def release_memory() -> None:
    """Devuelve al sistema la memoria que glibc retiene tras cargar un modelo.

    Al convertir y copiar pesos quedan libres miles de bloques que el proceso no suelta
    por sí solo; en la VM de 12 GB esa diferencia decide si caben todos los detectores.
    """
    if sys.platform == "linux":
        try:
            ctypes.CDLL(None).malloc_trim(0)
        except (AttributeError, OSError):   # otra libc: no hay nada que liberar así
            pass


def square_grid(tokens: torch.Tensor) -> torch.Tensor:
    """Tokens de parche [N, C] de un ViT de entrada cuadrada → [C, g, g] (para EigenCAM)."""
    side = math.isqrt(tokens.shape[0])
    return tokens.reshape(side, side, -1).permute(2, 0, 1)
