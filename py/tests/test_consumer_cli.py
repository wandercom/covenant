"""Consumer contract for the installed covenant-validate command.

Run python -m pytest py/tests/test_consumer_cli.py with the Python environment
that has the wheel and its validation dependencies installed. The subprocess
cases also require Bash and Ruby.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sysconfig

import pytest


ROOT = Path(__file__).resolve().parents[2]
EXPORTED = ROOT / "contracts" / "reeve.baton.event.shape.json"


def run(argv, cwd, env, data=b""):
    return subprocess.run(
        argv, input=data, capture_output=True, cwd=cwd, env=env, timeout=30
    )


@pytest.fixture
def consumer(tmp_path):
    scripts = sysconfig.get_path("scripts")
    env = {
        "HOME": str(tmp_path),
        "PATH": os.pathsep.join((scripts, os.defpath)),
        "PYTHONNOUSERSITE": "1",
        "PYTHONIOENCODING": "utf-8",
    }
    return Path(scripts) / "covenant-validate", env


def expect(result, status, exit_code):
    # The contract permits diagnostic fields. Consumers rely on this one field,
    # the process status, and stdout being exactly one JSON object.
    assert result.returncode == exit_code, (result.returncode, result.stdout, result.stderr)
    body = json.loads(result.stdout.decode("utf-8"))
    assert isinstance(body, dict), body
    assert body["status"] == status, body


def write_envelope(tmp_path, **shapes):
    path = tmp_path / "local envelope.json"
    path.write_text(json.dumps({"contract_id": "sample.quantity", **shapes}), encoding="utf-8")
    return path


def caller_runtime(name):
    executable = shutil.which(name)
    if executable is None:
        pytest.skip(f"The {name} consumer case requires {name} on PATH")
    return executable


def test_bash_pipe_validates_the_real_export(consumer, tmp_path):
    """A missing entry point, rejected exporter dialect or ignored minimum breaks the pipe."""
    cli, env = consumer
    bash = caller_runtime("bash")
    artifact = tmp_path / EXPORTED.name
    shutil.copyfile(EXPORTED, artifact)
    event = {
        "event_id": "00000000-0000-4000-8000-000000000001",
        "schema_version": 1,
        "event_type": "sample.measured",
        "occurred_at": "2001-01-01T00:00:00Z",
        "payload": {"quantity": 8, "note": "snow"},
    }
    # The minimum is an assertion. The uuid and date-time formats are annotations.
    for changes, status, code in [
        ({}, "valid", 0),
        ({"schema_version": 0}, "invalid", 1),
        ({"event_id": "sample-id", "occurred_at": "sample-time"}, "valid", 0),
    ]:
        result = run(
            [
                bash, "-o", "pipefail", "-c",
                'printf "%s" "$1" | "$2" "$3" request',
                "consumer", json.dumps(event | changes), cli, artifact,
            ],
            tmp_path, env,
        )
        expect(result, status, code)


def test_ruby_file_consumer_selects_the_requested_shape(consumer, tmp_path):
    """A caller gets opposite decisions for the same file under disjoint shapes."""
    cli, env = consumer
    ruby = caller_runtime("ruby")
    envelope = write_envelope(tmp_path, request={"type": "integer"}, response={"type": "string"})
    instance = tmp_path / "sample text.json"
    instance.write_text('"雪"', encoding="utf-8")
    # Ruby consumes the executable's stdout and exit status through Open3.
    # Empty stdin also distinguishes file input from a consumer that always reads stdin.
    script = """
        output, errors, status = Open3.capture3(*ARGV)
        warn errors unless errors.empty?
        puts JSON.generate([JSON.parse(output).fetch("status"), status.exitstatus])
    """
    for side, expected in [("response", ["valid", 0]), ("request", ["invalid", 1])]:
        result = run(
            [
                ruby, "-rjson", "-ropen3", "-e", script,
                cli, envelope, side, instance,
            ],
            tmp_path, env,
        )
        assert result.returncode == 0, (result.stdout, result.stderr)
        assert json.loads(result.stdout) == expected


@pytest.mark.parametrize(
    "data, status, code",
    [
        pytest.param(b"null", "valid", 0, id="valid-json-null"),
        pytest.param(b'"\xff"', "error", 2, id="invalid-utf8-inside-json-string"),
        pytest.param('"snow"'.encode("utf-16"), "error", 2, id="valid-json-wrong-encoding"),
        pytest.param(b"1 2", "error", 2, id="two-json-values"),
        pytest.param(b"NaN", "error", 2, id="non-json-number"),
        pytest.param(b"", "error", 2, id="empty-stream"),
    ],
)
def test_explicit_stdin_requires_one_utf8_json_instance(consumer, tmp_path, data, status, code):
    """Even an unconstrained shape must distinguish unreadable input from a valid value."""
    cli, env = consumer
    envelope = write_envelope(tmp_path, request={})
    argv = [cli, envelope, "request", "-"]
    expect(run(argv, tmp_path, env, data), status, code)


@pytest.mark.parametrize(
    "contents",
    [
        pytest.param(b"{", id="malformed-envelope-json"),
        pytest.param(b'[]', id="non-object-envelope"),
        pytest.param(b'{"request": {}}', id="missing-contract-id"),
        pytest.param(b'{"contract_id": "", "request": {}}', id="empty-contract-id"),
        pytest.param(b'{"contract_id": 8, "request": {}}', id="non-string-contract-id"),
        pytest.param(b'{"contract_id": "sample", "response": {}}', id="missing-request"),
        pytest.param(
            b'{"contract_id": "sample", "request": {"type": "quantity"}}', id="bad-schema"
        ),
    ],
)
def test_bad_or_unsupported_envelope_reports_error(consumer, tmp_path, contents):
    """A missing operation or malformed contract cannot classify an instance."""
    cli, env = consumer
    envelope = tmp_path / "local.json"
    envelope.write_bytes(contents)
    expect(run([cli, envelope, "request"], tmp_path, env, b"8"), "error", 2)


def test_usage_and_missing_files_report_machine_readable_errors(consumer, tmp_path):
    """Argument parsing and file-open failures still reach the CLI's JSON error contract."""
    cli, env = consumer
    envelope = write_envelope(tmp_path, request={"type": "integer"})
    missing = tmp_path / "absent.json"
    for args in ([envelope, "sample"], [missing, "request"], [envelope, "request", missing]):
        expect(run([cli, *args], tmp_path, env, b"8"), "error", 2)


