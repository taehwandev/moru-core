from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

from figma_util import _MISSING_FILE_KEY, _MISSING_NODE_ID, _probe, slugify


_DEFAULT_WORK_DIR_NAME = ".figma-handoff-work"


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_figma_policy(operation: str, payload: dict[str, Any], fallback: dict[str, Any], *,
                        native: bool = True) -> dict[str, Any]:
    if not native:
        return fallback
    scripts_dir = str(Path(__file__).resolve().parents[1])
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    try:
        from support.native_probe_transport import NativeProbe
    except ImportError:
        return fallback
    if not NativeProbe.available():
        return fallback
    try:
        json.dumps(payload, allow_nan=False)
    except (TypeError, ValueError):
        return fallback
    reply = NativeProbe.request("--completion-probe", operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _validate_cli_args_policy_python(payload: dict[str, Any]) -> dict[str, Any]:
    mode = "dry_run" if payload["dry_run"] else "extract"
    fail = lambda msg: {"valid": False, "error": msg, "exit_code": 2, "execution_mode": mode}
    scale = float(payload["scale"])
    if not math.isfinite(scale) or not 0.01 <= scale <= 4.0:
        return fail("--scale must be between 0.01 and 4.0.")
    if int(payload["timeout"]) <= 0:
        return fail("--timeout must be greater than zero.")
    if int(payload["max_flow_depth"]) < 0:
        return fail("--max-flow-depth must not be negative.")
    if payload["max_assets"] is not None and int(payload["max_assets"]) < 0:
        return fail("--max-assets must not be negative.")
    if payload["format"] not in ("png", "jpg", "svg", "pdf"):
        return fail("Unsupported rendered asset format.")
    token_env = payload["token_env"]
    if not token_env or any(c == "=" or c.isspace() or ord(c) < 32 or ord(c) == 127 for c in token_env):
        return fail("--token-env must name an environment variable.")
    if not payload["dry_run"] and not payload["has_token"]:
        return fail(f"Set {token_env} before running this command.")
    return {"valid": True, "error": None, "exit_code": 0, "execution_mode": mode}


def _validate_cli_args_policy(payload: dict[str, Any], *, native: bool = True) -> dict[str, Any]:
    return _exact_figma_policy(
        "figma-cli-validate-args", payload, _validate_cli_args_policy_python(payload), native=native,
    )


class FigmaCliArguments:
    """Own argument parsing, semantic bounds, and dry-run projection."""

    def __init__(self, argv: list[str] | None) -> None:
        self.values = self._parser().parse_args(argv)
        self.error = self._validate()

    def output_dir(self, node_id: str) -> Path:
        name = slugify((self.values.name or "").strip() or f"node-{node_id.replace(':', '-')}")
        return self._output_base() / name

    def _output_base(self) -> Path:
        return Path(self.values.out).expanduser() if self.values.out else Path.cwd() / _DEFAULT_WORK_DIR_NAME

    def native_plan(self) -> str | None:
        if _probe is None:
            return None
        try:
            base = str(self._output_base())
        except (OSError, RuntimeError, ValueError):
            # The original path reports target errors before preparing its output directory.
            return None
        args = self.values
        receipt = _probe("figma-plan", {
            "url": args.url, "file_key": args.file_key, "node_id": args.node_id, "name": args.name,
            "output_base": base, "images": not args.no_images, "format": args.format, "scale": args.scale,
            "max_flow_depth": args.max_flow_depth, "timeout": args.timeout,
            "export_assets": args.export_assets, "max_assets": args.max_assets,
        }, __file__)
        if type(receipt) is dict:
            if set(receipt) == {"stdout"} and type(receipt["stdout"]) is str:
                return receipt["stdout"]
            if (set(receipt) == {"error"} and type(receipt["error"]) is str
                    and receipt["error"] in (_MISSING_FILE_KEY, _MISSING_NODE_ID)):
                raise ValueError(receipt["error"])
        return None

    def print_plan(self, file_key: str, node_id: str, output_dir: Path) -> None:
        plan: dict[str, Any] = {
            "fileKey": file_key,
            "startNodeId": node_id,
            "outputDir": str(output_dir),
            "images": not self.values.no_images,
            "format": self.values.format,
            "scale": self.values.scale,
            "maxFlowDepth": self.values.max_flow_depth,
            "timeout": self.values.timeout,
            "exportAssets": self.values.export_assets,
            "maxAssets": self.values.max_assets,
        }
        print(json.dumps(plan, ensure_ascii=False, indent=2))

    def _validate(self) -> str | None:
        return _validate_cli_args_policy({
            "scale": self.values.scale, "timeout": self.values.timeout,
            "max_flow_depth": self.values.max_flow_depth, "max_assets": self.values.max_assets,
            "format": self.values.format, "token_env": self.values.token_env,
            "dry_run": True, "has_token": True,
        }, native=False)["error"]

    @staticmethod
    def _parser() -> argparse.ArgumentParser:
        parser = argparse.ArgumentParser(description="Create a portable Figma handoff bundle.")
        parser.add_argument("--url")
        parser.add_argument("--file-key")
        parser.add_argument("--node-id")
        parser.add_argument("--name")
        parser.add_argument("--out")
        parser.add_argument("--token-env", default="FIGMA_TOKEN")
        parser.add_argument("--format", default="png", choices=["png", "jpg", "svg", "pdf"])
        parser.add_argument("--scale", default=2.0, type=float)
        parser.add_argument("--max-flow-depth", default=4, type=int)
        parser.add_argument("--timeout", default=60, type=int)
        parser.add_argument("--no-images", action="store_true")
        parser.add_argument("--include-image-fills", action="store_true")
        parser.add_argument("--export-assets", action="store_true")
        parser.add_argument("--max-assets", type=int, default=None)
        parser.add_argument("--dry-run", action="store_true")
        return parser
