"""Offline installer contract tests; no package installation or game input."""

import io
import json
import hashlib
import tempfile
import unittest
import importlib.util
from pathlib import Path
from unittest.mock import patch

PATH = Path(__file__).resolve().parents[1] / "tools/setup_auto_gakumas.py"
SPEC = importlib.util.spec_from_file_location("setup_auto_gakumas_under_test", PATH)
setup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(setup)


class InstallerTests(unittest.TestCase):
    def test_default_does_not_access_network_or_create_environment(self):
        with patch.object(setup.urllib.request, "urlopen", side_effect=AssertionError("network")), \
             patch.object(setup.venv, "EnvBuilder", side_effect=AssertionError("environment")), \
             patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(setup.main([]), 0)
        self.assertEqual(json.loads(out.getvalue())["mode"], "offline_plan")

    def test_fixed_manifest_matches_worker_pin_and_required_files(self):
        pinned = setup.manifest()
        self.assertEqual(pinned["commit"], "370758b72b42d962d90edbbbd83320bf68aba4d0")
        self.assertEqual(len(pinned["files"]), 31)
        self.assertEqual(pinned["files"]["gakumas_library.db"]["sha256"],
                         "fb3daf18e396b43baf428355245df13a4712b470fc4fa2210beddfd050f39e2b")

    def test_verify_uses_fixed_digest_even_if_local_manifest_claims_valid(self):
        good = b"known source"
        pinned = {"files": {"entry.py": {"sha256": hashlib.sha256(good).hexdigest(), "bytes": len(good)}}}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "entry.py").write_bytes(b"wrong source")
            (root / "source-provenance.json").write_text(json.dumps({"files": {}}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                setup.verify_source(root, pinned)

    def test_download_uses_exact_commit_and_validates_before_write(self):
        data = b"known source"
        pinned = {"commit": setup.COMMIT, "repository": setup.REPOSITORY,
                  "files": {"demo/entry.py": {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}}}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch.object(setup.urllib.request, "urlopen", return_value=io.BytesIO(data)) as request:
                setup.install_source(root, pinned)
            self.assertIn(setup.COMMIT + "/demo/entry.py", request.call_args.args[0])
            self.assertEqual((root / "demo/entry.py").read_bytes(), data)
            with patch.object(setup.urllib.request, "urlopen", side_effect=AssertionError("repeat download")):
                setup.install_source(root, pinned)

    def test_download_rejects_changed_data_without_writing_source(self):
        pinned = {"files": {"entry.py": {"sha256": "0" * 64, "bytes": 4}}}
        with tempfile.TemporaryDirectory() as temp, \
             patch.object(setup.urllib.request, "urlopen", return_value=io.BytesIO(b"evil")):
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                setup.install_source(Path(temp), pinned)
            self.assertFalse((Path(temp) / "entry.py").exists())

    def test_install_targets_reject_checkout_and_runtime_channels(self):
        for target in (PATH.parent / "upstream", Path("D:/Codex/MaaGakumasuEX-pre/experiment"),
                       Path("D:/Codex/MaaGakumasuEX-latest/venv")):
            with self.subTest(target=str(target)), self.assertRaises(ValueError):
                setup.validate_target(target)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "MaaGakumasu.exe").write_bytes(b"")
            with self.assertRaises(ValueError):
                setup.validate_target(root / "experiment")

    def test_existing_environment_is_not_reused_without_ownership_marker(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "pyvenv.cfg").write_text("existing", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "not an environment created"):
                setup.install_environment(root)

    def test_automatic_config_keeps_preferences_and_existing_observed_loadout(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'tools').mkdir()
            (root / 'tools/auto_gakumas_worker.py').touch()
            python = root / 'python.exe'; python.touch()
            path = setup.configure_ex(root, root / 'source', python)
            config = json.loads(path.read_text('utf-8'))
            self.assertEqual(config['mode'], 'off')
            self.assertTrue(config['automatic_state'])
            loadout = Path(config['loadout_path']); loadout.write_text('{"observed": true}')
            config['ismcts_simulations'] = 128
            path.write_text(json.dumps(config), encoding='utf-8')
            setup.configure_ex(root, root / 'source', python)
            self.assertEqual(json.loads(path.read_text('utf-8'))['ismcts_simulations'], 128)
            self.assertEqual(json.loads(loadout.read_text()), {'observed': True})


if __name__ == "__main__":
    unittest.main()
