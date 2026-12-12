"""Consumer contract for the installed covenant-validate command.

Run with python -m pytest py/tests/test_consumer_cli.py from the checkout.
The pytest environment supplies pip, the project's setuptools build requirements
and its validation dependencies. Bash and Ruby must be installed on the host.
The package install below is local, non-editable and offline.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[2]
EXPORTED = ROOT / "contracts" / "reeve.baton.event.shape.json"


def run(argv, cwd, env, data=b""):
    return subprocess.run(
        argv, input=data, capture_output=True, cwd=cwd, env=env, timeout=30
    )


def clean_env(home):
    return {
        "HOME": str(home),
        "PATH": os.defpath,
        "PYTHONNOUSERSITE": "1",
        "PYTHONIOENCODING": "utf-8",
        "PIP_CONFIG_FILE": os.devnull,
    }


@pytest.fixture(scope="session")
def installed(tmp_path_factory):
    work = tmp_path_factory.mktemp("consumer-install")
    target = work / "installed"
    env = clean_env(work)
    # Install the checkout under test, even when an older CLI is already on PATH.
    project = next(
        (p for p in (ROOT / "py", ROOT) if (p / "pyproject.toml").is_file()),
        None,
    )
    if project is None:
        pytest.fail("The checkout has no Python package to install for the CLI tests")
    result = run(
        [
            sys.executable, "-m", "pip", "--disable-pip-version-check", "install",
            "--no-index", "--no-deps", "--no-build-isolation", "--no-cache-dir",
            "--target", str(target), str(project),
        ],
        work, env,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    return target


@pytest.fixture
def consumer(installed, tmp_path):
    env = clean_env(tmp_path)
    env["PYTHONPATH"] = str(installed)
    return installed / "bin" / "covenant-validate", env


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


def test_bash_pipe_validates_the_real_export(consumer, tmp_path):
    """A missing entry point, rejected exporter dialect or ignored minimum breaks the pipe."""
    cli, env = consumer
    artifact = tmp_path / EXPORTED.name
    shutil.copyfile(EXPORTED, artifact)
    event = {
        "event_id": "00000000-0000-4000-8000-000000000001",
        "schema_version": 1,
        "event_type": "sample.measured",
        "occurred_at": "2001-01-01T00:00:00Z",
        "payload": {"quantity": 8, "note": "snow"},
    }
    # The exported request sets schema_version.minimum to 1.
    for version, status, code in [(1, "valid", 0), (0, "invalid", 1)]:
        event["schema_version"] = version
        result = run(
            [
                shutil.which("bash") or "bash", "-o", "pipefail", "-c",
                'printf "%s" "$1" | "$2" "$3" request',
                "consumer", json.dumps(event), cli, artifact,
            ],
            tmp_path, env,
        )
        expect(result, status, code)


def test_ruby_file_consumer_selects_the_requested_shape(consumer, tmp_path):
    """A caller gets opposite decisions for the same file under disjoint shapes."""
    cli, env = consumer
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
                shutil.which("ruby") or "ruby", "-rjson", "-ropen3", "-e", script,
                cli, envelope, side, instance,
            ],
            tmp_path, env,
        )
        assert result.returncode == 0, (result.stdout, result.stderr)
        assert json.loads(result.stdout) == expected
