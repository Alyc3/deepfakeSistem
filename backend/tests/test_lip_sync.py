"""Labios y voz: lectura del audio y del tramo, y regla del desajuste (sin pesos)."""
import importlib.util
import io
import unittest
from unittest import mock

HAS_MODELS = all(importlib.util.find_spec(name) for name in ("torch", "timm", "torchvision", "cv2", "av"))
if HAS_MODELS:
    import av
    import numpy as np
    import torch
    from PIL import Image

    from app import lip_sync_model as lips
    from app import video_analysis
    from app.fusion import CAVEAT_LIPS, Fusion


def clip(seconds, fps=30, voice=None):
    """MP4 cuyo gris crece con el tiempo. voice: (inicio, fin) del tono, en segundos; None = sin audio."""
    target = io.BytesIO()
    with av.open(target, "w", format="mp4") as container:
        video = container.add_stream("mpeg4", rate=fps)
        video.width, video.height, video.pix_fmt, video.bit_rate = 64, 48, "yuv420p", 2_000_000
        if voice:
            audio = container.add_stream("aac", rate=48_000, layout="mono")
        for i in range(seconds * fps):
            image = np.full((48, 64, 3), 20 + 200 * i / (seconds * fps), np.uint8)
            container.mux(video.encode(av.VideoFrame.from_ndarray(image, format="rgb24")))
        container.mux(video.encode())
        if voice:
            t = np.arange(seconds * 48_000) / 48_000
            wave = (np.sin(2 * np.pi * 300 * t) * 12_000 * ((t >= voice[0]) & (t < voice[1]))).astype(np.int16)
            for start in range(0, len(wave), 1024):
                frame = av.AudioFrame.from_ndarray(wave[None, start:start + 1024], format="s16", layout="mono")
                frame.sample_rate, frame.pts = 48_000, start
                container.mux(audio.encode(frame))
            container.mux(audio.encode())
    return target.getvalue()


@unittest.skipUnless(HAS_MODELS, "requiere torch, OpenCV y PyAV")
class ReadingTests(unittest.TestCase):
    def test_the_stretch_with_most_voice_is_chosen(self):
        track = lips.read_track(clip(20, voice=(10, 19)))
        self.assertAlmostEqual(len(track.audio) / lips.RATE, 20, delta=0.1)
        self.assertTrue(10 * lips.FPS - 2 <= track.start <= 11 * lips.FPS + 2, track.start)
        self.assertGreater(track.voiced, 0.98)

    def test_a_video_without_sound_or_too_short_has_no_track(self):
        self.assertIsNone(lips.read_track(clip(4)))
        self.assertIsNone(lips.read_track(clip(2, voice=(0, 2))))
        self.assertEqual(lips.analyze(clip(4)), {"reason": "sin audio"})
        self.assertIsNone(lips.score(clip(4)))

    def test_a_silent_track_gives_no_opinion_and_is_not_decoded(self):
        with mock.patch.object(lips, "read_window") as window:
            result = lips.analyze(clip(6, voice=(0, 1)))
        self.assertEqual(result["reason"], "sin voz suficiente")
        window.assert_not_called()

    def test_the_window_is_25_frames_per_second_whatever_the_video_has(self):
        for fps in (10, 24, 30, 60):
            data = clip(12, fps)
            whole, late = lips.read_window(data, 0), lips.read_window(data, 75)
            self.assertEqual((len(whole), len(late)), (200, 200), fps)
            for frames, start in ((whole, 0), (late, 75)):
                shown = np.array([f.mean() for f in frames])
                expected = 20 + 200 * (start + np.arange(200)) / 25 / 12
                self.assertLess(np.abs(shown - expected).max(), 200 / 12 / fps + 4, fps)

    def test_mfcc_has_a_hundred_vectors_per_second(self):
        tone = (np.sin(np.arange(lips.RATE * 2) * 0.1) * 8000).astype(np.int16)
        self.assertEqual(lips.mfcc(tone).shape, (199, 13))
        self.assertTrue(np.isfinite(lips.mfcc(np.zeros(lips.RATE, np.int16))).all())

    def test_the_delay_between_mouth_and_voice_is_found(self):
        codes = torch.randn(120, 1024, generator=torch.Generator().manual_seed(0)) * 5

        class Echo:
            """Reconoce el instante en la imagen y en el audio, y da a ambos el mismo código."""
            def __call__(self, mouths, sounds):
                return codes[mouths[:, 0, 0, 0, 0].long()], codes[(sounds[:, 0, 0, 0] / 4).long()]
        images = np.zeros((80, 8, 8, 3), np.uint8) + np.arange(80, dtype=np.uint8)[:, None, None, None]
        for delay in (0, 4):
            coefficients = np.repeat(np.maximum(np.arange(320) - 4 * delay, 0)[:, None], 13, axis=1).astype(float)
            with mock.patch.object(lips, "load", return_value=(Echo(), torch.device("cpu"))), \
                    mock.patch.object(lips, "mfcc", return_value=coefficients):
                confidence, offset = lips.compare(images, np.zeros(80 * lips.STEP, np.int16))
            self.assertEqual(offset, -delay)
            self.assertGreater(confidence, 50)

    def test_only_mismatch_counts_and_only_with_voice(self):
        self.assertEqual(lips.mismatch({"confidence": 7.5, "voiced": 0.9}), 0.0)
        self.assertAlmostEqual(lips.mismatch({"confidence": 0.4, "voiced": 0.9}), 2.6)
        self.assertIsNone(lips.mismatch({"confidence": 0.4, "voiced": 0.3}))
        self.assertIsNone(lips.mismatch({"reason": "sin rostro", "voiced": 0.9}))


@unittest.skipUnless(HAS_MODELS, "requiere torch, OpenCV y PyAV")
class FusionTests(unittest.TestCase):
    def predict(self, reading):
        fusion = Fusion({"intercept": 0.0, "real_below": 0.3, "fake_above": 0.7, "detectors": {
            "lip_sync": {"mean": 1.0, "std": 1.0, "weight": 1.0, "slope": 1.0, "offset": -1.0}}})
        with mock.patch.object(video_analysis, "largest_face", return_value=None), \
                mock.patch.object(lips, "score", return_value=reading) as score:
            result = video_analysis.predict([(Image.new("RGB", (64, 48)), 0.0)], [], fusion, data=b"video")
        score.assert_called_once_with(b"video")
        return result

    def test_a_mismatch_convicts_and_warns_about_dubbing(self):
        result = self.predict(2.6)
        self.assertEqual(result["prediction"], "Fake")
        self.assertIn(CAVEAT_LIPS, result["caveat"])
        self.assertIn("lip_sync", result["models"])

    def test_matching_lips_raise_no_warning(self):
        result = self.predict(0.0)
        self.assertEqual(result["prediction"], "Real")
        self.assertNotIn(CAVEAT_LIPS, result.get("caveat", ""))

    def test_without_voice_the_signal_is_absent_not_failed(self):
        result = self.predict(None)
        self.assertEqual((result["prediction"], result["models"]), ("Suspect", {}))
        self.assertNotIn("No se pudo ejecutar", result["caveat"])


if __name__ == "__main__":
    unittest.main()
