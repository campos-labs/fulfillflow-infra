"""Check rendered Kind resources without contacting a cluster or reading any secrets."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

from scripts.kind_tls import CALLBACK, ISSUER, tls_realm
from scripts.kind_v2 import check_pods, credentials

ROOT = Path(__file__).resolve().parents[1]
SOURCE = "9025c43622721de6456d37f82158eac1a0ada6b3"


class KindV2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        binary = "kubectl.exe" if os.name == "nt" else "kubectl"
        kubectl = os.environ.get("KUBECTL") or ROOT / ".tools/kubectl" / binary
        rendered = subprocess.check_output(
            [kubectl, "kustomize", ROOT / "k8s/overlays/kind-v2"], timeout=30
        )
        cls.resources = {
            (item["kind"], item["metadata"]["name"]): item for item in yaml.safe_load_all(rendered)
        }

    def test_isolation(self):
        cluster = yaml.safe_load((ROOT / "config/kind-v2.yaml").read_bytes())
        self.assertEqual(cluster["name"], "fulfillflow-v2-04")
        self.assertEqual(cluster["networking"]["apiServerAddress"], "127.0.0.1")
        self.assertIn(("Namespace", "fulfillflow-v2"), self.resources)
        self.assertIn(("NetworkPolicy", "default-deny"), self.resources)
        storage = self.resources["StorageClass", "fulfillflow-v2-retain"]
        self.assertEqual(storage["reclaimPolicy"], "Retain")
        for (kind, _), item in self.resources.items():
            metadata = item["metadata"]
            self.assertEqual(metadata["annotations"]["fulfillflow.io/application-source"], SOURCE)
            if kind not in {"Namespace", "StorageClass"}:
                self.assertEqual(metadata["namespace"], "fulfillflow-v2")
            if kind == "StatefulSet":
                for claim in item["spec"]["volumeClaimTemplates"]:
                    self.assertEqual(claim["spec"]["storageClassName"], storage["metadata"]["name"])
            if kind == "Service":
                self.assertEqual(item["spec"].get("type", "ClusterIP"), "ClusterIP")
            self.assertNotEqual(kind, "Secret")

    def test_application_and_migrations_share_source(self):
        for kind, expected in (("Deployment", 6), ("Job", 3)):
            apps = [
                item
                for (k, name), item in self.resources.items()
                if k == kind and name != "keycloak"
            ]
            self.assertEqual(len(apps), expected)
            for app in apps:
                container = app["spec"]["template"]["spec"]["containers"][0]
                self.assertEqual(container["image"], "fulfillflow-v2-runtime:source-" + SOURCE[:12])
                self.assertEqual(container["imagePullPolicy"], "Never")

    def test_identity_routes(self):
        def env(name):
            spec = self.resources["Deployment", name]["spec"]["template"]["spec"]
            self.assertFalse(spec["automountServiceAccountToken"])
            return {v["name"]: v for v in spec["containers"][0]["env"]}

        core = env("core")
        provider = env("keycloak")
        self.assertEqual(
            core["OIDC_ISSUER"]["value"], provider["KC_HOSTNAME"]["value"] + "/realms/fulfillflow"
        )
        self.assertEqual(
            core["OIDC_BACKCHANNEL_URL"]["value"], "http://keycloak:8080/realms/fulfillflow"
        )
        self.assertEqual(core["OIDC_CALLBACK_URL"]["value"], "http://localhost:19800/auth/callback")
        self.assertIn("secretKeyRef", provider["KC_DB_PASSWORD"]["valueFrom"])
        self.assertIn(("StatefulSet", "identity-db"), self.resources)
        for name in ("core-to-keycloak", "keycloak", "identity-db"):
            self.assertIn(("NetworkPolicy", name), self.resources)

    def test_schema_heads(self):
        for owner, head in (
            ("core", "2003_core"),
            ("tracking", "1203_tracking"),
            ("notifications", "1301_notifications"),
        ):
            job = self.resources["Job", "migrate-" + owner]
            self.assertEqual(
                job["metadata"]["annotations"]["fulfillflow.io/expected-alembic-head"], head
            )

    def test_live_image_gate(self):
        pods = []
        for kind, name in self.resources:
            if kind not in {"Deployment", "Job"} or name == "keycloak":
                continue
            pods.append(
                {
                    "metadata": {"labels": {"app.kubernetes.io/name": name}},
                    "status": {
                        "phase": "Succeeded" if kind == "Job" else "Running",
                        "conditions": [{"type": "Ready", "status": "True"}],
                        "containerStatuses": [{"imageID": "local"}],
                    },
                }
            )
        check_pods(pods, "local")
        with self.assertRaises(SystemExit):
            check_pods(pods, "wrong")
        with self.assertRaises(SystemExit):
            check_pods(pods[:-1], "local")
        for pod in pods:
            if pod["status"]["phase"] == "Running":
                pod["status"]["conditions"][0]["status"] = "False"
                break
        with self.assertRaises(SystemExit):
            check_pods(pods, "local")

    def test_synthetic_secrets(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "credentials.json").write_text(json.dumps({"database_password": "fixture"}))
            (root / "realm.json").write_text(json.dumps({"realm": "fulfillflow"}))
            values = credentials(root)
            self.assertEqual(values["identity-db"]["password"], "fixture")
            self.assertEqual(
                values["core-runtime"]["NOTIFICATIONS_API_SECRET"],
                values["notifications-runtime"]["INTERNAL_API_SECRET"],
            )
            self.assertNotEqual(
                values["core-runtime"]["SESSION_SECRET"],
                values["core-runtime"]["INTERNAL_API_SECRET"],
            )
            for (kind, _), item in self.resources.items():
                if kind not in {"Deployment", "StatefulSet", "Job"}:
                    continue
                for container in item["spec"]["template"]["spec"]["containers"]:
                    for var in container.get("env", []):
                        ref = var.get("valueFrom", {}).get("secretKeyRef")
                        if ref:
                            self.assertIn(ref["key"], values[ref["name"]])

    def test_https_identity_isolated_and_repeatable(self):
        source = {
            "realm": "fulfillflow",
            "users": [{"username": "operator", "id": "http-id"}],
            "clients": [
                {
                    "clientId": "fulfillflow",
                    "redirectUris": ["http://localhost:19800/auth/callback"],
                    "attributes": {"pkce.code.challenge.method": "S256"},
                }
            ],
        }
        realm = tls_realm(source)
        self.assertEqual(tls_realm(source), realm)
        self.assertEqual(ISSUER, "https://127.0.0.1:18443/realms/" + realm["realm"])
        self.assertEqual(
            realm["clients"][0]["redirectUris"], ["https://localhost:19443/auth/callback"]
        )
        self.assertEqual(CALLBACK, realm["clients"][0]["redirectUris"][0])
        self.assertEqual(realm["clients"][0]["attributes"]["pkce.code.challenge.method"], "S256")
        self.assertNotEqual(source["users"][0]["id"], realm["users"][0]["id"])
        self.assertEqual(
            source["clients"][0]["redirectUris"], ["http://localhost:19800/auth/callback"]
        )

    def test_https_rejects_unexpected_realm(self):
        with self.assertRaises(ValueError):
            tls_realm({"realm": "master"})
