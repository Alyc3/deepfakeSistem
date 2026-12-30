"""Prueba completa de las mejoras: TwinD oficial, más momentos del video y labios con voz.

Se ejecuta en el equipo con GPU, desde backend/ y con el entorno virtual activado:

    git clone https://github.com/yermandy/TwinD.git twind_oficial
    git -C twind_oficial checkout c9aac5c3af37aac27a07cb69389cba20d68698ba
    pip install -r requirements.txt imageio tqdm
    python scripts/fetch_models.py
    python -m scripts.experimento_deteccion --data RUTA --limite 1      # prueba rápida
    python -m scripts.experimento_deteccion --data RUTA

RUTA contiene Real/, Fake/ y manifiesto.csv. Es reanudable: la misma orden sigue donde quedó.

Va primero lo que hace falta para recalibrar la fusión:

1. `labios`: compara la boca con la voz (detector de labios y voz, SyncNet).
2. `temporal`: lee 4 momentos por video con el detector temporal y guarda sus señales internas.
3. `peav`: guarda lo que ve y oye PE-AV (Meta, CVPR 2026) en el mismo tramo que `labios`, para
   decidir después si lo mejora. Descarga el modelo la primera vez.
4. `oficial`: pasa cada video por el programa oficial de TwinD y cambia una pieza cada vez
   (el modelo, el localizador de rostros, el lector de video) para ver cuál baja el resultado.
5. `originales`: repite la medida oficial con los archivos originales, antes de recodificarlos.
   Descarga cada uno (~4 GB en total), lo mide y lo borra.

Deja en --out (por defecto, resultados_eval_experimento/) los .jsonl y las carpetas vectores*/.
"""
from __future__ import annotations

import argparse
import csv
import gc
import json
import platform
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import numpy as np

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

FRAMES = 32             # los del artículo
BATCH = 8               # recortes por tanda en el programa oficial, para que quepa en 6 GB
REAL_ORIGINALS = 40     # auténticos cuyo original se descarga (pesan ~60 MB cada uno)
PARTS = ("labios", "temporal", "peav", "oficial", "originales")
PEAV = "facebook/pe-av-small"   # Apache 2.0
VARIANTS = {
    "oficial": "programa oficial completo",
    "modelo_nuestro": "… con nuestro modelo",
    "rostro_nuestro": "… y con nuestro localizador de rostros",
    "lector_nuestro": "programa oficial con nuestro lector de video",
}


# Puntuaciones que publican los autores para los recortes de example/ (README de TwinD).
PUBLISHED = {
    "fake/CDFv2--id0_id1_0001": 0.68919,
    "fake/CDFv2--id10_id11_0001": 0.96754,
    "fake/DF26--LTX_2.3_distilled_i2v--1wtzVjN_D84_4_0to241": 0.50318,
    "fake/DF26--Wan_2.2_14b_i2v--0_97fDSpUnw_2_0to270": 0.75523,
    "real/CDFv2--id0_0001": 0.50796,
    "real/CDFv2--id10_0001": 0.73234,
    "real/DF26--0_97fDSpUnw_2_0to270": 0.14141,
    "real/DF26--1wtzVjN_D84_4_0to241": 0.29698,
}


class Official:
    """El programa oficial de TwinD, con los pesos que ya descargó fetch_models.py."""

    def __init__(self, folder: Path):
        if not (folder / "detector.py").is_file():
            raise SystemExit(f"No está el programa oficial en {folder}. Clónalo como indica la cabecera de este archivo.")
        sys.path.append(str(folder.resolve()))
        import torch
        from detector import align_face, largest_face, video_frames
        from huggingface_hub import hf_hub_download
        from model import load_twind
        from scrfd import SCRFD

        from app.face_forgery_model import WEIGHTS
        from scripts.fetch_models import REVISIONS

        self.torch, self.align_face, self.largest_face, self.video_frames = torch, align_face, largest_face, video_frames
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        self.model = load_twind(str(WEIGHTS["face_synthesis"]), self.device, compile=False)
        self.prepare = self.model.preprocessing()
        self.faces = SCRFD(hf_hub_download("yermandy/TwinD", "scrfd_10g.pth", revision=REVISIONS["yermandy/TwinD"]))

    def crops(self, path: Path):
        """{fotograma: (fotograma BGR, 5 puntos, recorte BGR)} como lo hace su detector.py."""
        out = {}
        for frame, index in self.video_frames(str(path), FRAMES):
            points = self.largest_face(self.faces, frame, 0)
            if points is not None:
                out[int(index)] = frame, points, self.align_face(frame, points)
        return out

    def scores(self, crops: dict) -> dict:
        """{fotograma: logit(manipulado) − logit(auténtico)}, con la precisión que usa su test.py."""
        from PIL import Image

        if not crops:
            return {}
        values, images = [], list(crops.values())
        for start in range(0, len(images), BATCH):
            batch = self.torch.stack([self.prepare(Image.fromarray(c[:, :, ::-1])) for c in images[start:start + BATCH]]).to(self.device)
            with self.torch.inference_mode(), self.torch.autocast(self.device, dtype=self.torch.bfloat16, enabled=self.device == "cuda"):
                logits = self.model(batch).float()
            values += (logits[:, 1] - logits[:, 0]).tolist()
        return dict(zip(crops, values))


