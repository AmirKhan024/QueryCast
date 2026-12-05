"""The deploy scripts, run for real with fake `git`, `docker` and `aws` commands."""

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SHA = "a" * 40
_spec = importlib.util.spec_from_file_location("put_groq_key", ROOT / "deploy/put_groq_key.py")
put_groq_key = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(put_groq_key)


def _bash() -> str | None:
    if sys.platform != "win32":
        return shutil.which("bash")
    git = shutil.which("git")  # Git Bash, not the WSL launcher in System32
    for parent in Path(git).parents if git else []:
        if (parent / "bin" / "bash.exe").exists():
            return str(parent / "bin" / "bash.exe")
    return None


pytestmark = pytest.mark.skipif(_bash() is None, reason="bash not available")


def _run(tmp_path, script, args=(), env=None, fakes=None):
    """Run a deploy script with shell functions standing in for external commands."""
    log = tmp_path / "calls.log"
    prelude = "".join(
        f'{name}() {{ echo "{name} $*" >> "$CALLS"; {body}; }}\nexport -f {name}\n'
        for name, body in (fakes or {}).items()
    )
    wrapper = tmp_path / "wrapper.sh"
    wrapper.write_text(f'{prelude}bash "$@"\n', encoding="utf-8", newline="\n")
    done = subprocess.run(  # noqa: S603 - our own scripts, no user input
        [_bash(), wrapper.as_posix(), (ROOT / "deploy" / script).as_posix(), *args],
        env={
            **os.environ,
            "CALLS": log.as_posix(),
            "QC_APP_DIR": tmp_path.as_posix(),
            **(env or {}),
        },
        capture_output=True,
        text=True,
        timeout=60,
    )
    calls = log.read_text(encoding="utf-8") if log.exists() else ""
    return done, calls


GIT = 'if [ "$1" = rev-parse ]; then echo 1111111111111111; fi'


def test_good_version_is_deployed(tmp_path):
    done, calls = _run(tmp_path, "server-deploy.sh", [SHA], fakes={"git": GIT, "docker": "true"})
    assert done.returncode == 0, done.stderr
    assert f"merge -q --ff-only {SHA}" in calls and "reset" not in calls
    # production caps: every compose call uses both files
    compose = [line for line in calls.splitlines() if line.startswith("docker ")]
    assert compose and all("-f docker-compose.yml -f docker-compose.prod.yml" in c for c in compose)


def test_unready_version_is_rolled_back(tmp_path):
    # the readiness check fails the first time only
    docker = 'case "$*" in *exec*) [ -f "$CALLS.ok" ] || { touch "$CALLS.ok"; return 1; } ;; esac'
    done, calls = _run(tmp_path, "server-deploy.sh", [SHA], fakes={"git": GIT, "docker": docker})
    assert done.returncode == 3, done.stderr
    assert "reset -q --hard 1111111111111111" in calls
    assert calls.count(" build -q") == 2  # new version, then the old one again


def test_failed_rollback_is_reported(tmp_path):
    done, _ = _run(tmp_path, "server-deploy.sh", [SHA], fakes={"git": GIT, "docker": "return 1"})
    assert done.returncode == 4
    assert "ROLLBACK ALSO FAILED" in done.stderr


@pytest.mark.parametrize("bad", ["main", "abc123", f"{SHA};reboot"])
def test_only_a_full_sha_is_accepted(tmp_path, bad):
    done, calls = _run(tmp_path, "server-deploy.sh", [bad], fakes={"git": GIT, "docker": "true"})
    assert done.returncode == 2 and calls == ""


def _ci(tmp_path, state, status="Success"):
    aws = (
        'case "$*" in '
        f"*describe-instances*) echo {state} ;; "
        "*send-command*) echo cmd-1 ;; "
        f"*Status*) echo {status} ;; "
        "*) echo output ;; esac"
    )
    return _run(
        tmp_path,
        "ci-deploy.sh",
        env={"INSTANCE_ID": "i-0", "SHA": SHA},
        fakes={"aws": aws, "sleep": "true"},
    )


def test_stopped_server_is_skipped_not_failed(tmp_path):
    done, calls = _ci(tmp_path, "stopped")
    assert done.returncode == 0 and "send-command" not in calls
    assert "::notice::" in done.stdout


def test_ci_job_fails_when_the_server_deploy_fails(tmp_path):
    ok, calls = _ci(tmp_path, "running")
    assert ok.returncode == 0, ok.stderr
    assert f"bash -s {SHA}" in calls
    failed, _ = _ci(tmp_path, "running", status="Failed")
    assert failed.returncode != 0


def test_server_secrets_replaces_the_key_without_printing_it(tmp_path):
    (tmp_path / ".env").write_text("A=1\nCOFFEE=old\n", encoding="utf-8", newline="\n")
    done, _ = _run(
        tmp_path,
        "server-secrets.sh",
        fakes={"aws": "echo fake_new-key123", "docker": "true"},
    )
    assert done.returncode == 0, done.stderr
    assert (tmp_path / ".env").read_text(encoding="utf-8") == "A=1\nCOFFEE=fake_new-key123\n"
    assert "fake_new-key123" not in done.stdout + done.stderr


def test_local_key_reader(tmp_path):
    env = tmp_path / ".env"
    env.write_text('X=1\nCOFFEE="gsk_abc-123"\n', encoding="utf-8")
    assert put_groq_key.read_key(env) == "gsk_abc-123"
    env.write_text("COFFEE=a b; rm -rf /\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        put_groq_key.read_key(env)


def test_services_whose_config_file_changed_are_recreated(tmp_path):
    # found live: a new Caddyfile (blocking /metrics) wasn't applied, because `up` only
    # recreates a container when its compose settings change, not the file it mounts
    git = (
        'case "$1" in rev-parse) echo 1111111111111111 ;; '
        "diff) printf 'deploy/Caddyfile\ndeploy/monitoring/alerts.yml\nsrc/x.py\n' ;; esac"
    )
    done, calls = _run(tmp_path, "server-deploy.sh", [SHA], fakes={"git": git, "docker": "true"})
    assert done.returncode == 0, done.stderr
    assert "--force-recreate caddy prometheus" in calls
    assert "config changed, recreating: caddy prometheus" in done.stdout


def test_nothing_is_recreated_when_no_config_changed(tmp_path):
    done, calls = _run(tmp_path, "server-deploy.sh", [SHA], fakes={"git": GIT, "docker": "true"})
    assert done.returncode == 0 and "--force-recreate" not in calls
