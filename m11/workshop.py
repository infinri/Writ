#!/usr/bin/env python3
"""Author and exercise a declarative package under the disposable D-059 authorities."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

SCOPE = {"tenant": "m6-lab", "project": "offline-proof"}
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BIN = ROOT / ("libexec/writ-core-workshop/bin" if Path(__file__).name == "writ-pack-workshop"
                      else "m6/management/target/debug")
BIN = Path(os.environ.get("WRIT_MANAGEMENT_BIN_DIR", DEFAULT_BIN)).resolve()
OWNER_BIN = BIN if Path(__file__).name == "writ-pack-workshop" or "WRIT_MANAGEMENT_BIN_DIR" in os.environ else ROOT / "m11/target/debug"
OWNER = Path(os.environ.get("WRIT_WORKSHOP_OWNER", OWNER_BIN / "writ-pack-workshop-owner")).resolve()


def invoke(binary, *args, body=None):
    result = subprocess.run([BIN / binary, *args], text=True, capture_output=True,
                            input=json.dumps(body) if body is not None else "")
    if result.returncode:
        raise ValueError(f"{binary} refused: {result.stdout.strip() or result.stderr.strip()}")
    return json.loads(result.stdout)


def manage(state, operation, role, fields, source=None):
    family = operation.split(".")[0]
    stores = [state / "registry"]
    if family == "packs":
        stores.append(state / "evaluator")
    body = {"version": "/manage/v1", "scope": SCOPE, "operation": operation, **fields}
    if source is not None:
        return invoke(OWNER, state / "management", state / f"fixture-{role}", *stores, source, body=body)
    return invoke("writ-manage-fixture", f"v1-{family}", state / "management",
                  state / f"fixture-{role}", *stores, body=body)


def publish(state, family, operation, fields):
    selector = "change" if family == "contracts" else "pack_operation"
    shown = manage(state, family + ".preview", "publisher", {selector: operation, **fields})
    kind = "contract" if family == "contracts" else "pack"
    step_up = state / f"fixture-{kind}-publisher-step-up"
    ceremony = f"workshop-{operation}"
    args = ["approve"] if family == "packs" else []
    proof = invoke(f"writ-{kind}-authority-fixture", *args, step_up, ceremony, body=shown)
    confirmation = shown["result"]["intent"].get("confirmation")
    return manage(state, family + "." + operation, "publisher", {
        **({"confirmation": confirmation} if confirmation else {}),
        **fields, "idempotency_key": ceremony, "intent_digest": shown["result"]["intent_digest"],
        "presentation": proof["presentation"],
    })["result"]


def register(state, package):
    manifest = json.loads((package / "manifest.json").read_text())
    schema = json.loads((package / "artifact.schema.json").read_text())
    contract, version = manifest["artifacts"][0]["schema_ref"].rsplit("@", 1)
    state.mkdir(mode=0o700)
    for role in ("author", "viewer", "publisher", "pack-build-signer",
                 "contract-publisher-step-up", "pack-publisher-step-up"):
        name = f"fixture-{role}"
        (state / name).write_text(name)
    invoke("writ-manage-fixture", "init", state / "management")
    invoke("writ-manage-fixture", "init-evaluator", state / "evaluator")
    invoke("writ-manage-fixture", "init-packs", state / "registry", state / "evaluator")
    target = {"contract_id": contract, "contract_version": version}
    draft = manage(state, "contracts.create", "author", {
        **target, "expected_revision": 0, "idempotency_key": "workshop-draft", "schema": schema,
    })["result"]
    receipt = publish(state, "contracts", "publish", {**target, "expected_revision": draft["revision"]})
    payload = {"purpose": "writ-capability-pack-signature/1", "scope": SCOPE,
               "compatibility": "2.0", "key_id": manifest["signature_ref"], "manifest": manifest,
               "contracts": [{"id": contract, "version": version, "digest": receipt["contract_digest"]}],
               "rubrics": []}
    envelope = invoke("writ-pack-authority-fixture", "sign", state / "fixture-pack-build-signer", body=payload)
    pack = {"pack_id": manifest["pack_id"], "pack_version": manifest["version"]}
    installed = publish(state, "packs", "install", {**pack, "expected_revision": 0, "envelope": envelope})
    return publish(state, "packs", "enable", {**pack, "expected_revision": installed["revision"]})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    registration = commands.add_parser("register", help="initialize a fresh lab and register a package")
    registration.add_argument("state", type=Path)
    registration.add_argument("package", type=Path)
    for name in ("run", "result"):
        command = commands.add_parser(name)
        command.add_argument("state", type=Path)
        command.add_argument("pack")
        command.add_argument("version")
        command.add_argument("run_id")
        if name == "run":
            command.add_argument("workflow")
            command.add_argument("query")
            command.add_argument("source", type=Path)
    args = parser.parse_args()
    if args.command == "register":
        return register(args.state, args.package)
    fields = {"pack_id": args.pack, "pack_version": args.version, "run_id": args.run_id}
    if args.command == "run":
        fields.update(workflow_id=args.workflow, query=args.query)
    return manage(args.state, f"packs.{args.command}", "viewer", fields, getattr(args, "source", None))["result"]


if __name__ == "__main__":
    try:
        print(json.dumps(main(), indent=2))
    except (KeyError, IndexError, ValueError, OSError) as error:
        sys.exit(str(error))