def fake_probability(scores) -> float:
    """Puntuación de un video en TwinD: media de la probabilidad de manipulado de sus fotogramas."""
    return float(np.mean(1 / (1 + np.exp(-np.array(list(scores), float)))))


def check_example(folder: Path, official: Official) -> dict:
    """Compara el programa oficial y nuestra versión con las puntuaciones publicadas."""
    from PIL import Image

    from app import face_forgery_model as ours

    result = {}
    for name, published in PUBLISHED.items():
        images = [Image.open(path).convert("RGB") for path in sorted((folder / "example" / name).glob("*.png"))]
        if images:
            theirs = official.scores({i: np.asarray(image)[:, :, ::-1] for i, image in enumerate(images)})
            result[name] = {"publicado": published, "oficial": round(fake_probability(theirs.values()), 5),
                            "nuestro": round(fake_probability(ours.score(image, "face_synthesis")[0] for image in images), 5)}
    if not result:
        raise SystemExit(f"Faltan los recortes de ejemplo en {folder / 'example'}: clona el repositorio completo.")
    for column in ("oficial", "nuestro"):
        gap = max(abs(r[column] - r["publicado"]) for r in result.values())
        print(f"Ejemplos de los autores, modelo {column}: diferencia máxima {gap:.3f} ({'correcto' if gap < 0.05 else 'NO COINCIDE'})", flush=True)
        if column == "oficial" and gap >= 0.05:
            raise SystemExit("El programa oficial no reproduce las puntuaciones publicadas: los pesos o las versiones no son los suyos.")
    return result


def measure_official(path: Path, official: Official) -> dict:
    import cv2
    from PIL import Image

    from app import face_forgery_model as ours
    from app.preprocessing import _opened_video, _read_at, largest_face

    def rgb(image):
        return Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))

    found = official.crops(path)
    crops = {i: crop for i, (_, _, crop) in found.items()}
    result = {"oficial": official.scores(crops),
              "modelo_nuestro": {i: ours.score(rgb(crop), "face_synthesis")[0] for i, crop in crops.items()},
              "rostro_nuestro": {}}
    for i, (frame, _, _) in found.items():
        image = rgb(frame)
        located = largest_face(image)
        aligned = located and ours.align(image, located[1])
        if aligned:
            result["rostro_nuestro"][i] = ours.score(aligned[0], "face_synthesis")[0]
    with _opened_video(path.read_bytes()) as cap:
        read, _ = _read_at(cap, found)
    result["lector_nuestro"] = official.scores({i: official.align_face(read[i], points) for i, (_, points, _) in found.items() if i in read})
    return {"scores": {name: {str(i): round(v, 4) for i, v in values.items()} for name, values in result.items()},
            "side": int(np.median([c.shape[0] for c in crops.values()])) if crops else None}


def measure_original(url: str, official: Official) -> dict:
    with tempfile.TemporaryDirectory(prefix="certiface_") as folder:
        path = Path(folder) / "original.mp4"
        with urllib.request.urlopen(url, timeout=120) as response, path.open("wb") as target:
            while chunk := response.read(1 << 20):
                target.write(chunk)
        crops = {i: crop for i, (_, _, crop) in official.crops(path).items()}
        return {"scores": {"original": {str(i): round(v, 4) for i, v in official.scores(crops).items()}},
                "side": int(np.median([c.shape[0] for c in crops.values()])) if crops else None, "bytes": path.stat().st_size}


