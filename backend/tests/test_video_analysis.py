"""Muestreo de video y recorrido de la fusión con detectores simulados (sin pesos)."""
import contextlib
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HAS_MODELS = all(importlib.util.find_spec(name) for name in ("torch", "timm", "torchvision", "cv2"))
if HAS_MODELS:
    import cv2
    import numpy as np
    import torch
    from PIL import Image

    from app import face_forgery_model, preprocessing, scene_model, temporal_trace_model, video_analysis
    from app.detector_runtime import load_mapped
    from app.fusion import Fusion
    from scripts import evaluate_videos, fetch_models


def video(frames, size=(64, 48)):
    """AVI cuyos fotogramas llevan su número en el nivel de gris."""
    with tempfile.TemporaryDirectory() as folder:
        path = str(Path(folder) / "v.avi")
        writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"MJPG"), 10, size)
        for i in range(frames):
            writer.write(np.full((size[1], size[0], 3), i * 2, np.uint8))
        writer.release()
        return Path(path).read_bytes()


def shown(image):
    return round(float(np.asarray(image).mean()) / 2)


@unittest.skipUnless(HAS_MODELS, "requiere torch, timm y OpenCV")
class SamplingTests(unittest.TestCase):
    def test_spread_reaches_both_ends(self):
        self.assertEqual(preprocessing.spread(7, 4), [0, 2, 4, 6])
        self.assertEqual(preprocessing.spread(3, 8), [0, 1, 2])
        self.assertEqual(preprocessing.spread(0, 4), [])
        self.assertEqual(preprocessing.spread(9, 1), [4])

    def test_frames_cover_the_whole_video(self):
        for total in (10, 47, 71, 100):
            frames, _ = preprocessing.read_video(video(total))
            self.assertEqual(len(frames), min(total, 24))
            self.assertLessEqual(shown(frames[0][0]), 1)
            self.assertAlmostEqual(shown(frames[-1][0]), total - 1, delta=1)

    def test_missing_or_inflated_frame_count_still_covers_the_video(self):
        real = cv2.VideoCapture
        for declared in (0, 5000):
            class Liar:
                def __init__(self, path):
                    self._cap = real(path)

                def get(self, prop):
                    return declared if prop == cv2.CAP_PROP_FRAME_COUNT else self._cap.get(prop)

                def __getattr__(self, name):
                    return getattr(self._cap, name)
            with mock.patch.object(preprocessing.cv2, "VideoCapture", Liar):
                frames, moments = preprocessing.read_video(video(90))
            self.assertEqual(len(frames), 24, declared)
            self.assertAlmostEqual(shown(frames[-1][0]), 89, delta=1)
            self.assertEqual([shown(images[0]) for images, _ in moments], [0, 45])

    def test_moments_take_every_fourth_frame_and_never_overlap(self):
        self.assertEqual(preprocessing.moment_indices(31, 4), [list(range(0, 31, 4))])
        self.assertEqual([m[0] for m in preprocessing.moment_indices(3000, 4)], [0, 750, 1500, 2250])
        for total in range(1, 200):
            moments = preprocessing.moment_indices(total, 4)
            self.assertEqual({len(m) for m in moments}, {8})
            self.assertLess(moments[-1][-1], total)
            self.assertTrue(all(b[0] - a[0] >= preprocessing.CLIP for a, b in zip(moments, moments[1:])))
        self.assertEqual(preprocessing.moment_indices(0, 4), [])

    def test_moments_are_read_with_their_second_and_garbage_is_empty(self):
        _, moments = preprocessing.read_video(video(125))
        self.assertEqual([[shown(f) for f in images] for images, _ in moments],
                         [list(range(start, start + 29, 4)) for start in (0, 31, 62, 93)])
        self.assertEqual([second for _, second in moments], [0.0, 3.1, 6.2, 9.3])
        self.assertEqual(preprocessing.read_video(b"no es un video"), ([], []))


