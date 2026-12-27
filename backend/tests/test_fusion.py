"""Fusión de detectores y su ajuste: sin modelos, red ni BD."""
import csv
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from app.fusion import CAVEAT_INCONCLUSIVE, CAVEAT_NO_FACE, Fusion, load, video_signals
from scripts import fit_fusion as F


def fitted(**weights):
    return Fusion({"intercept": 0.0, "real_below": 0.3, "fake_above": 0.7,
                   "detectors": {k: {"mean": 0.0, "std": 1.0, "weight": w, "slope": 1.0, "offset": 0.0} for k, w in weights.items()}})


class FusionTests(unittest.TestCase):
    def test_signals_follow_each_detector_scale(self):
        signals = video_signals({"video_generated": [2.0, 4.0], "face_forgery": [], "scene_generated": [0.5, 0.5],
                                 "faceswap_dfdc": [0.9, 0.1, 0.9]})
        self.assertEqual(signals["video_generated"], 3.0)
        self.assertIsNone(signals["face_forgery"])                 # sin rostro: ausente, no cero
        self.assertAlmostEqual(signals["scene_generated"], 0.0)
        self.assertLess(signals["faceswap_dfdc"], -2)              # picos sueltos no se sostienen
        self.assertNotIn("temporal_trace", signals)

    def test_verdict_uses_both_thresholds(self):
        fusion = fitted(video_generated=1.0)
        self.assertEqual(fusion.verdict({"video_generated": 3.0})[0], "Fake")
        label, confidence, note = fusion.verdict({"video_generated": -3.0})
        self.assertEqual((label, note), ("Real", None))
        self.assertGreater(confidence, 90)
        self.assertEqual(fusion.verdict({"video_generated": 0.0}), ("Suspect", 50.0, CAVEAT_INCONCLUSIVE))

    def test_missing_reading_is_neutral_and_disclosed(self):
        fusion = fitted(video_generated=1.0, face_forgery=1.0)
        self.assertEqual(fusion.probability({"video_generated": 1.0, "face_forgery": None}),
                         fusion.probability({"video_generated": 1.0, "face_forgery": 0.0}))
        self.assertEqual(fusion.verdict({"video_generated": -3.0, "face_forgery": None})[2], CAVEAT_NO_FACE)
        self.assertEqual(fusion.verdict({"video_generated": None, "face_forgery": None})[0], "Suspect")

    def test_weightless_detectors_do_not_run_and_bad_files_are_rejected(self):
        self.assertEqual(fitted(video_generated=1.0, scene_generated=0.0).detectors, ("video_generated",))
        with self.assertRaises(ValueError):
            fitted(inventado=1.0)
        with self.assertRaises(ValueError):
            fitted(video_generated=0.0)
        self.assertIsNone(load(Path("no-existe.json")))


class FitTests(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(1)
        self.y = np.r_[np.zeros(40, int), np.ones(75, int)]

    def write(self, folder, separation, inverted=0.0):
        path = Path(folder) / "senales.jsonl"
        with path.open("w", encoding="utf-8") as stream:
            stream.write(json.dumps({"file": "roto.mp4", "label": "Fake", "ok": False}) + "\n")
            for i, label in enumerate(self.y):
                readings = {"video_generated": [float(self.rng.normal(separation * label, 1))],
                            "face_forgery": [] if i % 9 == 0 else [float(self.rng.normal(separation * label, 1))],
                            "temporal_trace": [float(self.rng.normal(-inverted * label, 1))]}
                stream.write(json.dumps({"file": f"{i}.mp4", "label": "Fake" if label else "Real", "ok": True,
                                         "sha256": str(i), "readings": readings}) + "\n")
        return path

    def test_informative_signals_are_learned_and_production_agrees(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self.write(folder, separation=2.5, inverted=2.0)
            summary = F.run(path)
            self.assertEqual((summary["videos"], summary["real"], summary["fake"]), (115, 40, 75))
            self.assertGreater(summary["fusion"]["auc"], 0.93)
            self.assertGreater(summary["fusion"]["exactitud_concluyentes"], 0.88)
            fusion = load(Path(folder) / "fusion.json")
            # La señal invertida separaría, pero con peso negativo: queda fuera.
            self.assertEqual(fusion.detectors, ("video_generated", "face_forgery"))
            # Producción calcula lo mismo que el ajuste.
            rows = F.load_rows(path)
            keys = ["video_generated", "face_forgery", "temporal_trace"]
            X = F.matrix(rows, keys)
            expected = F.Model(X, self.y).predict(X)
            for row, p in zip(rows, expected):
                self.assertAlmostEqual(fusion.probability(video_signals(row["readings"])), p, places=9)
            with (Path(folder) / "predicciones.csv").open(encoding="utf-8-sig") as stream:
                table = list(csv.DictReader(stream))
            hits = sum(r["truth"] == r["prediction"] for r in table) / len(table)
            self.assertAlmostEqual(hits, summary["fusion"]["exactitud_global_inconcluso_es_fallo"], places=4)

    def test_noise_does_not_look_like_skill(self):
        """Con señales al azar la validación no debe inventar rendimiento."""
        aucs = [F.auc(F.nested_cv(self.rng.normal(size=(115, 4)), self.y, 0.9, repeats=1, seed=s)[0], self.y) for s in range(8)]
        self.assertLess(np.mean(aucs), 0.56)

    def test_thresholds_abstain_when_precision_is_unreachable(self):
        p = np.r_[np.linspace(0, 1, 40), np.linspace(0, 1, 75)]
        self.assertEqual(F.thresholds(p, self.y, 0.99), (0.0, 1.0))
        clean = np.r_[np.full(40, 0.1), np.full(75, 0.9)]
        self.assertEqual(F.thresholds(clean, self.y, 0.9), (0.1, 0.9))

    def test_folds_are_stratified(self):
        part = F.folds(self.y, 5, self.rng)
        for i in range(5):
            self.assertEqual(((part == i) & (self.y == 0)).sum(), 8)
            self.assertEqual(((part == i) & (self.y == 1)).sum(), 15)

    def test_too_few_videos_is_an_explicit_error(self):
        self.y = np.r_[np.zeros(3, int), np.ones(3, int)]
        with tempfile.TemporaryDirectory() as folder, self.assertRaises(SystemExit):
            F.run(self.write(folder, 1.0))


if __name__ == "__main__":
    unittest.main()
