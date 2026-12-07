"""Build installed documentation from the single canonical source tree."""

import importlib.util
import json
import shutil
from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py
from setuptools.command.sdist import sdist

ROOT = Path(__file__).parent.resolve()
SPEC = importlib.util.spec_from_file_location(
    "agentdeck_build_docs", ROOT / "src" / "agentdeck" / "_documentation_index.py"
)
INDEX = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(INDEX)


class BuildDocumentation(build_py):
    def run(self):
        super().run()
        target = Path(self.build_lib) / "agentdeck"
        # Remove previous build output so deleted/renamed specs cannot linger.
        for kind in ("specs", "examples", "guides"):
            shutil.rmtree(target / kind, ignore_errors=True)
        index = INDEX.build_index(ROOT, self.distribution.get_version())
        for document in index["documents"]:
            destination = target / document["path"]
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / document["source_path"], destination)
        (target / "documentation-index.json").write_text(
            json.dumps(index, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )


class SourceDocumentation(sdist):
    def make_release_tree(self, base_dir, files):
        # Capture Git state before creating the temporary, untracked sdist tree.
        # Build-generated files must not make a clean source checkout look dirty.
        identity = INDEX.provenance(ROOT)
        index = INDEX.build_index(ROOT, self.distribution.get_version())
        super().make_release_tree(base_dir, files)
        target = Path(base_dir)
        (target / INDEX.PROVENANCE_FILE).write_text(
            json.dumps(identity, sort_keys=True, indent=2) + "\n", encoding="utf-8"
        )
        # Keep an identical searchable index in the source distribution.
        (target / "documentation-index.json").write_text(
            json.dumps(index, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )


setup(cmdclass={"build_py": BuildDocumentation, "sdist": SourceDocumentation})
