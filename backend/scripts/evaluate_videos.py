"""Evalúa CertiFace sobre videos etiquetados y ajusta la fusión de detectores.

Uso, desde backend/ y con el entorno virtual activado:

    python scripts/fetch_models.py --evaluacion        # una vez: descarga los detectores
    python -m scripts.evaluate_videos --data RUTA      # RUTA contiene Real/ y Fake/
    python -m scripts.evaluate_videos --data RUTA --limite 2     # prueba rápida, 2 por clase
    python -m scripts.evaluate_videos --data RUTA --detectores video_generated,face_forgery

Usa la GPU si hay. Es reanudable: cada video se guarda al terminar y, si se corta,
la misma orden sigue donde quedó. Si más adelante se descarga otro detector, solo
se mide ese. Con poca memoria, pásalos por tandas con --detectores y termina con
la orden sin él. Resultado en --out (por defecto, resultados_eval/):

    senales.jsonl     lecturas crudas de cada detector (sin imágenes)
    resumen.json, predicciones.csv, fusion.json      ver scripts/fit_fusion.py
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.fusion import DETECTORS  # noqa: E402
from scripts import fit_fusion  # noqa: E402

SUFFIXES = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v"}


def find_videos(data: Path, limit: int | None):
    folders = {p.name.lower(): p for p in data.iterdir() if p.is_dir()}
    if not {"real", "fake"} <= set(folders):
        raise SystemExit(f"Se requieren las carpetas Real y Fake dentro de {data}")
    videos = []
    for label in ("Real", "Fake"):
        found = sorted(p for p in folders[label.lower()].rglob("*") if p.is_file() and p.suffix.lower() in SUFFIXES)
        videos += [(label, p) for p in found[:limit]]
    return videos


def measure_video(path: Path, detectors) -> dict:
    from app.preprocessing import extract_clip, extract_frames
    from app.temporal_trace_model import CLIP
    from app.video_analysis import measure

    data = path.read_bytes()
    frames = extract_frames(data)
    if not frames:
        raise ValueError("Video sin fotogramas decodificables")
    clip = extract_clip(data, CLIP) if "temporal_trace" in detectors else None
    measured = measure(frames, clip, detectors)
    if measured["failed"]:
        # Guardarlo como "sin señal" falsearía el ajuste y no se volvería a medir.
        raise RuntimeError(f"fallaron detectores (¿memoria?): {measured['failed']}")
    return {
        "sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data),
        "width": frames[0][0].width, "height": frames[0][0].height, "last_second": frames[-1][1],
        "frames": len(frames), "faces": [{k: f[k] for k in ("index", "side", "fraction")} for f in measured["faces"]],
        "readings": {k: [round(float(v), 5) for v in values] for k, values in measured["readings"].items()},
        "indices": measured["indices"], "seconds": measured["seconds"],
    }


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--data", required=True, type=Path, help="carpeta con las subcarpetas Real y Fake")
    parser.add_argument("--out", default="resultados_eval", type=Path)
    parser.add_argument("--detectores", help=f"separados por comas; por defecto, todos los descargados ({', '.join(DETECTORS)})")
    parser.add_argument("--precision", type=float, default=0.9, help="precisión mínima para dictaminar (por defecto, 0.9)")
    parser.add_argument("--limite", type=int, help="videos por clase, para una prueba")
    args = parser.parse_args()

    from app.video_analysis import available_detectors

    available = available_detectors()
    wanted = tuple(args.detectores.split(",")) if args.detectores else available
    if set(wanted) - set(available):
        parser.error(f"No reconocidos o sin descargar: {sorted(set(wanted) - set(available))}. "
                     "Ejecuta: python scripts/fetch_models.py --evaluacion")
    missing = [k for k in DETECTORS if k not in wanted]
    print("Detectores: " + ", ".join(wanted) + (f"  (sin medir: {', '.join(missing)})" if missing else ""), flush=True)

    videos = find_videos(args.data.resolve(), args.limite)
    args.out.mkdir(parents=True, exist_ok=True)
    store = args.out / "senales.jsonl"
    # De un video ya medido solo se pasan los detectores que le falten.
    done = {r["file"]: r for r in fit_fusion.load_rows(store)} if store.is_file() else {}
    failed = 0
    with store.open("a", encoding="utf-8", newline="\n") as stream:
        for number, (label, path) in enumerate(videos, 1):
            name = path.relative_to(args.data.resolve()).as_posix()
            before = done.get(name, {"readings": {}, "indices": {}, "seconds": {}})
            pending = [key for key in wanted if key not in before["readings"]]
            if not pending:
                continue
            started, row = time.perf_counter(), {"file": name, "label": label}
            try:
                row |= {"ok": True, **measure_video(path, pending)}
                if name in done and row["sha256"] != before["sha256"]:
                    raise ValueError("el archivo cambió desde la medición anterior; usa otra carpeta --out")
                for part in ("readings", "indices", "seconds"):
                    row[part] = before[part] | row[part]
            except Exception as error:
                failed += 1
                row |= {"ok": False, "error": f"{type(error).__name__}: {error}"}
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
            stream.flush()
            print(f"[{number}/{len(videos)}] {name} · {time.perf_counter() - started:.0f} s"
                  + (f" · ERROR {row['error']}" if not row["ok"] else ""), flush=True)
    if failed:
        print(f"{failed} videos con error: no entran en el ajuste.")
    if args.limite and args.limite < 2 * fit_fusion.FOLDS:
        print(f"\nPrueba terminada: las lecturas están en {store.resolve()}. El ajuste necesita más videos (quita --limite).")
        return
    print(json.dumps(fit_fusion.run(store, wanted, args.precision), indent=2, ensure_ascii=False))
    print(f"\nListo. Resultados en {args.out.resolve()}")


if __name__ == "__main__":
    main()
