"""Tests for Tailscale enrolment in infra/scripts/dalston-aws.

GPU workers join as ephemeral nodes named after their EC2 instance ID and
log out on shutdown, so dead workers neither pile up in the tailnet nor
collide by name with a worker that is still shutting down.

Besides checking the rendered cloud-init text, these tests run the
rendered join script against stub `curl`, `aws` and `tailscale` commands.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import types
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "infra" / "scripts" / "dalston-aws"
INSTANCE_ID = "i-0123456789abcdef0"


def _load_dalston_aws():
    loader = SourceFileLoader("dalston_aws_tailscale_under_test", str(SCRIPT_PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec and spec.loader, f"could not load {SCRIPT_PATH}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def daws():
    return _load_dalston_aws()


# ---------------------------------------------------------------------------
# Hostnames
# ---------------------------------------------------------------------------


class TestGpuHostname:
    def test_appends_instance_id(self, daws) -> None:
        assert (
            daws.gpu_ts_hostname("nemo-pyannote", INSTANCE_ID)
            == "dalston-gpu-nemo-pyannote-i-0123456789abcdef0"
        )

    def test_replicas_of_one_shape_get_distinct_names(self, daws) -> None:
        a = daws.gpu_ts_hostname("pyannote", "i-0aaaaaaaaaaaaaaaa")
        b = daws.gpu_ts_hostname("pyannote", "i-0bbbbbbbbbbbbbbbb")
        assert a != b

    def test_long_shape_still_fits_one_dns_label(self, daws) -> None:
        name = daws.gpu_ts_hostname(
            "faster-whisper-pyannote-vllm-asr-hf-asr", INSTANCE_ID
        )
        assert len(name) <= 63
        assert name.endswith(f"-{INSTANCE_ID}")
        assert "--" not in name


# ---------------------------------------------------------------------------
# Rendered cloud-init
# ---------------------------------------------------------------------------


class TestCloudInitBlock:
    def test_gpu_block_logs_out_only_when_ephemeral(self, daws) -> None:
        block = daws._tailscale_cloud_init_block("dalston-gpu-onnx", gpu_worker=True)
        assert (
            "ExecStop=-/bin/sh -c 'if [ -f /var/lib/dalston-tailscale-ephemeral ]; "
            "then /usr/bin/tailscale logout; fi'"
        ) in block
        # Started through systemd so ExecStop also runs on the first boot.
        assert "systemctl start dalston-tailscale.service" in block

    def test_fixed_name_hosts_keep_their_session(self, daws) -> None:
        block = daws._tailscale_cloud_init_block("dalston-control-plane")
        assert "tailscale logout" not in block
        assert "/dalston/gpu/tailscale-auth-key" not in block
        assert "\n/usr/local/bin/dalston-tailscale-join.sh\n" in block

    def test_gpu_user_data_uses_gpu_mode(self, daws) -> None:
        ud = daws.generate_gpu_worker_user_data("bucket", "eu-west-2", "onnx", ["onnx"])
        assert 'TS_BASE="dalston-gpu-onnx"' in ud
        assert "/dalston/gpu/tailscale-auth-key" in ud
        assert "tailscale logout" in ud

    def test_single_engine_user_data_keeps_fixed_name(self, daws) -> None:
        ud = daws.generate_single_engine_user_data(
            "onnx", "eu-west-2", "dalston-engine-onnx"
        )
        assert 'TS_BASE="dalston-engine-onnx"' in ud
        assert "tailscale logout" not in ud
        assert "/dalston/gpu/tailscale-auth-key" not in ud

    @pytest.mark.parametrize("marker_exists", [True, False])
    def test_stop_hook_logs_out_only_with_marker(
        self, daws, marker_exists, tmp_path
    ) -> None:
        if shutil.which("sh") is None:
            pytest.skip("sh not available")
        block = daws._tailscale_cloud_init_block("dalston-gpu-onnx", gpu_worker=True)
        line = next(ln for ln in block.splitlines() if ln.startswith("ExecStop="))
        snippet = line.split("-c '", 1)[1].rsplit("'", 1)[0]
        marker = tmp_path / "marker"
        called = tmp_path / "logged-out"
        fake = tmp_path / "tailscale"
        fake.write_text(f"#!/bin/sh\ntouch {called}\n")
        fake.chmod(0o755)
        if marker_exists:
            marker.write_text("")
        snippet = snippet.replace(daws.GPU_TS_EPHEMERAL_MARKER, str(marker)).replace(
            "/usr/bin/tailscale", str(fake)
        )
        subprocess.run(["sh", "-c", snippet], check=True)
        assert called.exists() is marker_exists

    @pytest.mark.parametrize("gpu_worker", [True, False])
    def test_rendered_block_is_valid_bash(self, daws, gpu_worker, tmp_path) -> None:
        if shutil.which("bash") is None:
            pytest.skip("bash not available")
        script = tmp_path / "block.sh"
        script.write_text(
            daws._tailscale_cloud_init_block("dalston-x", gpu_worker=gpu_worker)
        )
        proc = subprocess.run(["bash", "-n", str(script)], capture_output=True)
        assert proc.returncode == 0, proc.stderr


# ---------------------------------------------------------------------------
# Join script behaviour against stubs
# ---------------------------------------------------------------------------

CURL_STUB = r"""#!/bin/bash
echo "curl $*" >> "$STUB_LOG"
case "$*" in
  *api/token*) echo TOKEN ;;
  *placement/region*) echo eu-west-2 ;;
  *meta-data/instance-id*)
    [ -n "$STUB_INSTANCE_ID" ] || exit 22
    echo "$STUB_INSTANCE_ID"
    ;;
  *"-X DELETE"*) exit 0 ;;
  *tailnet/-/devices*)
    prev=""
    for a in "$@"; do
      [ "$prev" = "-o" ] && out="$a"
      prev="$a"
    done
    printf '%s' "$STUB_DEVICES" > "$out"
    printf '%s' "$STUB_API_CODE"
    ;;
