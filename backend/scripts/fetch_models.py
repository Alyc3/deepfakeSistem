"""Descarga y prepara los pesos de los cinco detectores, que no se versionan en git.

GitHub limita los archivos a 100 MB. Este script los reconstruye desde sus fuentes
oficiales, siempre en la misma revisión (ver backend/models/README.md). Uso, desde
backend/ y con el entorno virtual activado:

    python scripts/fetch_models.py                       # los cinco (~8 GB)
    python scripts/fetch_models.py scene_generated       # solo uno

Es idempotente: lo que ya existe no se vuelve a descargar.

El detector de rostro sintético (TwinD) pide cuenta: acepta antes sus condiciones en
https://huggingface.co/yermandy/TwinD y ejecuta `hf auth login` (o define HF_TOKEN; en
la VM, el archivo .secrets/hf_token). Los demás no la necesitan.
"""

import argparse
import hashlib
import json
import shutil
import sys
import urllib.request
from pathlib import Path

MODELS = Path(__file__).resolve().parent.parent / "models"

# Revisiones auditadas: si los autores cambian sus pesos, aquí no cambia nada.
REVISIONS = {
    "yermandy/GenD_PE_L": "4fd5a38cf071af2640d314110826ed5cd25cab88",
    "yermandy/TwinD": "e9557c68533b6ec2388973e7f5eba456536892bb",
    "Jack97/CaDet": "e6a58309380b2fa2a3572a535fd63202157a1210",
    "Bombek1/ai-image-detector-siglip-dinov2": "6455cf791436ee914c9556ab71578cce9761fef7",
    "timm/vit_large_patch16_dinov3.lvd1689m": "30c1109559f65dea34316b0d4842d35c5771fe11",
}


def hub_file(repo: str, name: str) -> str:
    from huggingface_hub import hf_hub_download

    return hf_hub_download(repo, name, revision=REVISIONS[repo])


def fetch_face(repo: str, name: str, target_name: str):
    """Detectores faciales (GenD y TwinD): safetensors desde Hugging Face, sin cambios."""
    target = MODELS / target_name
    if target.exists():
        print(f"✓ {target.name} ya existe")
        return

    print(f"Descargando {target.name} (~1.3 GB)…")
    tmp = target.with_suffix(".download")
    shutil.copyfile(hub_file(repo, name), tmp)
    tmp.replace(target)
    print(f"✓ {target.name} descargado")


def merge_scene(state: dict, scale: float) -> dict:
    """SigLIP2 y DINOv2 con sus LoRA → pesos corrientes de scene_model.SceneDetector, en fp32."""
    merged, pending = {}, {k for k in state if ".lora_" in k}
    for name, tensor in state.items():
        if ".lora_" in name:
            continue
        weight = tensor.float()
        for base, adapter in ((".base_layer.weight", ".lora_{}.default.weight"), (".original.weight", ".lora_{}.weight")):
            if name.endswith(base):
                down, up = (name.removesuffix(base) + adapter.format(side) for side in "AB")
                weight = weight + (state[up].float() @ state[down].float()) * scale
                pending -= {down, up}
        name = name.replace(".base_layer.", ".").replace(".original.", ".")
        merged[name.replace("siglip.base_model.model.vision_model.", "siglip.").replace("classifier.head.", "head.")] = weight
    if pending:
        raise RuntimeError(f"Adaptadores de la sonda de escena sin aplicar: {sorted(pending)[:3]}")
    return merged


def fetch_scene():
    """Sonda De Escena Generada: checkpoint del autor → dos ViT corrientes en fp32."""
    folder = MODELS / "Sonda_De_Escena_Generada"
    target = folder / "model.safetensors"
    if target.exists():
        print(f"✓ {folder.name} ya existe")
        return

    import torch
    from safetensors.torch import save_file

    config = json.loads((folder / "config.json").read_text(encoding="utf-8"))
    previous = folder / "weights.pth"    # descargado por versiones anteriores de este script
    if previous.exists():
        state = torch.load(previous, map_location="cpu", mmap=True, weights_only=True)
    else:
        print("Descargando Sonda De Escena Generada (~2.1 GB)…")
        # El original trae metadatos que el modo seguro rechaza: se confía en la revisión
        # auditada solo para esta conversión, y se guarda un archivo de solo-tensores.
        source = hub_file("Bombek1/ai-image-detector-siglip-dinov2", "pytorch_model.pt")
        state = torch.load(source, map_location="cpu", mmap=True, weights_only=False)["model_state_dict"]
    tmp = target.with_suffix(".download")
    save_file({k: v.contiguous() for k, v in merge_scene(state, config["lora_alpha"] / config["lora_rank"]).items()}, tmp)
    tmp.replace(target)
    print(f"✓ {folder.name} listo" + (f" ({previous.name} ya no hace falta)" if previous.exists() else ""))


def merge_artifact(base: dict, adapter: dict) -> dict:
    """DINOv3 + LoRA (rango 16, alfa 32) → pesos corrientes de temporal_trace_model.ArtifactPath."""
    merged = {f"vision.{k}": v.float() for k, v in base.items()}
    pending = {k for k in adapter if "lora_" in k}
    for name in base:
        if not name.endswith("attn.qkv.weight"):
            continue
        prefix = f"vision.base_model.model.{name.removesuffix('.weight')}."
        down, up = (f"{prefix}lora_{side}.default.weight" for side in "AB")
        merged[f"vision.{name}"] = merged[f"vision.{name}"] + 2.0 * (adapter[up].float() @ adapter[down].float())
        pending -= {down, up}
    if pending:
        raise RuntimeError(f"Adaptadores de CaDet sin aplicar: {sorted(pending)[:3]}")
    return merged | {k: v.float() for k, v in adapter.items() if k.startswith("head")}


