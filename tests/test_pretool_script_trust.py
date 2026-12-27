"""Only the resolved script name can rule out a trusted CLI before root discovery."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import claude_bash_moru_scripts as scripts


class ScriptTrustTests(unittest.TestCase):
    def test_wrong_resolved_name_does_not_discover_temp_roots(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "workflow.py"
            path.symlink_to(Path(scripts.__file__))
            with patch.object(scripts, "_temp_roots", wraps=scripts._temp_roots) as roots:
                self.assertFalse(scripts.is_trusted_moru_script(path, "workflow.py"))
                roots.assert_not_called()

    def test_matching_target_still_checks_location_and_rechecks_retargeted_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            forged = root / "scripts/workflow.py"
            forged.parent.mkdir()
            forged.touch()
            pointer = root / "pointer"
            pointer.write_text(str(root))
            link = root / "alias"
            real = Path(scripts.__file__).resolve().with_name("workflow.py")
            with patch.object(scripts, "_temp_roots", return_value=[root]):
                link.symlink_to(real)
                self.assertTrue(scripts.is_trusted_moru_script(link, real.name, pointer_path=pointer))
                link.unlink()
                link.symlink_to(forged)
                self.assertFalse(scripts.is_trusted_moru_script(link, real.name, pointer_path=pointer))
                forged.unlink()
                self.assertFalse(scripts.is_trusted_moru_script(link, real.name, pointer_path=pointer))
