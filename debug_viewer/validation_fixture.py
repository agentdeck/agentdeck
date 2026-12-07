"""Controlled presentation edge cases; never evidence of a historical execution."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from build import build, demo_inputs


def export_fixture(output: Path) -> dict:
    files, _ = demo_inputs()
    record = json.loads(files["matches/match_85f7ea94.json"])
    record["match_id"] = "controlled-presentation-fixture"
    record["game"] = "ControlledPresentationFixture"
    record["metadata"]["game_version"]["declared_version"] = None
    record["metadata"]["game_config"]["config"] = {
        "zero": 0,
        "enabled": False,
        "ready": True,
        "unknown": None,
        "empty_text": "",
        "empty_list": [],
        "empty_object": {},
        "nested": {"a.b": 1, "a": {"b": 2}},
        "items": ["WAIT", "WAIT"],
        "text": "false is text\n<em>not markup</em>",
        "<img src=x onerror=alert(1)>": "escaped field name",
    }
    preparation = next(e for e in record["events"] if e["type"] == "player_handshake_complete")
    preparation["data"]["prompt_text"] = "\nPrepare\n"
    preparation["data"]["response_text"] = ""
    preparation["data"]["normalized_response"] = "OK"
    preparation["data"].pop("provider_call", None)
    record["events"] = [e for e in record["events"] if e["type"] == "gameplay"][:4]
    for index, event in enumerate(record["events"]):
        data = event["data"]
        data["turn_context"]["match_id"] = record["match_id"]
        data["turn_context"]["turn_number"] = 10 + index * 10
        interaction = data["interaction"]
        interaction.pop("provider_call", None)
        interaction.pop("usage_info", None)
        for field in ("prompt_text", "response_text"):
            if index == 0:
                interaction[field] = ""
            elif index == 1:
                interaction[field] = None
            elif index == 2:
                interaction.pop(field, None)
            else:
                interaction[field] = "\nOriginal text\n"
    record["events"][0]["data"]["state_before"] = {
        "a.b": 1,
        "a": {"b": 2},
        "items": [1, 2],
        "removed": None,
    }
    record["events"][0]["data"]["state_after"] = {
        "a.b": 3,
        "a": {"b": 4},
        "items": [2],
        "added": None,
    }
    record["events"].insert(0, preparation)
    # Include markup as data to exercise escaping while displaying generic fields.
    record["final_state"] = {"score": 0, "done": True, "<img src=x onerror=alert(1)>": "text"}
    with TemporaryDirectory(prefix="debug-fixture-") as directory:
        source = Path(directory) / "controlled.json"
        source.write_text(json.dumps(record))
        return build([source], output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    print(json.dumps(export_fixture(parser.parse_args().output)))