def measure_temporal(path: Path, vectors: Path) -> dict:
    """Puntuación de cada momento, y lo que entra en cada cabeza del detector (para corregir su lectura)."""
    from app import temporal_trace_model as temporal
    from app.preprocessing import read_video

    artifact, semantic, _, _ = temporal.load()
    seen, outputs = {}, {}

    def keep(name):
        def hook(_module, inputs, output):
            seen.setdefault(name, []).append(inputs[0].detach().float().reshape(-1, inputs[0].shape[-1]).mean(0).cpu().numpy())
            outputs.setdefault(name, []).append(output.detach().float().reshape(-1, output.shape[-1]).mean(0).cpu().tolist())
        return hook

    hooks = [module.register_forward_hook(keep(name)) for name, module in
             (("generic", artifact.head), ("trace", artifact.head_b), ("content", semantic.head))]
    try:
        _, moments = read_video(path.read_bytes())
        scores = [temporal.score(images) for images, _ in moments]
    finally:
        for hook in hooks:
            hook.remove()
    if not scores:
        raise ValueError("video sin fotogramas decodificables")
    vectors.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(vectors, **{name: np.stack(values).astype(np.float16) for name, values in seen.items()})
    return {"scores": [round(v, 5) for v in scores], "seconds": [s for _, s in moments],
            "heads": {name: [[round(v, 5) for v in row] for row in rows] for name, rows in outputs.items()}}


def measure_lips(path: Path) -> dict:
    from app import lip_sync_model as lips

    result = lips.analyze(path.read_bytes(), only_voiced=False)
    return {"scores": [v for v in (lips.mismatch(result),) if v is not None], **result}


class Perception:
    """PE-AV: codificador de imagen y sonido. Aquí no dictamina; solo se guardan sus vectores."""

    def __init__(self):
        import torch
        from transformers import PeAudioVideoConfig, PeAudioVideoModel, PeAudioVideoProcessor

        self.torch = torch
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        self.dtype = torch.bfloat16 if self.device == "cuda" else torch.float32
        config = PeAudioVideoConfig.from_pretrained(PEAV)
        vision = config.audio_video_config.video_config.vision_config
        # El modelo guarda el tamaño de su salida como num_classes (1024), pero transformers lee
        # num_labels y, si no está, supone 2: los pesos no encajan y la carga falla.
        vision.num_labels = vision.num_classes
        model = PeAudioVideoModel.from_pretrained(PEAV, config=config, dtype=self.dtype)
        for part in (model, model.audio_model, model.video_model):   # el codificador de texto no se usa
            part.text_model = None
        self.model = model.to(self.device).eval()
        self.processor = PeAudioVideoProcessor.from_pretrained(PEAV)

    def encode(self, faces: np.ndarray, sound: np.ndarray) -> dict:
        """faces: RGB uint8 [T, alto, ancho, 3] a 25 por segundo; sound: int16 a 48 kHz del mismo tramo."""
        torch, model = self.torch, self.model
        audio = self.processor.feature_extractor(sound.astype(np.float32) / 32768, sampling_rate=48_000, return_tensors="pt")
        video = self.processor.video_processor([torch.from_numpy(faces).permute(0, 3, 1, 2)], do_sample_frames=False, return_tensors="pt")
        with torch.inference_mode():
            out = model.audio_video_encoder(input_values=audio["input_values"].to(self.device, self.dtype),
                                            pixel_values_videos=video["pixel_values_videos"].to(self.device, self.dtype))
            heard, seen = out.audio_model_output, out.video_model_output
            vectors = {"audio": model.audio_model.audio_head(heard.pooler_output), "video": model.video_model.video_head(seen.pooler_output),
                       "both": model.audio_video_head(out.pooler_output)}
            a = torch.nn.functional.normalize(model.audio_model.audio_head(heard.last_hidden_state)[0].float(), dim=-1)
            v = torch.nn.functional.normalize(model.video_model.video_head(seen.last_hidden_state)[0].float(), dim=-1)
            count = min(len(a), len(v))
            similar = a[:count] @ v[:count].T
            curve = [float(similar.diagonal(shift).mean()) for shift in range(-15, 16)]
        return {"curve": curve, **{k: x[0].float().cpu().numpy() for k, x in vectors.items()}}