@unittest.skipUnless(HAS_MODELS, "requiere torch, timm y OpenCV")
class DetectorInputTests(unittest.TestCase):
    def test_alignment_places_the_landmarks_on_the_template(self):
        """Un rostro girado y desplazado debe quedar derecho, con 1,3× de margen."""
        template, angle, side = face_forgery_model._TEMPLATE, np.radians(25), 180
        rotation = np.array([[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]])
        landmarks = (template * side @ rotation.T + [260, 90]).astype(np.float32)
        face, matrix = face_forgery_model.align(Image.new("RGB", (640, 480)), landmarks)
        self.assertAlmostEqual(face.width, side * 1.3, delta=1)
        placed = landmarks @ matrix[:, :2].T + matrix[:, 2]
        np.testing.assert_allclose(placed / face.width, (template + 0.15) / 1.3, atol=0.01)
        self.assertIsNone(face_forgery_model.align(Image.new("RGB", (64, 48)), np.zeros((5, 2), np.float32)))

    def test_temporal_frames_are_square_and_keep_their_order(self):
        frames = temporal_trace_model.clip_frames([Image.new("RGB", (320, 180), (i * 30,) * 3) for i in range(8)])
        self.assertEqual(frames.shape, (8, 256, 256, 3))
        np.testing.assert_allclose(frames.mean((1, 2, 3)), [i * 30 for i in range(8)], atol=1.5)

    def test_adapters_are_merged_into_plain_weights(self):
        torch.manual_seed(0)
        qkv, proj = torch.randn(18, 6), torch.randn(6, 6)
        base = {"blocks.0.attn.qkv.weight": qkv, "blocks.0.attn.proj.weight": proj}
        down, up = torch.randn(2, 6), torch.randn(18, 2)
        prefix = "vision.base_model.model.blocks.0.attn.qkv."
        lora = {f"{prefix}lora_A.default.weight": down, f"{prefix}lora_B.default.weight": up, "head.1.weight": torch.ones(1)}
        merged = fetch_models.merge_artifact(base, lora)
        x = torch.randn(4, 6)
        torch.testing.assert_close(x @ merged["vision.blocks.0.attn.qkv.weight"].T, x @ qkv.T + 2 * (x @ down.T @ up.T))
        with self.assertRaises(RuntimeError):
            fetch_models.merge_artifact(base, {**lora, "vision.otro.lora_A.default.weight": down})

        scene = {"siglip.base_model.model.vision_model.encoder.q_proj.base_layer.weight": qkv,
                 "siglip.base_model.model.vision_model.encoder.q_proj.base_layer.bias": torch.ones(18),
                 "siglip.base_model.model.vision_model.encoder.q_proj.lora_A.default.weight": down,
                 "siglip.base_model.model.vision_model.encoder.q_proj.lora_B.default.weight": up,
                 "dinov2.blocks.0.attn.qkv.original.weight": qkv.bfloat16(), "dinov2.blocks.0.attn.qkv.lora_A.weight": down,
                 "dinov2.blocks.0.attn.qkv.lora_B.weight": up, "classifier.head.7.weight": torch.ones(1)}
        merged = fetch_models.merge_scene(scene, 2.0)
        self.assertEqual(set(merged), {"siglip.encoder.q_proj.weight", "siglip.encoder.q_proj.bias", "dinov2.blocks.0.attn.qkv.weight", "head.7.weight"})
        torch.testing.assert_close(merged["siglip.encoder.q_proj.weight"], qkv + 2 * up @ down)
        self.assertEqual({t.dtype for t in merged.values()}, {torch.float32})
        with self.assertRaises(RuntimeError):
            fetch_models.merge_scene({**scene, "dinov2.otro.lora_A.weight": down}, 2.0)

        residuals = {}
        for name, weight in (("proj", proj), *((f"qkv.{c}", w) for c, w in zip("qkv", qkv.chunk(3)))):
            u, s, v = torch.linalg.svd(weight)
            block = f"backbone.blocks.0.attn.{name}"
            residuals |= {f"{block}.U_residual": u[:, 5:], f"{block}.S_residual": s[5:], f"{block}.V_residual": v[5:]}
        same = fetch_models.merge_semantic(base, residuals)     # residuo sin entrenar: pesos intactos
        torch.testing.assert_close(same["backbone.blocks.0.attn.qkv.weight"], qkv, atol=1e-5, rtol=1e-5)
        residuals["backbone.blocks.0.attn.proj.S_residual"] = torch.zeros(1)
        smaller = fetch_models.merge_semantic(base, residuals)["backbone.blocks.0.attn.proj.weight"]
        self.assertEqual(int(torch.linalg.matrix_rank(smaller, atol=1e-4)), 5)


