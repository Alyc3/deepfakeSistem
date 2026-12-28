"""Utilidades comunes de los detectores."""

import logging
import math
from contextlib import contextmanager
from pathlib import Path

import torch
from torch import nn

logger = logging.getLogger("certiface.detectors")

MODELS = Path(__file__).resolve().parent.parent / "models"


def pick_device(needed_gib: float) -> torch.device:
    """CUDA si queda VRAM holgada para el modelo; si no, CPU."""
    if torch.cuda.is_available() and torch.cuda.mem_get_info()[0] >= needed_gib * 2**30:
        return torch.device("cuda")
    return torch.device("cpu")


@contextmanager
def _weightless():
    """Los parámetros que se crean aquí dentro no ocupan memoria ni se inicializan."""
    register = nn.Module.register_parameter

    def register_on_meta(self, name, parameter):
        register(self, name, None if parameter is None else nn.Parameter(parameter.to("meta"), requires_grad=False))

    nn.Module.register_parameter = register_on_meta
    try:
        yield
    finally:
        nn.Module.register_parameter = register


def load_mapped(build, state: dict, device: torch.device) -> nn.Module:
    """Construye el modelo y le asigna sus pesos sin copiarlos.

    `state` viene de safetensors: en CPU los pesos son el propio archivo mapeado desde el
    disco. El sistema puede soltar esa memoria y volver a leerla, así que los cuatro
    detectores (unos 8 GB) conviven en la VM de 12 GB. Crear antes el modelo con pesos al
    azar ocuparía otro tanto, y el gestor de memoria de PyTorch en ARM no lo devuelve.
    """
    with _weightless():
        model = build()
    model.load_state_dict(state, strict=True, assign=True)
    return model.to(device).eval()


def square_grid(tokens: torch.Tensor) -> torch.Tensor:
    """Tokens de parche [N, C] de un ViT de entrada cuadrada → [C, g, g] (para EigenCAM)."""
    side = math.isqrt(tokens.shape[0])
    return tokens.reshape(side, side, -1).permute(2, 0, 1)
