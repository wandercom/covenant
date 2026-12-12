"""Validate one JSON instance against a shape in a local Covenant envelope."""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any


_SUPPORTED_ROOT_DIALECTS = (
    "https://json-schema.org/draft/2020-12/schema",
    "https://json-schema.org/draft/2019-09/schema",
)


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # Argument errors use the same JSON output as other input errors.
        raise ValueError(message)


def _reject_constant(token: str) -> None:
    raise ValueError(f"{token} is not a JSON number")


def _finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("number exceeds the supported floating-point range")
    return value


def _read_json(path: Path | None) -> Any:
    data = sys.stdin.buffer.read() if path is None else path.read_bytes()
    return json.loads(
        data.decode("utf-8"), parse_constant=_reject_constant, parse_float=_finite_float
    )


def _validate(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    envelope = _read_json(args.envelope)
    if not isinstance(envelope, dict):
        raise ValueError("expected a Covenant envelope object")
    contract_id = envelope.get("contract_id")
    if not isinstance(contract_id, str) or not contract_id:
        raise ValueError("expected a nonempty string contract_id")
    if args.direction not in envelope:
        raise ValueError(f"envelope has no {args.direction} shape")
    schema = envelope[args.direction]

    # Match the Python loader's validator and lazy dependency loading.
    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import SchemaError
    from referencing import Registry

    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise ValueError(f"invalid {args.direction} schema: {exc.message}") from exc
    if isinstance(schema, dict) and "$schema" in schema:
        dialect = schema["$schema"]
        if dialect.removesuffix("#") not in _SUPPORTED_ROOT_DIALECTS:
            raise ValueError(f"unsupported {args.direction} schema dialect: {dialect}")
    validator = Draft202012Validator(schema, registry=Registry())
    instance = _read_json(None if args.instance == "-" else Path(args.instance))
    error = next(validator.iter_errors(instance), None)
    if error is not None:
        return {"status": "invalid", "path": list(error.absolute_path)}, 1
    return {"status": "valid"}, 0


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(prog="covenant-validate", description=__doc__, allow_abbrev=False)
    parser.add_argument("envelope", type=Path, help="local exported Covenant JSON file")
    parser.add_argument("direction", choices=("request", "response"))
    parser.add_argument("instance", nargs="?", default="-", help="JSON file (default: stdin)")
    try:
        result, code = _validate(parser.parse_args(argv))
    except Exception as exc:
        # File, decoding, dependency, schema, and resolution failures all
        # represent an unavailable result at this process boundary.
        result, code = {"status": "error", "message": str(exc)}, 2
    print(json.dumps(result))
    return code