def test_selected_unknown_dialect_reports_unsupported(consumer, tmp_path):
    """Silently using a default dialect would classify 8 as valid on both sides."""
    cli, env = consumer
    envelope = write_envelope(
        tmp_path,
        request={"$schema": "https://json-schema.org/draft/2019-09/schema#", "type": "integer"},
        response={"$schema": "urn:example:unknown-schema-dialect", "type": "integer"},
    )
    expect(run([cli, envelope, "request"], tmp_path, env, b"8"), "valid", 0)
    expect(run([cli, envelope, "response"], tmp_path, env, b"8"), "error", 2)


def test_references_use_the_selected_schema_document(consumer, tmp_path):
    """Ignoring fragments or using a separate file as the schema changes the decision."""
    cli, env = consumer
    quantity = {"type": "integer", "minimum": 1}
    selected = {
        "$schema": "https://json-schema.org/draft/2019-09/schema#",
        "$defs": {"quantity": quantity},
        "$ref": "#/$defs/quantity",
    }
    # The unselected side is a well-formed schema. Resolving it would require
    # leaving this document, but it has no bearing on a request decision.
    separate = tmp_path / "separate.json"
    separate.write_text(json.dumps(quantity), encoding="utf-8")
    envelope = write_envelope(tmp_path, request=selected, response={"$ref": separate.as_uri()})
    for data, status, code in [(b"1", "valid", 0), (b"0", "invalid", 1)]:
        expect(run([cli, envelope, "request", "-"], tmp_path, env, data), status, code)

    # The on-disk schema exists and would accept 1. A successful resolution
    # would therefore return valid, exposing accidental external-file support.
    expect(run([cli, envelope, "response", "-"], tmp_path, env, b"1"), "error", 2)
