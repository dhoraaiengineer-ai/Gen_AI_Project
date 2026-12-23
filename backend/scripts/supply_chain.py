"""Supply-chain provenance: SBOMs, vulnerability scans, images, models, prompts (ADR-047).

    uv run python -m scripts.supply_chain                 # writes provenance/ (git-ignored)
    uv run python -m scripts.supply_chain --allow-high    # report only, never fail

Outputs in provenance/:
  sbom-backend.cdx.json    CycloneDX 1.5 from uv.lock (uv export)
  sbom-frontend.cdx.json   CycloneDX from package-lock.json (npm sbom)
  vulns-backend.json       pip-audit over the locked requirements (OSV / PyPI advisories)
  vulns-frontend.json      npm audit
  manifest.json            commit, lock hashes, container images with digests, model registry
                           with local model revisions, prompt versions, vulnerability summary

Exit 1 when a high or critical vulnerability is found (unless --allow-high) or a step that must
run could not. Needs network for the vulnerability databases; the SBOMs are offline.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from src.config.settings import BACKEND_ROOT, REPO_ROOT, get_settings
from src.data.repositories.model_registry import ModelRegistryRepository
from src.db.session import Database, use_selector_event_loop_on_windows
from src.evaluation.provenance import LOCK_FILES, code_version, file_sha256
from src.governance import prompts

OUT = REPO_ROOT / "provenance"
FRONTEND = REPO_ROOT / "frontend"
HF_CACHE = Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface")) / "hub"
SEVERE = {"high", "critical"}


def _run(cmd: list[str], cwd: Path, timeout: int = 600) -> subprocess.CompletedProcess[str]:
    exe = shutil.which(cmd[0])
    if exe is None:
        raise FileNotFoundError(cmd[0])
    return subprocess.run(  # noqa: S603 - fixed tool invocations, no shell
        [exe, *cmd[1:]], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
        timeout=timeout, check=False,
    )  # fmt: skip


def _write(name: str, text: str) -> Path:
    path = OUT / name
    path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
    return path


def backend_sbom() -> dict[str, Any]:
    r = _run(["uv", "export", "--format", "cyclonedx1.5", "--frozen", "--no-dev"], BACKEND_ROOT)
    if r.returncode != 0:
        return {"ok": False, "error": r.stderr.strip()[-300:]}
    doc = json.loads(r.stdout)
    _write("sbom-backend.cdx.json", json.dumps(doc, indent=2))
    return {"ok": True, "components": len(doc.get("components", []))}


def frontend_sbom() -> dict[str, Any]:
    if not (FRONTEND / "package-lock.json").exists():
        return {"ok": False, "error": "frontend/package-lock.json not found"}
    r = _run(["npm", "sbom", "--sbom-format", "cyclonedx", "--omit", "dev"], FRONTEND)
    if r.returncode != 0:
        return {"ok": False, "error": r.stderr.strip()[-300:]}
    doc = json.loads(r.stdout)
    _write("sbom-frontend.cdx.json", json.dumps(doc, indent=2))
    return {"ok": True, "components": len(doc.get("components", []))}


def backend_vulns() -> dict[str, Any]:
    req = _run(["uv", "export", "--format", "requirements.txt", "--frozen", "--no-dev",
                "--no-hashes", "--no-emit-project"], BACKEND_ROOT)  # fmt: skip
    if req.returncode != 0:
        return {"ok": False, "error": req.stderr.strip()[-300:]}
    reqs = _write("requirements-backend.txt", req.stdout)
    r = _run(["uvx", "pip-audit", "--requirement", str(reqs), "--format", "json",
              "--progress-spinner", "off", "--disable-pip", "--no-deps"], BACKEND_ROOT, timeout=900)  # fmt: skip
    if not r.stdout.strip().startswith("{"):
        return {"ok": False, "error": (r.stderr or r.stdout).strip()[-300:]}
    doc = json.loads(r.stdout)
    _write("vulns-backend.json", json.dumps(doc, indent=2))
    found = [
        {"package": d["name"], "version": d["version"], "id": v["id"],
         "fix": v.get("fix_versions", [])}
        for d in doc.get("dependencies", []) for v in d.get("vulns", [])
    ]  # fmt: skip
    # pip-audit has no severity field; every finding is treated as needing review.
    return {"ok": True, "count": len(found), "findings": found}


def frontend_vulns() -> dict[str, Any]:
    if not (FRONTEND / "package-lock.json").exists():
        return {"ok": False, "error": "frontend/package-lock.json not found"}
    r = _run(["npm", "audit", "--json"], FRONTEND)  # build tools are supply chain too
    try:
        doc = json.loads(r.stdout)
    except json.JSONDecodeError:
        return {"ok": False, "error": (r.stderr or r.stdout).strip()[-300:]}
    _write("vulns-frontend.json", json.dumps(doc, indent=2))
    counts = doc.get("metadata", {}).get("vulnerabilities", {})
    return {"ok": True, "counts": counts}


def images() -> list[dict[str, Any]]:
    env = os.environ | {"COMPOSE_PROFILES": "*"}
    exe = shutil.which("docker")
    if exe is None:
        return []
    listed = subprocess.run(  # noqa: S603
        [exe, "compose", "config", "--images"], cwd=REPO_ROOT, capture_output=True, text=True,
        timeout=120, check=False, env=env,
    )  # fmt: skip
    result = []
    for image in sorted({i.strip() for i in listed.stdout.splitlines() if i.strip()}):
        inspect = _run(["docker", "image", "inspect", image, "--format", "{{json .RepoDigests}}"],
                       REPO_ROOT, timeout=60)  # fmt: skip
        digests = json.loads(inspect.stdout) if inspect.returncode == 0 else None
        result.append({"image": image, "digests": digests or [], "pulled": digests is not None})
    return result


def _hf_revision(model: str) -> str | None:
    ref = HF_CACHE / f"models--{model.replace('/', '--')}" / "refs" / "main"
    return ref.read_text(encoding="utf-8").strip() if ref.is_file() else None


async def models() -> list[dict[str, Any]]:
    db = Database.from_url(get_settings().admin_database_url, pool_size=1)
    try:
        rows = await ModelRegistryRepository(db).list_models()
    finally:
        await db.dispose()
    keep = ("key", "version", "status", "purposes", "hosting", "maxClassification",
            "approvedBy", "evaluationRunId")  # fmt: skip
    out = []
    for m in rows:
        entry = {k: m[k] for k in keep}
        if m["hosting"] == "local":
            entry["revision"] = _hf_revision(m["model"])  # exact weights in use
        out.append(entry)
    return out


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--allow-high", action="store_true", help="report only")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    OUT.mkdir(exist_ok=True)
    steps: dict[str, Any] = {}
    for name, step in (("sbom_backend", backend_sbom), ("sbom_frontend", frontend_sbom),
                       ("vulns_backend", backend_vulns), ("vulns_frontend", frontend_vulns)):  # fmt: skip
        try:
            steps[name] = step()
        except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
            steps[name] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        print(f"{name:15} {json.dumps({k: v for k, v in steps[name].items() if k != 'findings'})}")
    use_selector_event_loop_on_windows()
    image_list = images()
    manifest: dict[str, Any] = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "code_version": code_version(),
        "dependency_locks": {name: file_sha256(path) for name, path in LOCK_FILES.items()},
        "images": image_list,
        "models": asyncio.run(models()),
        "prompts": prompts.versions(),
        "steps": steps,
    }
    _write("manifest.json", json.dumps(manifest, indent=2, default=str))
    unpinned = [i["image"] for i in image_list if not i["pulled"]]
    print(f"images          {len(image_list)} ({len(unpinned)} not pulled locally)")
    print(f"models          {len(manifest['models'])} registered")
    print(f"wrote {OUT.relative_to(REPO_ROOT)}/manifest.json")

    frontend_counts = steps["vulns_frontend"].get("counts", {})
    severe = sum(int(frontend_counts.get(s, 0)) for s in SEVERE)
    severe += steps["vulns_backend"].get("count", 0)  # unknown severity: review each
    failed_steps = [n for n, s in steps.items() if not s.get("ok")]
    if failed_steps:
        print(f"steps that did not complete: {', '.join(failed_steps)}")
    if severe:
        print(f"{severe} vulnerabilities need review (see provenance/vulns-*.json)")
    if args.allow_high:
        return 0
    return 1 if (severe or failed_steps) else 0


if __name__ == "__main__":
    sys.exit(main())
