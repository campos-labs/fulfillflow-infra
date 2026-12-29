"""Run with the application environment and two real browser sessions."""

import argparse
from pathlib import Path
from uuid import UUID, uuid5

import httpx
from fulfillflow.access.client import session_headers

ORIGIN = "http://localhost:19800"


def check(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(message)


def verify(operator, viewer, shipment: UUID, read_only: bool, *, profile: str = "http") -> None:
    def read(path):
        return viewer.get(path).raise_for_status().json()

    shipment_path = f"/shipments/{shipment}"
    before = read(shipment_path)
    order_path = "/orders/" + before["order_id"]
    order = read(order_path)
    reason = "Conferência de entrega no Kind" + (" HTTPS" if profile == "tls" else "")
    prefix = "kind-tls-" if profile == "tls" else "kind-"
    if read_only:
        cases = read(f"/occurrences?shipment_id={shipment}")["items"]
        matches = [case for case in cases if case["reason"] == reason]
        check(len(matches) == 1, "Expected one synthetic occurrence")
        resource = "/occurrences/" + matches[0]["id"]
    else:
        create = {
            "operation_id": str(uuid5(shipment, prefix + "create")),
            "reason": reason,
            "shipment_id": str(shipment),
        }
        denied = viewer.post("/occurrences", json=create)
        check(denied.status_code == 403, "Viewer mutation was not denied")
        created = operator.post("/occurrences", json=create)
        check(created.status_code == 201, "Creation failed")
        resource = "/occurrences/" + created.json()["id"]
        for version, (action, content) in enumerate(
            [("assume", None), ("notes", "Dados conferidos"), ("close", "Conferência concluída")], 1
        ):
            command = {
                "operation_id": str(uuid5(shipment, prefix + action)),
                "expected_version": version,
            }
            if content:
                command["content"] = content
            response = operator.post(resource + "/" + action, json=command)
            check(response.status_code == 200 and response.json()["version"] == version + 1, action)
        repeat = operator.post("/occurrences", json=create)
        check(
            repeat.status_code == 201 and repeat.json() == created.json(), "Receipt replay mismatch"
        )
        print("Viewer write 403, operator receipt replay OK")
    case = read(resource)
    history = read(resource + "/history")
    check(
        case["status"] == "CLOSED"
        and case["version"] == 4
        and case["shipment_id"] == str(shipment),
        "Unexpected case",
    )
    check(
        history["total"] == 4
        and [row["action"] for row in history["items"]] == ["CREATE", "ASSUME", "NOTE", "CLOSE"]
        and all(row["actor_id"] == case["assignee_id"] for row in history["items"]),
        "Unexpected history",
    )
    check(read(shipment_path) == before and read(order_path) == order, "Logistics changed")
    print(
        f"Occurrence {case['id']} CLOSED, history 4, shipment {before['status']}, order {order['status']}"
    )
    if read_only:
        events = read(shipment_path + "/tracking")
        notices = read(f"/notifications?shipment_id={shipment}")
        applied = {row["id"] for row in events["items"] if row["application_result"] == "APPLIED"}
        simulated = {
            row["tracking_event_id"] for row in notices["items"] if row["status"] == "SIMULATED"
        }
        check(
            events["total"] == notices["total"] == len(applied) == 4
            and applied == simulated
            and before["status"] == "DELIVERED",
            "Expected four correlated notifications and delivery",
        )
        print("4 APPLIED / 4 SIMULATED")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sessions", type=Path, required=True)
    parser.add_argument("--shipment", type=UUID, required=True)
    parser.add_argument("--read-only", action="store_true")
    args = parser.parse_args()

    def client(role):
        return httpx.Client(
            base_url=ORIGIN + "/api/v1/",
            headers=session_headers(args.sessions / (role + ".json"), ORIGIN),
            trust_env=False,
            timeout=15,
        )

    with client("viewer") as viewer:
        if args.read_only:
            verify(None, viewer, args.shipment, True)
        else:
            with client("operator") as operator:
                verify(operator, viewer, args.shipment, False)


if __name__ == "__main__":
    main()
