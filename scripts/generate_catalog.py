#!/usr/bin/env python3
"""Generate engine catalog from engine.yaml files.

The catalog enables:
- Runtime discovery: What engine engine_ids can handle each pipeline stage
- Capability validation: Check job requirements before engines are running

M46: Model metadata has moved to the database (ModelRegistryModel). Models are
seeded from YAMLs at gateway startup, not via this catalog. This script now
only generates the engines section.

Sources:
    engines/**/engine.yaml  - Runtime metadata (all engines have engine_id: field)

Usage:
    python scripts/generate_catalog.py
    python scripts/generate_catalog.py --engines-dir engines/ --output dalston/orchestrator/generated_catalog.json
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import yaml

VALID_EXECUTION_PROFILES = frozenset({"inproc", "venv", "container"})
# M104: "compose" engines have a docker-compose service; "external" engines run
# outside the compose stack (e.g. a Mac worker) and skip the compose check.
VALID_DEPLOYMENTS = frozenset({"compose", "external"})


def find_engine_id_yamls(engines_dir: Path) -> list[Path]:
    """Find all engine YAML files (engine_id definitions)."""
    yamls: list[Path] = []

    for yaml_path in engines_dir.glob("**/engine.yaml"):
        # Merge engine_id was replaced by orchestrator transcript assembly.
        if "stt-merge" in str(yaml_path):
            continue
        yamls.append(yaml_path)

    return sorted(yamls)


def load_yaml(path: Path) -> dict:
    """Load and parse a YAML file."""
    with open(path) as f:
        return yaml.safe_load(f)


def derive_image_name(engine_id: str, stage: str | None, version: str) -> str:
    """Derive Docker image name from engine_id metadata.

    Composite engines span several stages and declare none; their images live
    under ``stt-combo`` (matching ``engines/stt-combo/`` and docker-compose).
    """
    return f"dalston/stt-{stage or 'combo'}-{engine_id}:{version}"


def transform_engine_id_to_entry(data: dict, yaml_path: Path) -> dict:
    """Transform engine.yaml data into engine_id catalog entry format."""
    engine_id = data.get("engine_id", data.get("id"))
    engine_file_id = data.get("id")
    version = data.get("version", "1.0.0")
    stage = data.get("stage")
    execution_profile = data.get("execution_profile", "container")

    if (
        not isinstance(execution_profile, str)
        or execution_profile not in VALID_EXECUTION_PROFILES
    ):
        valid = ", ".join(sorted(VALID_EXECUTION_PROFILES))
        raise ValueError(
            f"Invalid execution_profile {execution_profile!r} in {yaml_path}; "
            f"expected one of {{{valid}}}"
        )

    # Derive stages list — for composite engines, collect from compose children
    if stage:
        stages = [stage]
    else:
        compose_children = data.get("compose") or []
        stages = [s for child in compose_children for s in (child.get("stages") or [])]

    # Extract capabilities
    caps = data.get("capabilities") or {}

    # Extract hardware info
    hardware = data.get("hardware", {})
    container = data.get("container", {})

    # Determine GPU requirement from profile-specific metadata.
    # container.gpu is authoritative when present; otherwise infer from
    # hardware metadata for non-container profiles.
    gpu_field = container.get("gpu")
    if gpu_field is None:
        min_vram_gb = hardware.get("min_vram_gb")
        supports_cpu = hardware.get("supports_cpu", True)
        gpu_required = bool(min_vram_gb and not supports_cpu)
        gpu_optional = bool(min_vram_gb and supports_cpu)
    else:
        gpu_required = gpu_field == "required"
        gpu_optional = gpu_field == "optional"

    # Extract performance info
    performance = data.get("performance", {})

    on_demand = data.get("on_demand", False)
    if not isinstance(on_demand, bool):
        raise ValueError(
            f"Invalid on_demand {on_demand!r} in {yaml_path}; expected a boolean"
        )

    deployment = data.get("deployment", "compose")
    if deployment not in VALID_DEPLOYMENTS:
        valid = ", ".join(sorted(VALID_DEPLOYMENTS))
        raise ValueError(
            f"Invalid deployment {deployment!r} in {yaml_path}; "
            f"expected one of {{{valid}}}"
        )
    # M104: an external engine runs outside the compose stack and nothing in
    # the control plane can launch it, so it is never scale-to-zero-safe.
    if deployment == "external" and on_demand:
        raise ValueError(
            f"{yaml_path}: deployment: external cannot be combined with on_demand: true"
        )

    entry = {
        "id": engine_id,
        "engine_id": engine_file_id,  # Engine file ID for capability routing
        "name": data.get("name", engine_id),
        "version": version,
        "stage": stage,
        "execution_profile": execution_profile,
        "on_demand": on_demand,
        "deployment": deployment,
        "description": data.get("description", "").strip(),
        "image": derive_image_name(engine_id, stage, version),
        "capabilities": {
            "stages": stages,
            "supports_word_timestamps": caps.get("word_timestamps", False),
            "supports_native_streaming": caps.get("native_streaming", False),
            "supports_language_forcing": caps.get("language_forcing", True),
            "max_audio_duration": caps.get("max_audio_duration"),
            "max_concurrency": caps.get("max_concurrency"),
        },
        "hardware": {
            "gpu_required": gpu_required,
            "gpu_optional": gpu_optional,
            "min_vram_gb": hardware.get("min_vram_gb"),
            "recommended_gpu": hardware.get("recommended_gpu"),
            "supports_cpu": hardware.get("supports_cpu", True),
            "min_ram_gb": hardware.get("min_ram_gb"),
            "memory": container.get("memory"),
        },
        "performance": {
            "rtf_gpu": performance.get("rtf_gpu"),
            "rtf_cpu": performance.get("rtf_cpu"),
            "warm_start_latency_ms": performance.get("warm_start_latency_ms"),
        },
    }

    return entry


def generate_catalog(engines_dir: Path) -> dict:
    """Generate catalog from engine.yaml files.

    M46: Only generates engine entries. Model metadata has moved to the database.
    """
    # Load engine_id definitions from engine.yaml files
    runtime_yamls = find_engine_id_yamls(engines_dir)
    if not runtime_yamls:
        raise ValueError(f"No engine.yaml files found in {engines_dir}")

    engines = {}
    for yaml_path in runtime_yamls:
        try:
            data = load_yaml(yaml_path)
            # local_only engines (e.g. Mac/MPS combo engines) have no
            # docker-compose service by design; the catalog<->compose
            # contract check requires every catalog entry to map to one,
            # so they are excluded from the generated catalog.
            if data.get("local_only"):
                print(f"Skipping local_only engine: {yaml_path}")
                continue
            entry = transform_engine_id_to_entry(data, yaml_path)
            engine_id = entry["id"]
            # Build engine entry
            engines[engine_id] = {
                "id": engine_id,
                "name": entry["name"],
                "version": entry["version"],
                "stage": entry["stage"],
                "type": None,
                "description": entry["description"],
                "image": entry["image"],
                "execution_profile": entry["execution_profile"],
                "on_demand": entry["on_demand"],
                "deployment": entry["deployment"],
                "capabilities": entry["capabilities"],
                "hardware": entry["hardware"],
                "performance": entry["performance"],
            }
        except Exception as e:
            print(f"Warning: Failed to process {yaml_path}: {e}", file=sys.stderr)
            continue

    catalog = {
        "generated_at": datetime.now(UTC).isoformat(),
        "schema_version": "3.0",  # M46: models removed
        "engine_count": len(engines),
        "engines": engines,
    }

    return catalog


def main() -> int:
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Generate engine catalog from engine.yaml files"
    )
    parser.add_argument(
        "--engines-dir",
        type=Path,
        default=Path(__file__).parent.parent / "engines",
        help="Directory containing engine subdirectories",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(__file__).parent.parent
        / "dalston"
        / "orchestrator"
        / "generated_catalog.json",
        help="Output path for generated catalog",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print catalog to stdout instead of writing to file",
    )

    args = parser.parse_args()

    try:
        catalog = generate_catalog(args.engines_dir)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    output_json = json.dumps(catalog, indent=2, sort_keys=False)

    if args.dry_run:
        print(output_json)
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with open(args.output, "w") as f:
            f.write(output_json)
            f.write("\n")
        print(f"Generated catalog: {catalog['engine_count']} engines: {args.output}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