def merge_semantic(base: dict, adapter: dict) -> dict:
    """DINOv3 con el último componente SVD de cada atención sustituido por el entrenado."""
    import torch

    def patched(weight, prefix):
        u, s, v = torch.linalg.svd(weight, full_matrices=False)
        trained = (adapter[f"{prefix}.{part}_residual"].float() for part in "USV")
        tu, ts, tv = trained
        used.update(f"{prefix}.{part}_residual" for part in "USV")
        return weight - s[-1] * torch.outer(u[:, -1], v[-1]) + tu @ torch.diag(ts) @ tv

    used, merged = set(), {f"backbone.{k}": v.float() for k, v in base.items()}
    for name, weight in base.items():
        block = f"backbone.{name.removesuffix('.weight')}"
        if name.endswith("attn.proj.weight"):
            merged[f"backbone.{name}"] = patched(weight.float(), block)
        elif name.endswith("attn.qkv.weight"):
            merged[f"backbone.{name}"] = torch.cat(
                [patched(part, f"{block}.{letter}") for letter, part in zip("qkv", weight.float().chunk(3))])
    pending = {k for k in adapter if "_residual" in k} - used
    if pending:
        raise RuntimeError(f"Residuos de CaDet sin aplicar: {sorted(pending)[:3]}")
    return merged | {k: v.float() for k, v in adapter.items() if k.startswith("head")}


def fetch_temporal():
    """Detector Temporal: DINOv3 + adaptadores de CaDet → dos ViT corrientes."""
    folder = MODELS / "Detector_Temporal"
    if (folder / "calibration.json").exists():
        print(f"✓ {folder.name} ya existe")
        return

    from safetensors.torch import load_file, save_file

    print("Descargando Detector Temporal (DINOv3 ~1.2 GB + adaptadores)…")
    base = load_file(hub_file("timm/vit_large_patch16_dinov3.lvd1689m", "model.safetensors"))
    source = {name: hub_file("Jack97/CaDet", f"seed0/{name}")
              for name in ("artifact_path.safetensors", "semantic_path.safetensors", "calibration.json")}
    folder.mkdir(exist_ok=True)
    print("Fusionando adaptadores (varios minutos en CPU)…")
    for name, merge in (("artifact", merge_artifact), ("semantic", merge_semantic)):
        state = merge(base, load_file(source[f"{name}_path.safetensors"]))
        # Valores redondeados a fp16, como en la calibración, pero guardados en fp32: así se
        # usan mapeados desde el disco, sin ocupar 2,4 GB de memoria (temporal_trace_model).
        save_file({k: v.half().float().contiguous().clone() for k, v in state.items()}, folder / f"{name}.safetensors")
        del state
    # Se escribe al final: su presencia indica que la conversión se completó.
    shutil.copyfile(source["calibration.json"], folder / "calibration.json")
    print(f"✓ {folder.name} listo")


SYNCNET = ("https://www.robots.ox.ac.uk/~vgg/software/lipsync/data/syncnet_v2.model",
           "961e8696f888fce4f3f3a6c3d5b3267cf5b343100b238e79b2659bff2c605442")


def fetch_lips():
    """Detector de labios y voz: SyncNet, de la web de sus autores, a safetensors."""
    import io

    import torch
    from safetensors.torch import save_file

    target = MODELS / "Detector_De_Labios_Y_Voz.safetensors"
    if target.exists():
        print(f"✓ {target.name} ya existe")
        return
    print(f"Descargando {target.name} (~55 MB)…")
    with urllib.request.urlopen(SYNCNET[0], timeout=120) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != SYNCNET[1]:
        raise RuntimeError("los pesos de SyncNet no son los auditados")
    state = torch.load(io.BytesIO(data), map_location="cpu", weights_only=True)
    tmp = target.with_suffix(".download")
    save_file({k: v.contiguous().clone() for k, v in state.items()}, tmp)
    tmp.replace(target)
    print(f"✓ {target.name} listo")


FETCHERS = {
    "face_forgery": lambda: fetch_face("yermandy/GenD_PE_L", "model.safetensors", "Detector_De_Rostro_Manipulado.safetensors"),
    "face_synthesis": lambda: fetch_face("yermandy/TwinD", "TwinD.safetensors", "Detector_De_Rostro_Sintetico.safetensors"),
    "temporal_trace": fetch_temporal,
    "lip_sync": fetch_lips,
    "scene_generated": fetch_scene,
}


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Descarga los pesos de los detectores.")
    parser.add_argument("detectores", nargs="*", help=f"por defecto, todos: {', '.join(FETCHERS)}")
    chosen = parser.parse_args().detectores or list(FETCHERS)
    if set(chosen) - set(FETCHERS):
        parser.error(f"detectores desconocidos: {', '.join(sorted(set(chosen) - set(FETCHERS)))}")
    if not MODELS.is_dir():
        sys.exit(f"No existe {MODELS}; ejecuta desde el repositorio clonado.")
    for key in chosen:
        try:
            FETCHERS[key]()
        except Exception:
            if key == "face_synthesis":
                print("✗ El detector de rostro sintético (TwinD) pide cuenta: acepta sus condiciones en\n"
                      "  https://huggingface.co/yermandy/TwinD y define HF_TOKEN (en la VM, el archivo .secrets/hf_token).")
            raise
    print("\nPesos listos: " + ", ".join(chosen))