@unittest.skipUnless(HAS_MODELS, "requiere torch, timm y OpenCV")
class LoadingTests(unittest.TestCase):
    def test_weights_are_assigned_and_never_duplicated(self):
        """El modelo usa los mismos tensores que se le dan, y conserva lo que no son pesos."""
        def build():
            model = torch.nn.Sequential(torch.nn.Linear(4, 4), torch.nn.LayerNorm(4))
            model.register_buffer("fijo", torch.arange(3.0), persistent=False)
            self.assertEqual({p.device.type for p in model.parameters()}, {"meta"})
            return model
        state = {k: v.clone() for k, v in torch.nn.Sequential(torch.nn.Linear(4, 4), torch.nn.LayerNorm(4)).state_dict().items()}
        model = load_mapped(build, state, torch.device("cpu"))
        self.assertEqual(model[0].weight.data_ptr(), state["0.weight"].data_ptr())
        self.assertEqual(model.fijo.tolist(), [0, 1, 2])
        self.assertFalse(model.training)
        self.assertEqual(torch.nn.Linear(2, 2).weight.device.type, "cpu")      # no afecta a lo que venga después
        with self.assertRaises(RuntimeError):
            load_mapped(build, {"0.weight": state["0.weight"]}, torch.device("cpu"))


@unittest.skipUnless(HAS_MODELS, "requiere torch, timm y OpenCV")
class WorkflowTests(unittest.TestCase):
    def test_a_photograph_sent_as_video_is_not_analyzed(self):
        from fastapi import HTTPException

        from app.forensic_workflow import run_inference
        for extension in (".jpg", ".png", ".bmp"):
            photo = cv2.imencode(extension, np.full((48, 64, 3), 90, np.uint8))[1].tobytes()
            with mock.patch.object(video_analysis, "predict") as predict, self.assertRaises(HTTPException) as rejected:
                run_inference(photo)
            self.assertEqual(rejected.exception.status_code, 422)
            predict.assert_not_called()

    def test_progress_reaches_the_job_in_plain_words(self):
        from app.forensic_workflow import run_inference
        events = []

        def predict(frames, moments, fusion, notify, data):
            notify("face", 13, 24, 2.0)
            notify("temporal", 2, 4, 31.2)
            notify("scene", 1, 3, None)
            return {"frames": len(frames), "moments": len(moments)}
        with mock.patch.object(video_analysis, "predict", predict):
            result = run_inference(video(40), lambda stage, message, **options: events.append((stage, message, options)))
        self.assertEqual(result, {"frames": 24, "moments": 1})
        self.assertEqual([e[0] for e in events], ["extracting", "inference", "inference", "inference", "scene"])
        self.assertEqual(events[2][1], "Rostro 13/24 · buscando manipulación o síntesis · 2.0 s")
        self.assertEqual(events[3][1], "Momento 2/4 · buscando la cadencia de los generadores · 31.2 s")
        self.assertEqual(len({e[2]["event_id"] for e in events[2:]}), 3)


