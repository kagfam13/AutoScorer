from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import unittest
from uuid import uuid4

from autoscorervision.backend_client import (
    BackendDeliveryError,
    BackendObservationClient,
    ObservationOutbox,
    build_vision_observation,
)


def make_prediction() -> dict[str, object]:
    return {
        "modelType": "opencv_hog_linear_svm",
        "capturedAt": "2026-02-20T14:30:00+00:00",
        "cameras": [
            {
                "cameraId": 1,
                "status": "candidate",
                "detail": None,
                "imagePoint": {"x": 640.0, "y": 310.0},
                "boardMm": {"x": 3.0, "y": 52.0},
                "score": 2.3,
            },
            {
                "cameraId": 2,
                "status": "candidate",
                "detail": None,
                "imagePoint": {"x": 500.0, "y": 410.0},
                "boardMm": {"x": 5.0, "y": 51.0},
                "score": 1.7,
            },
            {
                "cameraId": 3,
                "status": "missing_baseline",
                "detail": "Capture a before-throw baseline first",
                "imagePoint": None,
                "boardMm": None,
                "score": None,
            },
        ],
        "fusion": {
            "status": "agreement",
            "boardMm": {"x": 4.0, "y": 51.5},
            "cameraIds": [1, 2],
            "outlierCameraIds": [],
            "maxDisagreementMm": 2.2,
            "toleranceMm": 25.0,
            "reviewRequired": True,
            "detail": "Camera estimates agree; manual review is still required",
        },
    }


class ObservationPayloadTests(unittest.TestCase):
    def test_maps_prediction_to_contract_and_marks_manual_review(self) -> None:
        observation = build_vision_observation(make_prediction())

        self.assertEqual(observation["schemaVersion"], "1.0")
        self.assertEqual(observation["producer"], "autoscorer-vision")
        self.assertEqual(observation["coordinateSystem"], "dartboard-mm-v1")
        self.assertEqual(observation["modelVersion"], "opencv_hog_linear_svm/1")
        self.assertEqual(observation["estimate"]["status"], "agreement")
        self.assertTrue(observation["estimate"]["reviewRequired"])
        self.assertEqual(observation["cameraEvidence"][0]["rankingMargin"], 2.3)
        self.assertTrue(observation["cameraEvidence"][0]["contributesToEstimate"])
        self.assertFalse(observation["cameraEvidence"][2]["contributesToEstimate"])
        self.assertIsNone(observation["cameraEvidence"][2]["boardPointMm"])
        self.assertEqual(len(observation["eventId"]), 36)

    def test_preserves_prediction_event_id_for_idempotent_submission(self) -> None:
        prediction = make_prediction()
        prediction["eventId"] = "7bd5d3b6-9cb8-44bf-9049-98ad96480cef"

        observation = build_vision_observation(prediction)

        self.assertEqual(observation["eventId"], prediction["eventId"])

    def test_requires_timezone_aware_capture_timestamp(self) -> None:
        prediction = make_prediction()
        prediction["capturedAt"] = "2026-02-20T14:30:00"

        with self.assertRaisesRegex(ValueError, "include a timezone"):
            build_vision_observation(prediction)

    def test_rejects_malformed_prediction_event_id(self) -> None:
        prediction = make_prediction()
        prediction["eventId"] = "not-a-uuid"

        with self.assertRaisesRegex(ValueError, "must be a UUID"):
            build_vision_observation(prediction)


class ObservationOutboxTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "outbox.sqlite3"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_retries_same_persisted_event_after_temporary_failure(self) -> None:
        calls: list[dict[str, object]] = []

        def sender(payload: dict[str, object]) -> dict[str, object]:
            calls.append(payload)
            if len(calls) == 1:
                raise BackendDeliveryError("backend is offline")
            return _receipt(payload["eventId"])

        outbox = ObservationOutbox(
            self.database_path,
            "http://127.0.0.1:8080",
            sender=sender,
        )
        observation = build_vision_observation(make_prediction())
        queued = outbox.enqueue(observation)
        first_attempt = outbox.deliver(str(queued["eventId"]))

        self.assertEqual(first_attempt["state"], "pending_delivery")
        self.assertEqual(first_attempt["attempts"], 1)
        self.assertIn("offline", first_attempt["lastError"])

        reopened_outbox = ObservationOutbox(
            self.database_path,
            "http://127.0.0.1:8080",
            sender=sender,
        )
        second_attempt = reopened_outbox.deliver(str(queued["eventId"]))

        self.assertEqual(second_attempt["state"], "delivered")
        self.assertEqual(second_attempt["attempts"], 2)
        self.assertEqual(calls[0], calls[1])
        self.assertEqual(calls[0]["eventId"], queued["eventId"])
        self.assertEqual(second_attempt["backendReceipt"]["eventId"], queued["eventId"])
        self.assertEqual(reopened_outbox.pending(), [])

    def test_nonretryable_backend_response_is_kept_as_failed(self) -> None:
        outbox = ObservationOutbox(
            self.database_path,
            "http://127.0.0.1:8080",
            sender=lambda _: (_ for _ in ()).throw(
                BackendDeliveryError("invalid payload", status_code=422, retryable=False)
            ),
        )
        queued = outbox.enqueue(build_vision_observation(make_prediction()))

        result = outbox.deliver(str(queued["eventId"]))

        self.assertEqual(result["state"], "failed")
        self.assertEqual(result["attempts"], 1)
        self.assertEqual(result["lastError"], "invalid payload")
        self.assertEqual(len(outbox.pending()), 1)

    def test_event_id_cannot_be_reused_for_another_payload(self) -> None:
        outbox = ObservationOutbox(self.database_path, "http://127.0.0.1:8080")
        first = build_vision_observation(make_prediction())
        outbox.enqueue(first)
        changed = dict(first, modelVersion="different")

        with self.assertRaisesRegex(ValueError, "different payload"):
            outbox.enqueue(changed)


class BackendObservationClientTests(unittest.TestCase):
    def test_posts_contract_payload_to_java_ingestion_route(self) -> None:
        received: dict[str, object] = {}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                received["path"] = self.path
                received["content_type"] = self.headers.get("Content-Type")
                length = int(self.headers["Content-Length"])
                received["payload"] = json.loads(self.rfile.read(length))
                body = json.dumps(_receipt(received["payload"]["eventId"])).encode()
                self.send_response(202)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, timeout=2)
        self.addCleanup(server.shutdown)

        payload = build_vision_observation(make_prediction())
        client = BackendObservationClient(
            f"http://127.0.0.1:{server.server_port}",
            timeout_seconds=2,
        )

        receipt = client.post(payload)

        self.assertEqual(received["path"], "/api/v1/vision/observations")
        self.assertEqual(received["content_type"], "application/json")
        self.assertEqual(received["payload"], payload)
        self.assertEqual(receipt["eventId"], payload["eventId"])


def _receipt(event_id: object) -> dict[str, object]:
    return {
        "observationId": str(uuid4()),
        "eventId": event_id,
        "state": "pending_without_active_game",
        "duplicate": False,
        "gameId": None,
    }


if __name__ == "__main__":
    unittest.main()
