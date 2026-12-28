"""Start one agent by hand: python -m commiteam.runner --config FILE ROLE TASK."""

import argparse
import logging
from pathlib import Path

from commiteam.runner.run import run


def main() -> int:
    parser = argparse.ArgumentParser(prog="commiteam.runner")
    parser.add_argument("--config", type=Path, required=True, help="config.yaml")
    parser.add_argument("role")
    parser.add_argument("task")
    parser.add_argument("--base", default="main", help="branch to start from")
    args = parser.parse_args()
    # The log goes to stderr, the artifact to stdout.
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%d.%m %H:%M:%S",
    )
    artifact = run(args.role, args.task, config_file=args.config, base_ref=args.base)
    print(artifact.model_dump_json(indent=2))
    return 0 if artifact.status == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
