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
    def test_gpu_block_logs_out_on_shutdown(self, daws) -> None:
        block = daws._tailscale_cloud_init_block("dalston-gpu-onnx", gpu_worker=True)
        assert "ExecStop=-/usr/bin/tailscale logout" in block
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
        assert "ExecStop=-/usr/bin/tailscale logout" in ud


# ---------------------------------------------------------------------------
# Join script behaviour against stubs
# ---------------------------------------------------------------------------

CURL_STUB = r"""#!/bin/bash
echo "curl $*" >> "$STUB_LOG"
case "$*" in
  *api/token*) echo TOKEN ;;
  *placement/region*) echo eu-west-2 ;;
  *meta-data/instance-id*) echo "$STUB_INSTANCE_ID" ;;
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

AWS_STUB = r"""#!/bin/bash
prev=""
for a in "$@"; do
  [ "$prev" = "--name" ] && name="$a"
  prev="$a"
done
case "$name" in
  /dalston/gpu/tailscale-auth-key) value="$STUB_SSM_GPU" ;;
  /dalston/tailscale-auth-key) value="$STUB_SSM_SHARED" ;;
  /dalston/tailscale-api-key) value="$STUB_SSM_API" ;;
esac
[ -n "$value" ] || exit 254
echo "$value"
"""

TAILSCALE_STUB = r"""#!/bin/bash
echo "tailscale $*" >> "$STUB_LOG"
[ "$1" = "status" ] && exit 1
exit 0
"""


def _join_script(block: str) -> str:
    return block.split("<< 'TSEOF'\n", 1)[1].split("\nTSEOF\n", 1)[0] + "\n"


@pytest.fixture
def run_join(daws, tmp_path):
    if shutil.which("bash") is None:
        pytest.skip("bash not available")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (
        ("curl", CURL_STUB),
        ("aws", AWS_STUB),
        ("tailscale", TAILSCALE_STUB),
    ):
        stub = bin_dir / name
        stub.write_text(body)
        stub.chmod(0o755)

    def run(
        *,
        gpu_worker: bool = True,
        base: str = "dalston-gpu-nemo-pyannote",
        gpu_key: str = "",
        shared_key: str = "tskey-auth-shared",
        api_key: str = "",
        devices: list[dict] | None = None,
        api_code: str = "200",
    ) -> tuple[subprocess.CompletedProcess, list[str]]:
        script = tmp_path / "join.sh"
        script.write_text(
            _join_script(daws._tailscale_cloud_init_block(base, gpu_worker=gpu_worker))
        )
        log = tmp_path / "calls.log"
        log.write_text("")
        env = {
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "STUB_LOG": str(log),
            "STUB_INSTANCE_ID": INSTANCE_ID,
            "STUB_SSM_GPU": gpu_key,
            "STUB_SSM_SHARED": shared_key,
            "STUB_SSM_API": api_key,
            "STUB_DEVICES": json.dumps({"devices": devices or []}),
            "STUB_API_CODE": api_code,
        }
        proc = subprocess.run(
            ["bash", str(script)], env=env, capture_output=True, text=True, timeout=30
        )
        return proc, log.read_text().splitlines()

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
            "tailscale up "
            "--authkey=tskey-client-abc?ephemeral=true&preauthorized=true "
            f"--hostname=dalston-gpu-nemo-pyannote-{INSTANCE_ID} "
            "--advertise-tags=tag:dalston-gpu"
        )

    def test_tagged_auth_key_is_used_as_is(self, run_join) -> None:
        proc, calls = run_join(gpu_key="tskey-auth-gpu")
        assert proc.returncode == 0, proc.stderr
        assert _up_call(calls) == (
            "tailscale up --authkey=tskey-auth-gpu "
            f"--hostname=dalston-gpu-nemo-pyannote-{INSTANCE_ID}"
        )

    def test_missing_gpu_key_falls_back_to_shared_key_loudly(self, run_join) -> None:
        proc, calls = run_join(gpu_key="")
        assert proc.returncode == 0, proc.stderr
        assert "--authkey=tskey-auth-shared " in _up_call(calls)
        assert "/dalston/gpu/tailscale-auth-key is not set" in proc.stderr

    def test_control_plane_keeps_fixed_name_and_shared_key(self, run_join) -> None:
        proc, calls = run_join(gpu_worker=False, base="dalston-control-plane")
        assert proc.returncode == 0, proc.stderr
        assert _up_call(calls) == (
            "tailscale up --authkey=tskey-auth-shared --hostname=dalston-control-plane"
        )

    def test_cleanup_deletes_only_offline_nodes_of_this_shape(self, run_join) -> None:
        devices = [
            # Offline leftovers of this shape: old fixed name and per-instance.
            {"nodeId": "n-old", "hostname": "dalston-gpu-nemo", "online": False},
            {
                "nodeId": "n-inst",
                "hostname": "dalston-gpu-nemo-i-0aaaaaaaaaaaaaaaa",
                "online": False,
            },
            # Live replica of this shape: keep.
            {
                "nodeId": "n-live",
                "hostname": "dalston-gpu-nemo-i-0bbbbbbbbbbbbbbbb",
                "online": True,
            },
            # Another shape sharing the prefix: keep.
            {
                "nodeId": "n-other",
                "hostname": "dalston-gpu-nemo-pyannote",
                "online": False,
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
        assert deleted == {"n-old", "n-inst"}

    def test_rejected_api_key_warns_but_still_joins(self, run_join) -> None:
        proc, calls = run_join(
            gpu_key="tskey-client-abc", api_key="tskey-api-expired", api_code="401"
        )
        assert proc.returncode == 0, proc.stderr
        assert "Tailscale API returned 401" in proc.stderr
        assert not any("-X DELETE" in c for c in calls)
        _up_call(calls)
