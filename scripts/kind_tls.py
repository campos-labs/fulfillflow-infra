"""Local TLS profile for the synthetic Kind cluster. Run with the application Python."""

import argparse
import json
import subprocess
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

CORE = "https://localhost:19443"
PROVIDER = "https://127.0.0.1:18443"
REALM = "fulfillflow-tls"
ISSUER = f"{PROVIDER}/realms/{REALM}"
CALLBACK = CORE + "/auth/callback"
NAMESPACE = "fulfillflow-v2"
CONTEXT = "kind-fulfillflow-v2-04"


def tls_realm(source):
    if (
        source["realm"] != "fulfillflow"
        or len(source["clients"]) != 1
        or source["clients"][0]["clientId"] != "fulfillflow"
    ):
        raise ValueError("Expected the generated local realm")
    return {
        **source,
        "realm": REALM,
        "clients": [{**source["clients"][0], "redirectUris": [CALLBACK]}],
        "users": [
            {**user, "id": str(uuid5(NAMESPACE_URL, REALM + ":" + user["username"]))}
            for user in source["users"]
        ],
    }


def configure(cmd, identity):
    realm = tls_realm(json.loads((identity / "realm.json").read_text(encoding="utf8")))

    def run(*args):
        subprocess.run([*cmd, *args], check=True, timeout=310)

    if not subprocess.check_output(
        [*cmd, "get", "secret", "identity-tls", "--ignore-not-found", "-o", "name"], timeout=15
    ).strip():
        item = {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": "identity-tls"},
            "stringData": {"realm.json": json.dumps(realm)},
        }
        if subprocess.run(
            [*cmd, "create", "-f", "-"],
            input=json.dumps(item).encode(),
            capture_output=True,
            timeout=20,
        ).returncode:
            raise SystemExit("Could not provision TLS realm")

    def patch(name, settings, volumes=None):
        spec = {
            "containers": [
                {"name": name, "env": [{"name": k, "value": v} for k, v in settings.items()]}
            ]
        }
        if volumes:
            spec["volumes"] = volumes
        run(
            "patch",
            "deployment",
            name,
            "--type=strategic",
            "-p",
            json.dumps({"spec": {"template": {"spec": spec}}}),
        )
        run("rollout", "status", "deploy/" + name, "--timeout=300s")

    patch(
        "keycloak",
        {
            "KC_HOSTNAME": PROVIDER,
            "KC_PROXY_HEADERS": "xforwarded",
            "KC_PROXY_TRUSTED_ADDRESSES": "127.0.0.1,::1",
        },
        [
            {
                "name": "realm",
                "secret": {
                    "secretName": "identity-tls",
                    "items": [{"key": "realm.json", "path": REALM + "-realm.json"}],
                },
            }
        ],
    )
    patch(
        "core",
        {
            "OIDC_ISSUER": ISSUER,
            "OIDC_CALLBACK_URL": CALLBACK,
            "OIDC_BACKCHANNEL_URL": f"http://keycloak:8080/realms/{REALM}",
            "FORWARDED_ALLOW_IPS": "127.0.0.1,::1",
        },
    )
    for user in realm["users"]:
        role = user["username"]
        if role in {"operator", "viewer"}:
            run(
                "exec",
                "deploy/core",
                "--",
                "python",
                "-m",
                "fulfillflow.access.operations",
                "--issuer",
                ISSUER,
                "--subject",
                user["id"],
                "--name",
                "TLS " + role,
                "--role",
                role,
                "--enable",
                "--executor",
                "kind-v2-local",
                "--reason",
                "Synthetic HTTPS verification",
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--identity", type=Path, required=True)
    parser.add_argument("--kubectl", required=True)
    args = parser.parse_args()
    if args.identity.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
        parser.error("Keep credentials outside the checkout")
    configure([args.kubectl, "--context", CONTEXT, "-n", NAMESPACE], args.identity)


if __name__ == "__main__":
    main()
