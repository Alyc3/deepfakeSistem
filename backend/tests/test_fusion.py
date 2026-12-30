"""Fusión de detectores y su ajuste: sin modelos, red ni BD."""
import csv
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from app.fusion import CAVEAT_INCONCLUSIVE, CAVEAT_NO_FACE, DETECTORS, Fusion, load, video_signals
from scripts import fit_fusion as F


def fitted(**weights):
    return Fusion({"intercept": 0.0, "real_below": 0.3, "fake_above": 0.7,
                   "detectors": {k: {"mean": 0.0, "std": 1.0, "weight": w, "slope": 1.0, "offset": 0.0} for k, w in weights.items()}})


class FusionTests(unittest.TestCase):
    def test_signals_follow_each_detector_scale(self):
        signals = video_signals({"face_synthesis": [2.0, 4.0], "face_forgery": [], "scene_generated": [0.5, 0.5], "otro": [9.0]})
        self.assertEqual(signals["face_synthesis"], 3.0)
        self.assertIsNone(signals["face_forgery"])                 # sin rostro: ausente, no cero
        self.assertAlmostEqual(signals["scene_generated"], 0.0)
        self.assertNotIn("content_generated", signals)
        self.assertNotIn("otro", signals)                          # lecturas de un detector retirado

    def test_verdict_uses_both_thresholds(self):
        fusion = fitted(content_generated=1.0)
        self.assertEqual(fusion.verdict({"content_generated": 3.0})[0], "Fake")
        label, confidence, note = fusion.verdict({"content_generated": -3.0})
        self.assertEqual((label, note), ("Real", None))
        self.assertGreater(confidence, 90)
        self.assertEqual(fusion.verdict({"content_generated": 0.0}), ("Suspect", 50.0, CAVEAT_INCONCLUSIVE))

    def test_missing_reading_is_neutral_and_disclosed(self):
        fusion = fitted(content_generated=1.0, face_forgery=1.0)
        self.assertEqual(fusion.probability({"content_generated": 1.0, "face_forgery": None}),
                         fusion.probability({"content_generated": 1.0, "face_forgery": 0.0}))
        self.assertEqual(fusion.verdict({"content_generated": -3.0, "face_forgery": None})[2], CAVEAT_NO_FACE)
        self.assertEqual(fusion.verdict({"content_generated": None, "face_forgery": None})[0], "Suspect")

    def test_one_anomalous_reading_cannot_give_near_certainty(self):
        fusion = fitted(face_forgery=1.0, scene_generated=1.0)
        self.assertEqual(fusion.probability({"face_forgery": 500.0, "scene_generated": 0.0}),
                         fusion.probability({"face_forgery": 3.0, "scene_generated": 0.0}))
        self.assertLess(fusion.probability({"face_forgery": 500.0, "scene_generated": -1.0}), 0.9)

    def test_weightless_detectors_do_not_run_and_bad_files_are_rejected(self):
        self.assertEqual(fitted(content_generated=1.0, scene_generated=0.0).detectors, ("content_generated",))
        with self.assertRaises(ValueError):
            fitted(inventado=1.0)
        with self.assertRaises(ValueError):
            fitted(content_generated=0.0)
        with self.assertRaises(FileNotFoundError):
            load(Path("no-existe.json"))
        self.assertEqual(load().detectors, DETECTORS)              # el ajuste vigente usa los cinco


class FitTests(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(1)
        self.y = np.r_[np.zeros(40, int), np.ones(75, int)]

    def write(self, folder, separation, inverted=0.0):
        path = Path(folder) / "senales.jsonl"
        with path.open("w", encoding="utf-8") as stream:
            stream.write(json.dumps({"file": "roto.mp4", "label": "Fake", "ok": False}) + "\n")
            for i, label in enumerate(self.y):
                readings = {"content_generated": [float(self.rng.normal(separation * label, 1))],
                            "face_forgery": [] if i % 9 == 0 else [float(self.rng.normal(separation * label, 1))],
                            "scene_generated": [float(self.rng.normal(-inverted * label, 1))]}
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
            self.assertEqual(fusion.detectors, ("face_forgery", "content_generated"))
            # Producción calcula lo mismo que el ajuste.
            rows = F.load_rows(path)
            keys = ["content_generated", "face_forgery", "scene_generated"]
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

    def test_a_person_is_never_split_between_folds(self):
        people = np.array([f"p{i}" if label == 0 else f"q{i % 13}" for i, label in enumerate(self.y)])
        people[0] = "q0"                                            # sale en un auténtico y en varios falsos
        part = F.folds(self.y, 5, self.rng, people)
        for person in set(people):
            self.assertEqual(len(set(part[people == person])), 1)
        for i in range(5):
            self.assertGreater(((part == i) & (self.y == 1)).sum(), 8)
            self.assertGreater(((part == i) & (self.y == 0)).sum(), 5)

    def test_manifest_groups_the_validation_and_splits_the_summary(self):
        with tempfile.TemporaryDirectory() as folder:
            path, manifest = self.write(folder, separation=2.5), Path(folder) / "manifiesto.csv"
            lines = [f"{i},{'q%d' % (i % 13) if label else ''},{'a' if i % 2 else 'b'}" for i, label in enumerate(self.y)]
            manifest.write_text("\n".join(["sha256,persona,grupo", *lines]), encoding="utf-8")
            summary = F.run(path, manifiesto=manifest, salida=Path(folder) / "otra")
            self.assertEqual((summary["personas"], set(summary["por_grupo"])), (40 + 13, {"a", "b"}))
            self.assertTrue((Path(folder) / "otra" / "fusion.json").is_file())
            self.assertFalse((Path(folder) / "fusion.json").exists())
            manifest.write_text("sha256,persona\n0,x", encoding="utf-8")
            with self.assertRaises(SystemExit):
                F.run(path, manifiesto=manifest)

    def test_readings_beyond_production_are_not_used(self):
        self.assertEqual(len(F.as_production({"face_forgery": [0.0] * 16})["face_forgery"]), 12)
        self.assertEqual(F.as_production({"scene_generated": [1, 2, 3, 4], "scene_generated": [5]}),
                         {"scene_generated": [1, 3, 4], "scene_generated": [5]})

    def test_too_few_videos_is_an_explicit_error(self):
        self.y = np.r_[np.zeros(3, int), np.ones(3, int)]
        with tempfile.TemporaryDirectory() as folder, self.assertRaises(SystemExit):
            F.run(self.write(folder, 1.0))


if __name__ == "__main__":
    unittest.main()
