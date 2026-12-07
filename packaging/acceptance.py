#!/usr/bin/env python3
"""Exercise an extracted runtime, outside the checkout, without global dev tools.

This is a developer/CI driver. Every product operation runs through the supplied
portable launcher with a restricted PATH. Bootstrap is tested separately.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import time


def run_acceptance(launcher: Path, output: Path) -> dict:
    output.mkdir(parents=True, exist_ok=False)
    env = dict(os.environ)
    for name in list(env):
        if any(token in name.upper() for token in ("API_KEY", "TOKEN", "SECRET", "CREDENTIAL")):
            env.pop(name, None)
    for name in ("VERTEX_PROJECT_ID", "VERTEX_LOCATION", "PYTHONPATH", "PYTHONHOME"):
        env.pop(name, None)
    if os.name == "nt":
        env["PATH"] = str(Path(os.environ["SystemRoot"]) / "System32")
        if launcher.suffix == ".ps1":
            prefix = [
                str(
                    Path(os.environ["SystemRoot"])
                    / "System32"
                    / "WindowsPowerShell"
                    / "v1.0"
                    / "powershell.exe"
                ),
                "-NoProfile",
                "-File",
                str(launcher),
            ]
        else:
            prefix = [str(launcher)]
    else:
        tools_dir = output / "host-tools"
        tools_dir.mkdir()
        for name in ("sh", "dirname"):
            resolved = shutil.which(name)
            if not resolved:
                raise RuntimeError(f"Required host utility unavailable: {name}")
            (tools_dir / name).symlink_to(resolved)
        env["PATH"] = str(tools_dir)
        prefix = [str(launcher)]
    for name in ("python", "python3", "pip", "pip3", "uv", "node", "npm", "git"):
        if shutil.which(name, path=env["PATH"]):
            raise AssertionError(f"Global tool still available to product: {name}")
    commands = []

    def command(label: str, args: list[str], expected: int = 0):
        start = time.monotonic()
        result = subprocess.run(
            prefix + args,
            env=env,
            cwd=output,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=180,
        )
        (output / f"{label}.stdout.log").write_text(result.stdout, encoding="utf-8")
        (output / f"{label}.stderr.log").write_text(result.stderr, encoding="utf-8")
        commands.append(
            {
                "label": label,
                "argv": prefix + args,
                "exit_code": result.returncode,
                "seconds": time.monotonic() - start,
            }
        )
        (output / "commands.json").write_text(json.dumps(commands, indent=2), encoding="utf-8")
        if (expected == 0 and result.returncode != 0) or (expected != 0 and result.returncode == 0):
            raise AssertionError(
                f"{label} unexpected exit {result.returncode}: {result.stderr[-2000:]}"
            )
        return result

    doctor = json.loads(command("doctor", ["doctor", "--json"]).stdout)
    command("readme", ["docs", "show", "README.md", "--kind", "guides"])
    command("research-guide", ["docs", "show", "docs/research-arc.md", "--kind", "guides"])
    command("spec-game", ["docs", "show", "SPEC-GAME.md"])
    reference = output / "reference"
    command("export", ["docs", "export", str(reference)])
    workspace = output / "New Game São Paulo 日本 & literal $ space"
    script = output / "new game offline.py"
    script.write_text(
        """import importlib.util, json, pathlib, runpy, shutil, socket, subprocess, sys
import ssl, sqlite3, ctypes, multiprocessing, hashlib
import openai, anthropic, ollama
from google import genai
from agentdeck.documentation import verify_documents
assert all(shutil.which(n) is None for n in ("python", "python3", "pip", "uv", "node", "npm", "git"))
subprocess.run([sys.executable, "-E", "-s", "-c", "import agentdeck"], check=True)
def denied(*args, **kwargs):
    raise AssertionError("Network is forbidden in offline acceptance")