esac
"""

# Mirrors the AWS CLI: a missing parameter is an error naming
# ParameterNotFound; STUB_SSM_GPU_ERROR simulates any other failure.
AWS_STUB = r"""#!/bin/bash
prev=""
for a in "$@"; do
  [ "$prev" = "--name" ] && name="$a"
  prev="$a"
done
case "$name" in
  /dalston/gpu/tailscale-auth-key)
    if [ -n "$STUB_SSM_GPU_ERROR" ]; then
      echo "An error occurred ($STUB_SSM_GPU_ERROR) when calling GetParameter" >&2
      exit 254
    fi
    value="$STUB_SSM_GPU"
    ;;
  /dalston/tailscale-auth-key) value="$STUB_SSM_SHARED" ;;
  /dalston/tailscale-api-key) value="$STUB_SSM_API" ;;
esac
if [ -z "$value" ]; then
  echo "An error occurred (ParameterNotFound) when calling GetParameter" >&2
  exit 254
fi
echo "$value"
"""

# Logs `up` with the key file's content in place of `--auth-key=file:...`,
# so tests can assert on the key used; the raw argv goes to $STUB_LOG.argv.
TAILSCALE_STUB = r"""#!/bin/bash
echo "tailscale $*" >> "$STUB_LOG.argv"
line="tailscale"
for a in "$@"; do
  case "$a" in
    --auth-key=file:*) a="--authkey=$(cat "${a#--auth-key=file:}")" ;;
  esac
  line="$line $a"
done
echo "$line" >> "$STUB_LOG"
[ "$1" = "status" ] && exit 1
[ "$1" = "up" ] && exit "${STUB_UP_RC:-0}"
exit 0
"""

RUNNING_STATUS_STUB = r"""#!/bin/bash
echo "tailscale $*" >> "$STUB_LOG"
[ "$1" = "status" ] && echo '{"BackendState": "Running"}'
exit 0
"""

LONG_AGO = "2026-01-01T00:00:00Z"


def _join_script(block: str) -> str:
    return block.split("<< 'TSEOF'\n", 1)[1].split("\nTSEOF\n", 1)[0] + "\n"


@pytest.fixture
def run_join(daws, tmp_path):
    if shutil.which("bash") is None:
        pytest.skip("bash not available")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    marker = tmp_path / "ephemeral-marker"

    def run(
        *,
        gpu_worker: bool = True,
        base: str = "dalston-gpu-nemo-pyannote",
        gpu_key: str = "",
        gpu_key_error: str = "",
        shared_key: str = "tskey-auth-shared",
        api_key: str = "",
        devices: object = None,
        api_code: str = "200",
        instance_id: str = INSTANCE_ID,
        already_running: bool = False,
        up_rc: str = "0",
    ) -> tuple[subprocess.CompletedProcess, list[str]]:
        for name, body in (
            ("curl", CURL_STUB),
            ("aws", AWS_STUB),
            ("tailscale", RUNNING_STATUS_STUB if already_running else TAILSCALE_STUB),
        ):
            stub = bin_dir / name
            stub.write_text(body)
            stub.chmod(0o755)
        script = tmp_path / "join.sh"
        script.write_text(
            _join_script(daws._tailscale_cloud_init_block(base, gpu_worker=gpu_worker))
        )
        log = tmp_path / "calls.log"
        log.write_text("")
        if isinstance(devices, str):
            devices_body = devices
        else:
            devices_body = json.dumps({"devices": devices or []})
        env = {
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "STUB_LOG": str(log),
            "STUB_INSTANCE_ID": instance_id,
            "STUB_SSM_GPU": gpu_key,
            "STUB_SSM_GPU_ERROR": gpu_key_error,
            "STUB_SSM_SHARED": shared_key,
            "STUB_SSM_API": api_key,
            "STUB_DEVICES": devices_body,
            "STUB_API_CODE": api_code,
            "DALSTON_TS_RETRY_SLEEP": "0",
            "STUB_UP_RC": up_rc,
            "DALSTON_TS_EPHEMERAL_MARKER": str(marker),
        }
        proc = subprocess.run(
            ["bash", str(script)], env=env, capture_output=True, text=True, timeout=60
        )
        return proc, log.read_text().splitlines()

    run.marker = marker
    return run


def _up_call(calls: list[str]) -> str:
    ups = [c for c in calls if c.startswith("tailscale up ")]
    assert len(ups) == 1, calls
    return ups[0]


class TestJoinScript:
    def test_oauth_client_secret_joins_ephemeral_and_tagged(self, run_join) -> None:
        proc, calls = run_join(gpu_key="tskey-client-abc")
        assert proc.returncode == 0, proc.stderr
        assert _up_call(calls) == (
            "tailscale up --timeout=60s "
            "--authkey=tskey-client-abc?ephemeral=true&preauthorized=true "
            f"--hostname=dalston-gpu-nemo-pyannote-{INSTANCE_ID} "
            "--reset --advertise-tags=tag:dalston-gpu"
        )
        assert run_join.marker.exists()

    def test_oauth_secret_options_are_replaced_with_required_ones(
        self, run_join
    ) -> None:
        proc, calls = run_join(gpu_key="tskey-client-abc?ephemeral=false")
        assert proc.returncode == 0, proc.stderr
        assert (
            "--authkey=tskey-client-abc?ephemeral=true&preauthorized=true "
            in _up_call(calls)
        )

    def test_failed_join_exits_nonzero_and_leaves_no_marker(self, run_join) -> None:
        proc, calls = run_join(gpu_key="tskey-client-abc", up_rc="1")
        assert proc.returncode != 0
        assert len([c for c in calls if c.startswith("tailscale up ")]) == 5
        assert not run_join.marker.exists()

    def test_key_is_passed_by_file_not_on_the_command_line(
        self, run_join, tmp_path
    ) -> None:
        proc, _calls = run_join(gpu_key="tskey-client-abc")
        assert proc.returncode == 0, proc.stderr
        argv = (tmp_path / "calls.log.argv").read_text()
        assert "--auth-key=file:" in argv
        assert "tskey-client-abc" not in argv
        key_file = argv.split("--auth-key=file:", 1)[1].split()[0]
        assert not Path(key_file).exists()

    def test_tagged_auth_key_is_used_as_is(self, run_join) -> None:
        proc, calls = run_join(gpu_key="tskey-auth-gpu")
        assert proc.returncode == 0, proc.stderr
        assert _up_call(calls) == (
            "tailscale up --timeout=60s --authkey=tskey-auth-gpu "
            f"--hostname=dalston-gpu-nemo-pyannote-{INSTANCE_ID} --reset"
        )
        assert run_join.marker.exists()

    def test_missing_gpu_key_falls_back_to_shared_key_loudly(self, run_join) -> None:
        run_join.marker.write_text("")  # left by an earlier ephemeral join
        proc, calls = run_join(gpu_key="")
        assert proc.returncode == 0, proc.stderr
        assert "--authkey=tskey-auth-shared " in _up_call(calls)
        assert "/dalston/gpu/tailscale-auth-key is not set" in proc.stderr
        # A shared-key node keeps its session: the stop hook must not log out.
        assert not run_join.marker.exists()

    def test_unreadable_gpu_key_fails_instead_of_using_shared_key(
        self, run_join
    ) -> None:
        proc, calls = run_join(gpu_key="tskey-client-abc", gpu_key_error="AccessDenied")
        assert proc.returncode != 0
        assert "could not read /dalston/gpu/tailscale-auth-key" in proc.stderr
        assert not any(c.startswith("tailscale up") for c in calls)

    def test_missing_instance_id_fails_the_join(self, run_join) -> None:
        proc, calls = run_join(gpu_key="tskey-client-abc", instance_id="")
        assert proc.returncode != 0
        assert "could not read the EC2 instance ID" in proc.stderr
        assert not any(c.startswith("tailscale up") for c in calls)

    def test_already_connected_node_is_left_alone(self, run_join) -> None:
        proc, calls = run_join(gpu_key="tskey-client-abc", already_running=True)
        assert proc.returncode == 0, proc.stderr
        assert not any(c.startswith("tailscale up") for c in calls)

    def test_control_plane_keeps_fixed_name_and_shared_key(self, run_join) -> None:
        proc, calls = run_join(gpu_worker=False, base="dalston-control-plane")
        assert proc.returncode == 0, proc.stderr
        assert _up_call(calls) == (
            "tailscale up --timeout=60s --authkey=tskey-auth-shared --hostname=dalston-control-plane"
        )
        assert not run_join.marker.exists()

    def test_no_auth_key_at_all_warns_without_joining(self, run_join) -> None:
        proc, calls = run_join(gpu_worker=False, base="dalston-x", shared_key="")
        assert proc.returncode == 0, proc.stderr
        assert "No Tailscale auth key in SSM" in proc.stdout
        assert not any(c.startswith("tailscale up") for c in calls)

    def test_gpu_cleanup_removes_only_its_own_earlier_registration(
        self, run_join
    ) -> None:
        """Fixture uses the real devices API shape: `connectedToControl` and
        `lastSeen` (omitted while connected). There is no `online` field."""
        own = f"dalston-gpu-nemo-{INSTANCE_ID}"
        gone = {"connectedToControl": False, "lastSeen": LONG_AGO}
        devices = [
            # This instance's own earlier registration: remove.
            {"nodeId": "n-self", "hostname": own, **gone},
            # Own name but reported connected, or liveness unknown: keep.
            {"nodeId": "n-self-live", "hostname": own, "connectedToControl": True},
            {"nodeId": "n-self-unknown", "hostname": own},
            # Workers under the old shared shape name, stopped or live: keep.
            # A stopped one resumes its registration on start.
            {"nodeId": "n-old", "hostname": "dalston-gpu-nemo", **gone},
            {
                "nodeId": "n-live-old",
                "hostname": "dalston-gpu-nemo",
                "connectedToControl": True,
            },
            # Another worker of this shape, stopped long ago: keep.
            {
                "nodeId": "n-sibling",
                "hostname": "dalston-gpu-nemo-i-0aaaaaaaaaaaaaaaa",
                **gone,
            },
        ]
        proc, calls = run_join(
            base="dalston-gpu-nemo",
            gpu_key="tskey-client-abc",
            api_key="tskey-api-x",
            devices=devices,
        )
        assert proc.returncode == 0, proc.stderr
        deleted = {c.rsplit("/", 1)[1] for c in calls if "-X DELETE" in c}
        assert deleted == {"n-self"}

    def test_fixed_name_host_reclaims_its_name_from_a_just_stopped_node(
        self, run_join
    ) -> None:
        """A control plane relaunched minutes after termination must still
        become `dalston-control-plane`, not `-1`: workers dial that name."""
        devices = [
            {
                "nodeId": "n-prev",
                "hostname": "dalston-control-plane",
                "connectedToControl": False,
                "lastSeen": "2999-01-01T00:00:00Z",
            },
            {
                "nodeId": "n-live",
                "hostname": "dalston-control-plane",
                "connectedToControl": True,
            },
        ]
        proc, calls = run_join(
            gpu_worker=False,
            base="dalston-control-plane",
            api_key="tskey-api-x",
            devices=devices,
        )
        assert proc.returncode == 0, proc.stderr
        deleted = {c.rsplit("/", 1)[1] for c in calls if "-X DELETE" in c}
        assert deleted == {"n-prev"}

    def test_rejected_api_key_warns_but_still_joins(self, run_join) -> None:
        proc, calls = run_join(
            gpu_key="tskey-client-abc", api_key="tskey-api-expired", api_code="401"
        )
        assert proc.returncode == 0, proc.stderr
        assert "Tailscale API returned 401" in proc.stderr
        assert not any("-X DELETE" in c for c in calls)
        _up_call(calls)

    def test_unparseable_device_list_warns_but_still_joins(self, run_join) -> None:
        proc, calls = run_join(
            gpu_key="tskey-client-abc", api_key="tskey-api-x", devices="<html>"
        )
        assert proc.returncode == 0, proc.stderr
        assert "could not parse the Tailscale device list" in proc.stderr
        assert not any("-X DELETE" in c for c in calls)
        _up_call(calls)


# ---------------------------------------------------------------------------
# Launcher side: waiting for a peer and reconcile
# ---------------------------------------------------------------------------


def _peer(name: str, ip: str, online: bool = True) -> dict:
    return {
        "DNSName": f"{name}.tail1234.ts.net.",
        "HostName": name,
        "Online": online,
        "TailscaleIPs": [ip],
    }


class TestWaitForPeer:
    def test_true_once_peer_is_online(self, daws, monkeypatch) -> None:
        host = daws.gpu_ts_hostname("onnx", INSTANCE_ID)
        monkeypatch.setattr(
            daws, "_tailscale_peers", lambda: {"k": _peer(host, "100.64.0.9")}
        )
        assert daws._wait_for_ts_peer(host, wait_seconds=5) is True

    def test_false_when_tailscale_is_unavailable(self, daws, monkeypatch) -> None:
        monkeypatch.setattr(daws, "_tailscale_peers", lambda: None)
        assert daws._wait_for_ts_peer("dalston-gpu-x", wait_seconds=5) is False

    def test_false_on_timeout_for_offline_peer(self, daws, monkeypatch) -> None:
        host = daws.gpu_ts_hostname("onnx", INSTANCE_ID)
        polls = []

        def peers():
            polls.append(1)
            return {"k": _peer(host, "100.64.0.9", online=False)}

        clock = iter([0.0, 0.0, 10.0])
        monkeypatch.setattr(daws, "_tailscale_peers", peers)
        monkeypatch.setattr(daws.time, "monotonic", lambda: next(clock))
        monkeypatch.setattr(daws.time, "sleep", lambda _s: None)
        assert daws._wait_for_ts_peer(host, wait_seconds=5) is False
        assert polls == [1]


class TestReconcile:
    def _run(self, daws, monkeypatch, workers, peers):
        st = types.SimpleNamespace(gpu_workers=workers, key_name="k")
        saved, targets = [], []
        monkeypatch.setattr(daws, "require_state", lambda: st)
        monkeypatch.setattr(daws, "save_state", lambda s: saved.append(s))
        monkeypatch.setattr(daws, "_tailscale_peers", lambda: peers)
        monkeypatch.setattr(
            daws,
            "_write_gpu_prometheus_targets",
            lambda ws, key_name="": targets.append(list(ws)),
        )
        daws.cmd_reconcile(types.SimpleNamespace())
        return saved, targets

    def test_unresolved_worker_gets_per_instance_name(self, daws, monkeypatch) -> None:
        host = daws.gpu_ts_hostname("onnx", INSTANCE_ID)
        workers = [{"name": "onnx", "hostname": "", "instance_id": INSTANCE_ID}]
        saved, targets = self._run(
            daws, monkeypatch, workers, {"k": _peer(host, "100.64.0.9")}
        )
        assert workers[0]["hostname"] == host
        assert saved and targets

    def test_resolved_workers_still_refresh_prometheus_targets(
        self, daws, monkeypatch
    ) -> None:
        host = daws.gpu_ts_hostname("onnx", INSTANCE_ID)
        workers = [{"name": "onnx", "hostname": host, "instance_id": INSTANCE_ID}]
        saved, targets = self._run(
            daws, monkeypatch, workers, {"k": _peer(host, "100.64.0.9")}
        )
        assert not saved
        assert len(targets) == 1

    def test_legacy_worker_resolves_from_fixed_name_peer(
        self, daws, monkeypatch
    ) -> None:
        workers = [{"name": "onnx", "hostname": "", "instance_id": INSTANCE_ID}]
        saved, targets = self._run(
            daws,
            monkeypatch,
            workers,
            {"k": _peer("dalston-gpu-onnx-1", "100.64.0.9")},
        )
        assert workers[0]["hostname"] == "dalston-gpu-onnx-1"
        assert saved and targets

    def test_follows_a_worker_whose_node_got_a_dns_suffix(
        self, daws, monkeypatch
    ) -> None:
        host = daws.gpu_ts_hostname("onnx", INSTANCE_ID)
        workers = [{"name": "onnx", "hostname": host, "instance_id": INSTANCE_ID}]
        suffixed = _peer(host, "100.64.0.9")
        suffixed["DNSName"] = f"{host}-1.tail1234.ts.net."
        saved, targets = self._run(
            daws,
            monkeypatch,
            workers,
            {"old": _peer(host, "100.64.0.8", online=False), "new": suffixed},
        )
        assert workers[0]["hostname"] == f"{host}-1"
        assert saved and targets
