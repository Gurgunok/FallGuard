"""Контракты между приложением, исследовательскими инструментами и установкой."""
import ast
import hashlib
import importlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

import pipeline
import pose_geometry
import pose_projection
import skeleton
from research import evaluate, holdout, pose_cuda, reference_pipeline, rule_pipeline
from research import study, verify_study


class ProjectStructure(unittest.TestCase):
    def test_application_starts_without_research_imports(self):
        # В отдельном интерпретаторе уже импортированные тестами модули не маскируют ошибку.
        check = """
import sys
sys.path.insert(0, sys.argv[1])
import app, main_window, pipeline, temporal_runtime, telegram_control, telegram_media
assert not {'research', 'tkinter', 'torch', 'onnx', 'sklearn'}.intersection(sys.modules)
assert callable(app.main)
"""
        with tempfile.TemporaryDirectory() as folder:
            subprocess.run([sys.executable, "-I", "-c", check, str(ROOT / "src")],
                           cwd=folder, check=True, timeout=60)

    def test_active_parameters(self):
        config = pipeline.policy()
        self.assertEqual(pipeline.CONFIG, ROOT / "src/runtime.json")
        self.assertEqual(holdout.RUNTIME, pipeline.CONFIG)
        self.assertEqual((config["identifier"], config["threshold"], config["interval_ms"]),
                         ("A0-750-lr.npz", .97, 60))
        self.assertEqual(config["mode"], "v2")
        self.assertTrue(config["temporal"])
        weights = ROOT / "models" / config["weights"]
        self.assertEqual(hashlib.sha256(weights.read_bytes()).hexdigest(), config["sha256"])

    def test_study_does_not_target_runtime(self):
        self.assertEqual(study.CONFIG, ROOT / "research/selection.json")
        self.assertEqual(rule_pipeline.CONFIG, study.CONFIG)
        self.assertNotEqual(study.CONFIG.resolve(), pipeline.CONFIG.resolve())
        self.assertIs(verify_study.process, rule_pipeline.process)
        self.assertIsNot(verify_study.process, pipeline.process)
        self.assertEqual(study.profile_files()["selection.json"], study.CONFIG)
        self.assertTrue(all(path.is_file() for path in study.profile_files().values()))

    def test_study_rejects_modified_inputs(self):
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            fixture = tmp / "selection.json"
            fixture.write_bytes(study.CONFIG.read_bytes())
            model = tmp / "model"
            model.write_bytes(b"fixture")
            inputs = {"selection.json": fixture}
            frozen = {name: hashlib.sha256(path.read_bytes()).hexdigest()
                      for name, path in {**inputs, "model": model}.items()}
            (tmp / "frozen.json").write_text(json.dumps(frozen), encoding="utf8")
            with patch.object(verify_study, "RUN", tmp), patch.object(verify_study, "FULL", model), \
                 patch.object(verify_study, "profile_files", return_value=inputs):
                verify_study.check()
                fixture.write_text("{}", encoding="utf8")
                with self.assertRaisesRegex(RuntimeError, "selection.json"):
                    verify_study.check()

    def test_reference_pipeline_uses_shared_geometry(self):
        self.assertIs(pipeline.extract, pose_geometry.extract)
        self.assertIs(reference_pipeline.draw, pose_geometry.draw)
        self.assertEqual(skeleton.EDGES[:len(pose_geometry.LINKS)], pose_geometry.LINKS)
        fingerprint = evaluate.fingerprint()
        for path in (ROOT / "research/reference_pipeline.py", ROOT / "src/pose_geometry.py"):
            self.assertEqual(fingerprint[path.name], hashlib.sha256(path.read_bytes()).hexdigest())

    def test_projection_is_shared_and_reversible(self):
        self.assertIs(pose_cuda.prepare, pose_projection.prepare)
        self.assertIs(pose_cuda.to_points, pose_projection.to_points)
        image = np.zeros((720, 1280, 3), dtype=np.uint8)
        padded, geometry = pose_projection.prepare(image)
        self.assertEqual(padded.shape, (480, 640, 3))
        self.assertEqual(geometry, (.5, 0, 60, 640, 360))
        raw = np.zeros((1, 56), dtype=np.float32)
        raw[0, 4:8] = (1, 260, 100, .75)
        actual = pose_projection.to_points(raw, geometry)[0]
        np.testing.assert_array_equal(actual[0], [520, 80, .75])
        self.assertFalse(actual[1:].any())

    def test_research_imports_are_safe(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError), \
             patch("cv2.VideoCapture", side_effect=AssertionError):
            for file in sorted((ROOT / "research").glob("*.py")):
                if file.stem == "__init__":
                    continue
                with self.subTest(module=file.stem):
                    module = importlib.import_module("research." + file.stem)
                    self.assertEqual(Path(module.__file__).resolve(), file)
                    if hasattr(module, "ROOT"):
                        self.assertEqual(module.ROOT, ROOT)

    def test_direct_and_package_entry_points(self):
        script = ROOT / "research/urfd_download.py"
        with tempfile.TemporaryDirectory() as folder:
            for args, cwd in (([str(script)], folder),
                              (["-m", "research.urfd_download"], ROOT)):
                result = subprocess.run([sys.executable, "-X", "utf8", *args, "--help"],
                                        cwd=cwd, timeout=30, check=True, capture_output=True)
                self.assertIn(b"--offline", result.stdout)

    def test_runtime_layer_has_no_research_dependency(self):
        for file in (ROOT / "src").glob("*.py"):
            tree = ast.parse(file.read_text(encoding="utf-8-sig"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [entry.name for entry in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                else:
                    continue
                for name in names:
                    self.assertNotIn(name.split(".")[0], ("research", "tkinter"), file.name)
