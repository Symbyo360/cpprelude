"""Isolated entry point for the Ergo Actions workflow."""

import os
import sys
from pathlib import Path

# Python -I ignores the working directory and PYTHONPATH. Load only these peer modules.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from agent_common import AgentFailure, aws_configuration, dispatch, load_json


def main(args):
    try:
        if args == ["preflight"]:
            profile, _ = dispatch(os.environ, load_json(os.environ["GITHUB_EVENT_PATH"], 256 * 1024))
            aws_configuration(profile, os.environ)
            return 0
        if len(args) == 3 and args[0] == "infer":
            from agent_inference import main as infer
            return infer(*args[1:])
        if len(args) == 2 and args[0] in ("prepare", "publish"):
            from agent_github import main as github
            github(*args)
            return 0
        raise AgentFailure("invalid_arguments")
    except AgentFailure as failure:
        print(f"Ergo agent failed: {failure}")
    except Exception:
        print("Ergo agent failed: unexpected_failure")
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
