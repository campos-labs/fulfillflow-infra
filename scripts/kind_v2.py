"""Bootstrap synthetic credentials in the isolated Kind environment only."""

import argparse
import json
import secrets
import subprocess
from pathlib import Path

from k8s.prepare_rabbitmq_definitions import build_definitions

CONTEXT = "kind-fulfillflow-v2-04"
NAMESPACE = "fulfillflow-v2"
OWNERS = ("core", "tracking", "notifications")


def credentials(identity: Path) -> dict[str, dict[str, str]]:
    password = json.loads((identity / "credentials.json").read_text(encoding="utf8"))[
        "database_password"
    ]
    realm = (identity / "realm.json").read_text(encoding="utf8")
    if json.loads(realm)["realm"] != "fulfillflow":
        raise ValueError("Unexpected realm")
    database = {name: secrets.token_hex(32) for name in OWNERS}
    amqp = {name: secrets.token_hex(32) for name in OWNERS}
    internal, notifications = secrets.token_hex(32), secrets.token_hex(32)
    items = {
        "identity-db": {"password": password},
        "identity-realm": {"realm.json": realm},
        "postgres-bootstrap": {
            "POSTGRES_PASSWORD": secrets.token_hex(32),
            **{owner.upper() + "_DB_PASSWORD": database[owner] for owner in OWNERS},
        },
        "core-runtime": {
            "INTERNAL_API_SECRET": internal,
            "SESSION_SECRET": secrets.token_hex(32),
            "NOTIFICATIONS_API_SECRET": notifications,
        },
        "tracking-runtime": {
            "INTERNAL_API_SECRET": internal,
            "CARRIER_ALPHA_WEBHOOK_SECRET": secrets.token_hex(32),
            "CARRIER_BETA_WEBHOOK_SECRET": secrets.token_hex(32),
        },
        "notifications-runtime": {"INTERNAL_API_SECRET": notifications},
        "rabbitmq-definitions": {"definitions.json": json.dumps(build_definitions(amqp))},
    }
    for owner in OWNERS:
        items[owner + "-database"] = {
            "DATABASE_URL": f"postgresql+psycopg://fulfillflow_{owner}:{database[owner]}@postgres:5432/fulfillflow_{owner}"
        }
        items[owner + "-amqp"] = {
            "AMQP_URL": f"amqp://{owner}:{amqp[owner]}@rabbitmq:5672/fulfillflow-v13"
        }
    return items


def check_pods(pods: list[dict], image_id: str) -> None:
    expected = {
        prefix + owner + suffix
        for owner in OWNERS
        for prefix, suffix in (("", ""), ("", "-worker"), ("migrate-", ""))
    }
    seen = set()
    for pod in pods:
        meta = pod["metadata"]
        name = meta.get("labels", {}).get("app.kubernetes.io/name")
        if name not in expected or meta.get("deletionTimestamp"):
            continue
        state = pod["status"]
        containers = state.get("containerStatuses", [])
        completed = name.startswith("migrate-")
        healthy = (
            state["phase"] == "Succeeded"
            if completed
            else (
                state["phase"] == "Running"
                and any(
                    c["type"] == "Ready" and c["status"] == "True"
                    for c in state.get("conditions", [])
                )
            )
        )
        if (
            not healthy
            or name in seen
            or len(containers) != 1
            or containers[0].get("imageID") != image_id
        ):
            raise SystemExit(f"Unexpected readiness, count or image for {name}")
        seen.add(name)
    if seen != expected:
        raise SystemExit("Missing: " + ", ".join(sorted(expected - seen)))


def verify_image(cmd: list[str]) -> None:
    node = "fulfillflow-v2-04-control-plane"
    image = "fulfillflow-v2-runtime:source-9025c4362272"

    def query(*args):
        return subprocess.check_output(args, text=True, timeout=30).strip()

    index = query("docker", "image", "inspect", image, "--format", "{{.Id}}")
    listing = query("docker", "exec", node, "ctr", "-n", "k8s.io", "images", "ls")
    if not any(
        row.startswith("docker.io/library/" + image + " ") and index in row.split()
        for row in listing.splitlines()
    ):
        raise SystemExit("Node image differs from local build")
    image_id = json.loads(query("docker", "exec", node, "crictl", "inspecti", image))["status"][
        "id"
    ]
    check_pods(json.loads(query(*cmd, "get", "pods", "-o", "json"))["items"], image_id)
    print(f"6 ready processes + 3 completed jobs: index {index}, config {image_id}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--identity", type=Path)
    action.add_argument("--verify-image", action="store_true")
    parser.add_argument("--kubectl", required=True)
    args = parser.parse_args()
    if args.verify_image:
        verify_image([args.kubectl, "--context", CONTEXT, "-n", NAMESPACE])
        return
    if args.identity.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
        parser.error("Keep identity outside repository")
    cmd = [args.kubectl, "--context", CONTEXT, "-n", NAMESPACE]
    items = credentials(args.identity)
    existing = set(
        subprocess.check_output(
            [*cmd, "get", "secrets", "-o", "name"], text=True, timeout=20
        ).splitlines()
    )
    present = {name for name in items if f"secret/{name}" in existing}
    if present:
        if present != set(items):
            raise SystemExit("Incomplete credentials. Restore original set before proceeding.")
        print("Existing secrets preserved")
        return
    payload = {
        "kind": "List",
        "apiVersion": "v1",
        "items": [
            {
                "apiVersion": "v1",
                "kind": "Secret",
                "metadata": {"name": name, "namespace": NAMESPACE},
                "stringData": data,
            }
            for name, data in items.items()
        ],
    }
    result = subprocess.run(
        [*cmd, "create", "-f", "-"],
        input=json.dumps(payload).encode(),
        capture_output=True,
        timeout=60,
    )
    if result.returncode:
        raise SystemExit("Secret creation failed. Check namespace and existing secret names.")
    print("Synthetic secrets created")


if __name__ == "__main__":
    main()