def measure_perception(path: Path, perception: Perception, vectors: Path) -> dict:
    from app import lip_sync_model as lips

    data = path.read_bytes()
    track = lips.read_track(data)
    if track is None:
        return {"reason": "sin audio"}
    frames = lips.read_window(data, track.start)
    faces = lips.crop_mouths(frames)
    if faces is None:
        return {"reason": "sin rostro"}
    start = track.start * 48_000 // lips.FPS
    sound = lips.read_audio(data, 48_000)[start:start + len(frames) * 48_000 // lips.FPS]
    found = perception.encode(faces[..., ::-1].copy(), sound)
    vectors.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(vectors, **{k: found[k].astype(np.float16) for k in ("audio", "video", "both")})
    return {"curve": [round(v, 5) for v in found["curve"]], "voiced": round(track.voiced, 4)}


def release_memory() -> None:
    """Suelta los modelos de la parte anterior: sin sitio en la GPU, los siguientes irían a la CPU."""
    import torch

    from app import face_forgery_model, lip_sync_model, temporal_trace_model

    for module in (face_forgery_model, temporal_trace_model, lip_sync_model):
        module.load.cache_clear()
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def announce(name: str, device) -> None:
    """Avisa si hay GPU y aun así el modelo quedó en la CPU, que es mucho más lenta."""
    import torch

    slow = torch.cuda.is_available() and torch.device(device).type == "cpu"
    print(f"{name}: {device}" + (" · AVISO: no cabe en la GPU y tardará mucho más. Cierra otros programas y repite la orden." if slow else ""), flush=True)


def load_done(store: Path) -> dict:
    rows = [json.loads(line) for line in store.read_text(encoding="utf-8").splitlines() if line.strip()] if store.is_file() else []
    return {row["file"]: row for row in rows if "error" not in row}


def pending(part: str, manifest: list[dict], limit: int | None):
    rows = manifest
    if part == "originales":
        new = [r for r in manifest if r["grupo"] == "nuevos" and r["url_original"]]
        rows = [r for r in new if r["clase"] == "Fake"] + [r for r in new if r["clase"] == "Real"][:REAL_ORIGINALS]
    if limit:
        taken, chosen = {}, []
        for r in rows:
            key = r["clase"], r["generador"] or r["grupo"]
            taken[key] = taken.get(key, 0) + 1
            if taken[key] <= limit:
                chosen.append(r)
        rows = chosen
    return rows


def report(out: Path, manifest: list[dict]) -> None:
    from scripts.fit_fusion import auc

    info = {r["archivo"]: r for r in manifest}
    kinds = sorted({r["generador"] for r in manifest if r["generador"]})
    columns = {}
    for name, store in (*((v, "oficial") for v in VARIANTS), ("original", "originales")):
        columns[name] = {f: fake_probability(r["scores"][name].values())
                         for f, r in load_done(out / f"{store}.jsonl").items() if r["scores"].get(name)}
    columns["temporal, 1 momento"] = {f: r["scores"][0] for f, r in load_done(out / "temporal.jsonl").items()}
    columns["temporal, 4 momentos"] = {f: float(np.mean(r["scores"])) for f, r in load_done(out / "temporal.jsonl").items()}
    columns["labios y voz"] = {f: r["scores"][0] for f, r in load_done(out / "labios.jsonl").items() if r["scores"]}

    def cell(values, fakes, reals):
        chosen = [(v, int(info[f]["clase"] == "Fake")) for f, v in values.items() if f in info and (fakes(info[f]) or reals(info[f]))]
        result = auc(np.array([v for v, _ in chosen], float), np.array([y for _, y in chosen], int)) if chosen else None
        return "   —" if result is None else f"{result:.2f}"

    print("\nAUC (0,5 = azar, 1 = perfecto) frente a los auténticos del mismo origen")
    print(f"{'':44s}" + "".join(f"{k[:14]:>16s}" for k in (*kinds, "catálogo")))
    for name, values in columns.items():
        cells = [cell(values, lambda r, k=k: r["generador"] == k, lambda r: r["clase"] == "Real" and r["grupo"] == "nuevos") for k in kinds]
        cells.append(cell(values, lambda r: r["clase"] == "Fake" and r["grupo"] == "catalogo", lambda r: r["clase"] == "Real" and r["grupo"] == "catalogo"))
        label = VARIANTS.get(name) or {"original": "programa oficial con los archivos originales"}.get(name, name)
        print(f"{label:44s}" + "".join(f"{c:>16s}" for c in cells))


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--data", required=True, type=Path, help="carpeta con Real, Fake y manifiesto.csv")
    parser.add_argument("--oficial", default="twind_oficial", type=Path, help="carpeta del programa oficial de TwinD")
    parser.add_argument("--out", default="resultados_eval_experimento", type=Path)
    parser.add_argument("--partes", default=",".join(PARTS), help=f"separadas por comas; por defecto, {','.join(PARTS)}")
    parser.add_argument("--limite", type=int, help="videos por generador, para una prueba")
    args = parser.parse_args()
    parts = args.partes.split(",")
    if set(parts) - set(PARTS):
        parser.error(f"partes desconocidas: {', '.join(sorted(set(parts) - set(PARTS)))}")
    source = args.data / "manifiesto.csv"
    if not source.is_file():
        parser.error(f"falta {source}: cópialo junto a las carpetas Real y Fake")
    with source.open(encoding="utf-8-sig", newline="") as stream:
        manifest = list(csv.DictReader(stream))

    import torch

    args.out.mkdir(parents=True, exist_ok=True)
    gpu = torch.cuda.get_device_properties(0) if torch.cuda.is_available() else None
    machine = {"gpu": gpu and gpu.name, "gpu_gb": gpu and round(gpu.total_memory / 2**30, 1), "torch": torch.__version__,
               "python": platform.python_version(), "sistema": platform.platform()}
    (args.out / "equipo.json").write_text(json.dumps(machine, indent=2, ensure_ascii=False), encoding="utf-8")
    print("Equipo:", machine, flush=True)

    from app import face_forgery_model, lip_sync_model, temporal_trace_model

    official, perception, failed = None, None, 0
    for part in parts:
        store = args.out / f"{part}.jsonl"
        done = load_done(store)
        todo = [r for r in pending(part, manifest, args.limite) if r["archivo"] not in done]
        print(f"\n[{part}] {len(todo)} videos por medir", flush=True)
        if todo and part in ("temporal", "labios", "peav"):
            official = perception = None
            release_memory()
            if part == "temporal":
                announce("Detector temporal", temporal_trace_model.load()[-1])
            elif part == "labios":
                announce("Detector de labios y voz", lip_sync_model.load()[-1])
            else:
                try:
                    perception = Perception()
                except Exception as error:   # una parte opcional no debe echar a perder las demás
                    failed += 1
                    print(f"PE-AV no se pudo cargar y se omite: {type(error).__name__}: {error}", flush=True)
                    continue
                announce("PE-AV", perception.device)
        elif todo and official is None:
            perception = None
            release_memory()
            # El nuestro va primero: solo usa la GPU si al cargarlo la encuentra desocupada.
            announce("Nuestra versión de TwinD", face_forgery_model.load("face_synthesis")[1])
            official = Official(args.oficial)
            announce("Programa oficial de TwinD", official.device)
            example = check_example(args.oficial, official)
            (args.out / "ejemplo.json").write_text(json.dumps(example, indent=2, ensure_ascii=False), encoding="utf-8")
        with store.open("a", encoding="utf-8", newline="\n") as stream:
            for number, r in enumerate(todo, 1):
                started, row = time.perf_counter(), {"file": r["archivo"]}
                try:
                    if part == "oficial":
                        row |= measure_official(args.data / r["archivo"], official)
                    elif part == "originales":
                        row |= measure_original(r["url_original"], official)
                    elif part == "temporal":
                        row |= measure_temporal(args.data / r["archivo"], args.out / "vectores" / f"{Path(r['archivo']).stem}.npz")
                    elif part == "labios":
                        row |= measure_lips(args.data / r["archivo"])
                    else:
                        row |= measure_perception(args.data / r["archivo"], perception, args.out / "vectores_peav" / f"{Path(r['archivo']).stem}.npz")
                except Exception as error:
                    failed += 1
                    row["error"] = f"{type(error).__name__}: {error}"
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
                stream.flush()
                print(f"[{part} {number}/{len(todo)}] {r['archivo']} · {time.perf_counter() - started:.0f} s"
                      + (f" · ERROR {row['error']}" if "error" in row else ""), flush=True)
    report(args.out, manifest)
    if failed:
        print(f"\nMediciones con error: {failed}. Repite la misma orden para reintentarlas.")
    print(f"\nListo. Resultados en {args.out.resolve()}")


if __name__ == "__main__":
    main()