@unittest.skipUnless(HAS_MODELS, "requiere torch, timm y OpenCV")
class PredictTests(unittest.TestCase):
    def run_predict(self, face, scene, with_face=True):
        fusion = Fusion({"intercept": 0.0, "real_below": 0.3, "fake_above": 0.7, "detectors": {
            key: {"mean": 0.0, "std": 1.0, "weight": 1.0, "slope": 1.0, "offset": 0.0} for key in ("scene_generated", "face_forgery")}})
        frames = [(Image.new("RGB", (640, 360), (90, 90, 90)), float(i)) for i in range(24)]
        landmarks = (face_forgery_model._TEMPLATE * 120 + [200, 100]).astype(np.float32)
        located = ((200.0, 100.0, 120.0, 120.0), landmarks) if with_face else None
        seen = []
        with mock.patch.object(video_analysis, "largest_face", return_value=located), \
                mock.patch.object(face_forgery_model, "score", return_value=(face, torch.rand(8, 16, 16))), \
                mock.patch.object(scene_model, "score", return_value=(scene, torch.rand(8, 27, 27))):
            return video_analysis.predict(frames, None, fusion, lambda *a: seen.append(a)), seen

    def test_manipulated_face_is_convicted_and_illustrated(self):
        result, seen = self.run_predict(face=3.0, scene=0.5)
        self.assertEqual((result["prediction"], result["frame_detector"]), ("Fake", "face_forgery"))
        self.assertEqual((result["frames_analyzed"], result["faces_detected"]), (24, 24))
        self.assertEqual([s[:3] for s in seen], [("face", i, 12) for i in range(1, 13)] + [("scene", i, 3) for i in range(1, 4)])
        self.assertEqual(len(result["suspicious_seconds"]), 12)
        self.assertEqual(len(result["explanation"]["frames"]), 12)
        self.assertIn(result["explanation"]["featured_index"], [f["index"] for f in result["explanation"]["frames"]])
        self.assertGreater(result["models"]["face_forgery"], 0.9)

    def test_authentic_video_points_at_no_instant(self):
        result, _ = self.run_predict(face=-1.0, scene=0.05)
        self.assertEqual((result["prediction"], result["suspicious_seconds"]), ("Real", []))

    def test_without_a_face_the_whole_frame_decides(self):
        result, seen = self.run_predict(face=9.0, scene=0.95, with_face=False)
        self.assertEqual((result["prediction"], result["faces_detected"], len(seen)), ("Fake", 0, 3))
        self.assertEqual(result["frame_detector"], "scene_generated")
        self.assertNotIn("face_forgery", result["models"])
        self.assertEqual(len(result["explanation"]["frames"]), 3)

    def test_evaluation_only_measures_what_is_missing(self):
        with tempfile.TemporaryDirectory() as folder:
            data, out = Path(folder) / "data", Path(folder) / "out"
            for label in ("Real", "Fake"):
                (data / label).mkdir(parents=True)
                (data / label / "v.avi").write_bytes(video(30))
            asked = []

            def measure(frames, moments, detectors, data):
                asked.append(detectors)
                return {"readings": {k: [1.0] for k in detectors}, "indices": {k: [0] for k in detectors},
                        "seconds": {k: 1 for k in detectors}, "faces": [], "failed": {}}
            with mock.patch.object(video_analysis, "measure", measure), \
                    mock.patch.object(video_analysis, "available_detectors", return_value=("scene_generated", "face_forgery")), \
                    contextlib.redirect_stdout(io.StringIO()):
                for wanted in ("scene_generated", "scene_generated,face_forgery", "scene_generated"):
                    with mock.patch("sys.argv", ["x", "--data", str(data), "--out", str(out), "--limite", "1", "--detectores", wanted]):
                        evaluate_videos.main()
            self.assertEqual(asked, [["scene_generated"]] * 2 + [["face_forgery"]] * 2)
            rows = evaluate_videos.fit_fusion.load_rows(out / "senales.jsonl")
            self.assertEqual([set(r["readings"]) for r in rows], [{"scene_generated", "face_forgery"}] * 2)

    def test_evaluation_rejects_a_video_whose_detector_failed(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "v.avi"
            path.write_bytes(video(30))
            with mock.patch.object(scene_model, "score", side_effect=RuntimeError("out of memory")), self.assertLogs("certiface.video"):
                with self.assertRaisesRegex(RuntimeError, "scene_generated"):
                    evaluate_videos.measure_video(path, ["scene_generated"])

    def test_a_failing_detector_does_not_stop_the_analysis(self):
        fusion_input = [(Image.new("RGB", (640, 360)), 0.0)]
        with mock.patch.object(video_analysis, "largest_face", return_value=None), \
                mock.patch.object(scene_model, "score", side_effect=RuntimeError("sin memoria")), \
                self.assertLogs("certiface.video", "ERROR"):
            measured = video_analysis.measure(fusion_input, None, ("scene_generated",))
        self.assertEqual(measured["readings"], {"scene_generated": []})


if __name__ == "__main__":
    unittest.main()