socket.create_connection = denied
socket.socket.connect = denied
demo_path = pathlib.Path(sys.argv[1])
spec = importlib.util.spec_from_file_location("generated_demo", demo_path)
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)
# This Game module is authored after extraction, outside the installed package.
demo.GAME_SOURCE = demo.GAME_SOURCE.replace("LocalNegotiationGame", "PostInstallNegotiationGame")
demo.ASSEMBLY_SOURCE = demo.ASSEMBLY_SOURCE.replace("LocalNegotiationGame", "PostInstallNegotiationGame")
summary = demo.run_demo(pathlib.Path(sys.argv[2]), matches=3)
assert summary["complete"] and summary["record_count"] == 3
assert summary["agreement_rate"] == 1 and summary["replayed_decisions"] == 2
assert summary["provider_calls"] == 0
runpy.run_path(str(demo_path.parent / "mock_demo.py"), run_name="__main__")
built_in_records = list(pathlib.Path("agentdeck_runs/mock_demo").rglob("match_*.json"))
assert len(built_in_records) == 3
print(json.dumps({"summary": summary, "executable": sys.executable,
                  "python_version": sys.version, "built_in_records": len(built_in_records),
                  "docs": verify_documents()}, indent=2))
""",
        encoding="utf-8",
    )
    command(
        "new-game-research-offline",
        [
            "python",
            str(script),
            str(reference / "examples" / "local_first_demo.py"),
            str(workspace),
        ],
    )
    broken = output / "broken game.py"
    broken.write_text("import agentdeck_missing_game_contract_fixture\n", encoding="utf-8")
    failed = command("bad-import", ["python", str(broken)], expected=1)
    assert "agentdeck_missing_game_contract_fixture" in failed.stderr
    broken.write_text("from agentdeck import Game\nGame()\n", encoding="utf-8")
    failed = command("bad-contract", ["python", str(broken)], expected=1)
    assert "abstract" in failed.stderr
    command("recovery", ["doctor", "--json"])
    command("module-mode", ["python", "-m", "agentdeck", "docs", "list", "--json"])
    probe = output / "argument fidelity.py"
    probe.write_text(
        "import json, sys\nprint(json.dumps(sys.argv[1:], ensure_ascii=False))\n",
        encoding="utf-8",
    )
    arguments = [
        'double"quote',
        "apostrophe's",
        "",
        "$literal",
        "&",
        "trailing\\",
        'slash\\"quote',
        "日本 espaço",
    ]
    observed = command("argument-fidelity", ["python", str(probe), *arguments])
    assert json.loads(observed.stdout) == arguments
    code = "import json; print(json.dumps(" + repr(arguments) + ", ensure_ascii=False))"
    observed = command("code-argument", ["python", "-c", code])
    assert json.loads(observed.stdout) == arguments
    provider_script = output / "provider SDK smoke.py"
    shutil.copyfile(Path(__file__).with_name("provider_smoke.py"), provider_script)
    observed = command(
        "provider-sdk-mocks",
        ["python", str(provider_script), "--output", str(output / "provider-checks")],
    )
    provider_checks = json.loads(observed.stdout)
    assert provider_checks["ok"] and provider_checks["real_network_attempts"] == 0
    summary = json.loads((workspace / "summary.json").read_text(encoding="utf-8"))
    report = {
        "platform": platform.platform(),
        "launcher": str(launcher),
        "global_tools_absent": True,
        "credentials_removed": True,
        "network_guarded_during_game": True,
        "doctor": doctor,
        "summary": summary,
        "provider_checks": provider_checks,
        "commands": commands,
        "generated_source_sha256": hashlib.sha256(
            (workspace / "study" / "negotiation_game.py").read_bytes()
        ).hexdigest(),
    }
    (output / "acceptance.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launcher", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = run_acceptance(args.launcher.resolve(), args.output.resolve())
    print(
        json.dumps(
            {
                "record_count": result["summary"]["record_count"],
                "evidence": result["summary"]["evidence"],
                "output": str(args.output),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
