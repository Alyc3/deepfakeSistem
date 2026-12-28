"""Descarga y prepara los pesos grandes que no se versionan en git.

GitHub limita los archivos a 100 MB, así que los tres pesos de terceros
(re-descargables de sus fuentes oficiales) quedan fuera del repositorio y
este script los reconstruye con exactamente las mismas transformaciones que
se aplicaron al incorporarlos (ver backend/models/README.md, sección
"Enlaces De Origen").

Uso, desde backend/ y con el venv activado:

    python scripts/fetch_models.py

Es idempotente: lo que ya existe no se vuelve a descargar.

Los detectores de la fusión calibrada (app/fusion.py) se descargan solo si
models/fusion.json los usa, o todos con:

    python scripts/fetch_models.py --evaluacion

El detector de rostro sintético (TwinD) es opcional: hay que aceptar antes sus
condiciones, con cuenta, en https://huggingface.co/yermandy/TwinD y ejecutar
`hf auth login` (o definir HF_TOKEN). Los demás no piden cuenta.
"""

import argparse
import hashlib
import json
import shutil
import sys
import urllib.request
from pathlib import Path

MODELS = Path(__file__).resolve().parent.parent / "models"

FACESWAP_URL = (
    "https://github.com/selimsef/dfdc_deepfake_challenge/releases/download/0.0.1/"
    "final_888_DeepFakeClassifier_tf_efficientnet_b7_ns_0_40"
)


def fetch_faceswap():
    """Detector De Face Swap: checkpoint del ganador de DFDC → solo-tensores."""
    target = MODELS / "Detector_De_Face_Swap.pth"
    if target.exists():
        print(f"✓ {target.name} ya existe")
        return

    import torch

    tmp = target.with_suffix(".download")
    print(f"Descargando {target.name} (~267 MB)…")
    urllib.request.urlretrieve(FACESWAP_URL, tmp)

    # El checkpoint de 2020 trae metadatos numpy que el modo seguro de
    # torch.load rechaza; se confía en la fuente (release oficial, MIT) solo
    # para esta conversión única y se guarda un archivo de solo-tensores.
    ckpt = torch.load(tmp, map_location="cpu", weights_only=False)
    state = {k.removeprefix("module."): v for k, v in ckpt["state_dict"].items()}
    assert all(isinstance(v, torch.Tensor) for v in state.values())
    torch.save(state, target)
    tmp.unlink()
    print(f"✓ {target.name} convertido a solo-tensores")


def fetch_diffusion():
    """Detector De Difusión Facial: safetensors desde Hugging Face."""
    target = MODELS / "Detector_De_Difusion_Facial" / "model.safetensors"
    if target.exists():
        print(f"✓ {target.name} ya existe")
        return

    from huggingface_hub import hf_hub_download

    print("Descargando Detector De Difusión Facial (~355 MB)…")
    hf_hub_download(
        "prithivMLmods/deepfake-detector-model-v1",
        "model.safetensors",
        local_dir=target.parent,
    )
    print(f"✓ {target.name} descargado")


def fetch_scene():
    """Sonda De Escena Generada: checkpoint de Bombek1 → solo-tensores."""
    target = MODELS / "Sonda_De_Escena_Generada" / "weights.pth"
    if target.exists():
        print(f"✓ {target.name} ya existe")
        return

    import torch
    from huggingface_hub import hf_hub_download

    print("Descargando Sonda De Escena Generada (~2.1 GB)…")
    src = hf_hub_download(
        "Bombek1/ai-image-detector-siglip-dinov2", "pytorch_model.pt"
    )
    ckpt = torch.load(src, map_location="cpu", weights_only=False)
    state = ckpt["model_state_dict"]
    assert all(isinstance(v, torch.Tensor) for v in state.values())
    torch.save(state, target)
    print(f"✓ {target.name} convertido a solo-tensores")


WAVEREP_URL = "https://www.grip.unina.it/download/prog/WaveRep_SynthVideoDet/weights_dinov2_G4.ckpt"
WAVEREP_SHA256 = "50d639049d928986ba7d69861a4fe4f3e7afbba1843e3e089cdf6b4748f53d5b"


def fetch_video_generated():
    """Detector De Video Generado: WaveRep, del servidor de GRIP-UNINA."""
    target = MODELS / "Detector_De_Video_Generado.pth"
    if target.exists():
        print(f"✓ {target.name} ya existe")
        return

    tmp = target.with_suffix(".download")
    print(f"Descargando {target.name} (~346 MB)…")
    urllib.request.urlretrieve(WAVEREP_URL, tmp)
    digest = hashlib.sha256(tmp.read_bytes()).hexdigest()
    if digest != WAVEREP_SHA256:
        tmp.unlink()
        raise RuntimeError(f"{target.name}: la huella no coincide con la del archivo auditado ({digest})")
    tmp.replace(target)
    print(f"✓ {target.name} descargado y verificado")


# Revisiones auditadas: si los autores cambian sus pesos, aquí no cambia nada.
REVISIONS = {
    "yermandy/GenD_PE_L": "4fd5a38cf071af2640d314110826ed5cd25cab88",
    "yermandy/TwinD": "e9557c68533b6ec2388973e7f5eba456536892bb",
    "Jack97/CaDet": "e6a58309380b2fa2a3572a535fd63202157a1210",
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


FUSION_FETCHERS = {
    "video_generated": fetch_video_generated,
    "face_forgery": lambda: fetch_face("yermandy/GenD_PE_L", "model.safetensors", "Detector_De_Rostro_Manipulado.safetensors"),
    "face_synthesis": lambda: fetch_face("yermandy/TwinD", "TwinD.safetensors", "Detector_De_Rostro_Sintetico.safetensors"),
    "temporal_trace": fetch_temporal,
}


def fused_detectors() -> set[str]:
    """Detectores con peso en el ajuste vigente (vacío si aún no se ha calibrado)."""
    path = MODELS / "fusion.json"
    if not path.is_file():
        return set()
    return {k for k, v in json.loads(path.read_text(encoding="utf-8"))["detectors"].items() if v["weight"] > 0}


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Descarga los pesos de los modelos.")
    parser.add_argument("--evaluacion", action="store_true", help="incluye todos los detectores candidatos a la fusión")
    evaluating = parser.parse_args().evaluacion
    if not MODELS.is_dir():
        sys.exit(f"No existe {MODELS}; ejecuta desde el repositorio clonado.")
    fetch_faceswap()
    fetch_diffusion()
    fetch_scene()
    required = fused_detectors()
    for key, fetch in FUSION_FETCHERS.items():
        if key not in required and not evaluating:
            continue
        try:
            fetch()
        except Exception as error:
            # Solo el de acceso con cuenta puede faltar, y solo mientras el ajuste no lo use.
            if key != "face_synthesis" or key in required:
                if key == "face_synthesis":
                    print("✗ models/fusion.json usa el Detector De Rostro Sintético (TwinD), que pide cuenta: acepta sus condiciones en\n"
                          "  https://huggingface.co/yermandy/TwinD y define HF_TOKEN (en la VM, el archivo .secrets/hf_token).")
                raise
            print(f"⚠ Detector De Rostro Sintético omitido (es opcional): {type(error).__name__}: {str(error)[:300]}\n"
                  "  Para incluirlo, acepta las condiciones de TwinD y ejecuta `hf auth login` (ver la cabecera de este script).")
    print("\nTodos los modelos listos.")
