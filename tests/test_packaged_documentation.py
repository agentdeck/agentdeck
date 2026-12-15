"""Build real distributions and verify installed documentation outside the repo."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest


def test_doc2_real_wheel_sdist_rebuild_and_installed_discovery(tmp_path):
    pytest.importorskip("build", reason="install the declared dev dependencies to build artifacts")
    if shutil.which("git") is None:
        pytest.skip("Git is needed to validate clean-checkout package provenance")
    repository = Path(__file__).resolve().parents[1]
    source = tmp_path / "source"
    source.mkdir()
    for name in (
        "pyproject.toml",
        "setup.py",
        "MANIFEST.in",
        "README.md",
        "LICENSE",
        "CONTRIBUTING.md",
        ".gitignore",
    ):
        shutil.copyfile(repository / name, source / name)
    for name in ("src", "specs", "examples", "docs"):
        shutil.copytree(
            repository / name,
            source / name,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.egg-info"),
        )

    def git(*arguments):
        result = subprocess.run(
            ["git", "-c", "core.longpaths=true", *arguments],
            cwd=source,
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout.strip()

    git("init", "--quiet")
    git("add", ".")
    git(
        "-c",
        "user.name=Package Test",
        "-c",
        "user.email=package-test@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "--quiet",
        "-m",
        "Canonical build fixture",
    )
    provenance = {"source_commit": git("rev-parse", "HEAD"), "source_dirty": False}
    assert git("status", "--porcelain") == ""
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    environment["PIP_NO_INDEX"] = "1"

    def command(*arguments, cwd, encoding="utf-8"):
        result = subprocess.run(
            [sys.executable, "-X", "utf8", *arguments],
            cwd=cwd,
            env=environment,
            text=True,
            encoding=encoding,
            capture_output=True,
            timeout=180,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return result

    direct = tmp_path / "direct"
    command(
        "-m", "build", "--no-isolation", "--sdist", "--wheel", "--outdir", str(direct), cwd=source
    )
    assert git("status", "--porcelain") == ""
    wheel = next(direct.glob("*.whl"))
    sdist = next(direct.glob("*.tar.gz"))
    expected = {
        path.relative_to(source).as_posix(): path.read_bytes()
        for path in (source / "specs").rglob("*.md")
        if "drafts" not in path.relative_to(source / "specs").parts
        and path.name != "SPECS_BUNDLE.md"
    }
    assets = {
        path.relative_to(source / "src").as_posix(): path.read_bytes()
        for path in (source / "src/agentdeck/debug_viewer").rglob("*")
        if path.is_file() and path.suffix in {".js", ".css", ".html", ".ttf", ".txt", ".png"}
    }
    assert len(assets) >= 10
    with zipfile.ZipFile(wheel) as archive:
        for name, raw in assets.items():
            assert archive.read(name) == raw
        assert not any("/baseline/" in name for name in archive.namelist())
        assert not any(
            "games/examples/hidden_signal/" in name or "examples/reserve_courier/" in name
            for name in archive.namelist()
        )
        wheel_index = archive.read("agentdeck/documentation-index.json")
        index = json.loads(wheel_index)
        assert index["source_commit"] == provenance["source_commit"]
        assert index["source_dirty"] is False
        assert {item["path"] for item in index["documents"] if item["kind"] == "specs"} == set(
            expected
        )
        for name, raw in expected.items():
            assert archive.read(f"agentdeck/{name}") == raw
        for item in index["documents"]:
            assert (
                hashlib.sha256(archive.read(f"agentdeck/{item['path']}")).hexdigest()
                == item["sha256"]
            )
            assert (
                archive.read(f"agentdeck/{item['path']}")
                == (source / item["source_path"]).read_bytes()
            )
        assert {item["name"] for item in index["documents"] if item["kind"] == "guides"} == {
            "README.md",
            "CONTRIBUTING.md",
            "docs/README.md",
            "docs/research-arc.md",
            "docs/local-first.md",
            "docs/releases/0.5.0.md",
            f"docs/releases/{index['package_version']}.md",
            "docs/e2e-hardening-migration.md",
            "docs/checkpoint-and-continuation.md",
            "docs/preparation-and-configuration.md",
            "docs/recording-recovery.md",
            "docs/typesafe.md",
        }
        # Debug branding is package data; unrelated documentation/research images stay out.
        assert {name for name in archive.namelist() if name.endswith(".png")} == {
            name for name in assets if name.endswith(".png")
        }
        assert not any("/research/2026" in name for name in archive.namelist())

    extracted = tmp_path / "extracted"
    with tarfile.open(sdist) as archive:
        base = archive.getnames()[0].split("/")[0]
        assert archive.extractfile(f"{base}/documentation-index.json").read() == wheel_index
        for name, raw in expected.items():
            assert archive.extractfile(f"{base}/{name}").read() == raw
        for item in index["documents"]:
            assert (
                archive.extractfile(f"{base}/{item['source_path']}").read()
                == (source / item["source_path"]).read_bytes()
            )
        for name, raw in assets.items():
            assert archive.extractfile(f"{base}/src/{name}").read() == raw
        # This archive was just built from the controlled test fixture.
        archive.extractall(extracted, filter="data")
    rebuilt = tmp_path / "rebuilt"
    command(
        "-m", "build", "--no-isolation", "--wheel", "--outdir", str(rebuilt), cwd=extracted / base
    )
    rebuilt_wheel = next(rebuilt.glob("*.whl"))
    with zipfile.ZipFile(rebuilt_wheel) as archive:
        for name, raw in assets.items():
            assert archive.read(name) == raw
        assert archive.read("agentdeck/documentation-index.json") == wheel_index
        for name, raw in expected.items():
            assert archive.read(f"agentdeck/{name}") == raw

    for number, artifact in enumerate((wheel, rebuilt_wheel, sdist)):
        installed = tmp_path / f"installed-{number}"
        command(
            "-m",
            "pip",
            "install",
            "--no-deps",
            "--no-index",
            "--no-build-isolation",
            "--target",
            str(installed),
            str(artifact),
            cwd=tmp_path,
        )
        script = (
            "import sys,json; "
            f"sys.path.insert(0,{str(installed)!r}); "
            "from agentdeck.documentation import verify_documents,read_document; "
            "assert read_document('SPEC-GAME.md').startswith('# SPEC-GAME'); "
            "assert 'AgentDeck' in read_document('README.md', kind='guides'); "
            "assert 'read_record' in read_document('docs/preparation-and-configuration.md', kind='guides'); "
            "assert 'inspect_batch' in read_document('docs/recording-recovery.md', kind='guides'); "
            "assert 'TypeSafePlayer' in read_document('docs/typesafe.md', kind='guides'); "
            "assert 'SimultaneousGame' in read_document('simultaneous_choices.py', kind='examples'); "
            "assert 'BattleGame' in read_document('SPEC-GAME-BATTLE.md'); "
            "assert 'Team' in read_document('SPEC-TEAMS.md'); "
            "assert 'BattleGame' in read_document('battle_teams.py', kind='examples'); "
            "result=verify_documents(); assert result['ok'], result; print(json.dumps(result))"
        )
        result = command("-I", "-c", script, cwd=tmp_path)
        assert json.loads(result.stdout)["document_count"] == len(index["documents"])

        # The new mechanic is authorable from the installed references alone.
        # Run the packaged example with no checkout import path for each artifact.
        example = installed / "agentdeck/examples/simultaneous_choices.py"
        example_output = tmp_path / f"simultaneous-{number}"
        example_script = (
            "import sys,runpy; "
            f"sys.path.insert(0,{str(installed)!r}); "
            f"sys.argv=[{str(example)!r},'--output',{str(example_output)!r},'--players','3','--rounds','2']; "
            f"runpy.run_path({str(example)!r},run_name='__main__')"
        )
        example_result = command("-I", "-c", example_script, cwd=tmp_path)
        example_receipt = json.loads(example_result.stdout)
        assert example_receipt["decision_count"] == 6
        assert example_receipt["resolved_phase_count"] == 2
        assert example_receipt["outcome"] == "completed"
        assert example_receipt["winner"] is None
        assert (example_output / "debug.html").is_file()

        battle_example = installed / "agentdeck/examples/battle_teams.py"
        replay_workspace = tmp_path / f"replay-{number}"
        battle_output = replay_workspace / "agentdeck_runs" / "teams-demo"
        battle_script = (
            "import sys,runpy; "
            f"sys.path.insert(0,{str(installed)!r}); "
            f"sys.argv=[{str(battle_example)!r},'--teams','--output',{str(battle_output)!r}]; "
            f"runpy.run_path({str(battle_example)!r},run_name='__main__')"
        )
        command("-I", "-c", battle_script, cwd=tmp_path)
        battle_record = next((battle_output / "runs").rglob("match_*.json"))
        battle = json.loads(battle_record.read_text(encoding="utf-8"))
        assert battle["winner"] is None
        assert battle["metadata"]["match"]["team_outcomes"] == {"blue": "win", "red": "loss"}
        assert len(battle["players"]) == 4
        assert (battle_output / "debug.html").is_file()

        # Replay the examples' actual Records from an installation with no checkout.
        replay_example = installed / "agentdeck/examples/replay_minimal.py"

        def replay(*args, encoding="utf-8"):
            replay_script = (
                "import sys,runpy; "
                f"sys.stdout.reconfigure(encoding={encoding!r},errors='strict'); "
                f"sys.path.insert(0,{str(installed)!r}); "
                f"sys.argv={[str(replay_example), '--speed', '0', *args]!r}; "
                f"runpy.run_path({str(replay_example)!r},run_name='__main__')"
            )
            report = command("-I", "-c", replay_script, cwd=replay_workspace, encoding=encoding)
            assert report.stderr == ""
            return report.stdout

        # Simulate a redirected Windows stream while discovering a nested Session.
        team_summary = replay(encoding="cp1252")
        assert "Team blue: win" in team_summary and "Team red: loss" in team_summary
        assert "Win Rate: Not applicable" in team_summary
        assert "Winner: Draw" not in team_summary
        unicode_record = replay_workspace / "match_\u7528\u6237.json"
        shutil.copyfile(battle_record, unicode_record)
        assert r"match_\u7528\u6237.json" in replay(
            "--recording", str(unicode_record), encoding="cp1252"
        )
        joint_summary = replay("--recording", example_receipt["record"])
        assert "No winner declared" in joint_summary
        assert "Resolved phases: 2" in joint_summary
        assert "Winner: Draw" not in joint_summary

        # The helper is copied outside the checkout; its only library path is the installed wheel.
        helper = tmp_path / "debug_acceptance.py"
        shutil.copyfile(repository / "packaging/debug_acceptance.py", helper)
        debug_script = (
            "import sys,runpy; "
            f"sys.path.insert(0,{str(installed)!r}); "
            f"sys.argv=[{str(helper)!r},'--output',{str(tmp_path / f'debug-{number}')!r}]; "
            f"runpy.run_path({str(helper)!r},run_name='__main__')"
        )
        command("-I", "-c", debug_script, cwd=tmp_path)
        assert (
            json.loads(
                (tmp_path / f"debug-{number}/installed-validation.json").read_text(encoding="utf-8")
            )["players"]
            == 3
        )

        # Exercise the public CLI from the installed artifact, independently of the Python API.
        receipt = json.loads(
            (tmp_path / f"debug-{number}/installed-validation.json").read_text(encoding="utf-8")
        )
        cli_script = (
            "import sys; "
            f"sys.path.insert(0,{str(installed)!r}); "
            "from agentdeck.cli import main; "
            f"raise SystemExit(main(['debug','export',{receipt['record']!r},'--output',{str(tmp_path / f'cli-{number}.html')!r}]))"
        )
        cli_result = command("-I", "-c", cli_script, cwd=tmp_path)
        assert json.loads(cli_result.stdout)["frames"] == 6
