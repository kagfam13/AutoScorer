from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from uuid import uuid4

from autoscorervision.backend_client import (
    BackendDeliveryError,
    BackendObservationClient,
    ObservationOutbox,
    OutboxDispatcher,
    build_vision_observation,
    retry_delay_seconds,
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


class OutboxDispatcherTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.database_path = Path(self.temp_dir.name) / "outbox.sqlite3"
        self.backend_online = False

    def _sender(self, payload: dict[str, object]) -> dict[str, object]:
        if not self.backend_online:
            raise BackendDeliveryError("backend is offline")
        return _receipt(payload["eventId"])

    def _queue_one(self) -> tuple[ObservationOutbox, str]:
        outbox = ObservationOutbox(
            self.database_path, "http://127.0.0.1:8080", sender=self._sender
        )
        queued = outbox.enqueue(build_vision_observation(make_prediction()))
        return outbox, str(queued["eventId"])

    def test_retry_delay_grows_and_is_capped(self) -> None:
        self.assertEqual(retry_delay_seconds(0), 0.0)
        self.assertEqual(
            [retry_delay_seconds(attempts) for attempts in (1, 2, 3)], [2.0, 4.0, 8.0]
        )
        self.assertEqual(retry_delay_seconds(50), 30.0)

    def test_backoff_gates_which_events_are_due(self) -> None:
        outbox, event_id = self._queue_one()
        self.assertEqual(outbox.due_event_ids(), [event_id])

        outbox.deliver(event_id)
        last_attempt = datetime.fromisoformat(
            outbox.get(event_id)["lastAttemptAt"].replace("Z", "+00:00")
        )

        self.assertEqual(outbox.due_event_ids(last_attempt + timedelta(seconds=1)), [])
        self.assertEqual(
            outbox.due_event_ids(last_attempt + timedelta(seconds=2.5)), [event_id]
        )
        self.assertEqual(outbox.counts(), {"pending": 1, "failed": 0})

    def test_dispatcher_delivers_once_the_backend_recovers(self) -> None:
        outbox, event_id = self._queue_one()
        dispatcher = OutboxDispatcher(outbox)

        with self.assertLogs("autoscorervision.backend_client", level="WARNING"):
            self.assertEqual(dispatcher.run_once(), 0)
        self.backend_online = True
        self.assertEqual(dispatcher.run_once(), 0, "still inside the backoff window")
        later = datetime.now(timezone.utc) + timedelta(seconds=60)
        self.assertEqual(dispatcher.run_once(later), 1)

        self.assertEqual(outbox.get(event_id)["state"], "delivered")
        self.assertEqual(outbox.counts(), {"pending": 0, "failed": 0})

    def test_failed_events_are_counted_and_never_retried(self) -> None:
        outbox = ObservationOutbox(
            self.database_path,
            "http://127.0.0.1:8080",
            sender=lambda _: (_ for _ in ()).throw(
                BackendDeliveryError("rejected", status_code=422, retryable=False)
            ),
        )
        queued = outbox.enqueue(build_vision_observation(make_prediction()))
        outbox.deliver(str(queued["eventId"]))

        self.assertEqual(outbox.counts(), {"pending": 0, "failed": 1})
        self.assertEqual(
            outbox.due_event_ids(datetime.now(timezone.utc) + timedelta(hours=1)), []
        )

    def test_database_file_is_not_left_open(self) -> None:
        outbox, event_id = self._queue_one()
        outbox.deliver(event_id)
        outbox.counts()
        outbox.pending()
        outbox.due_event_ids()

        # Windows refuses to delete a file that still has an open handle.
        self.database_path.unlink()

    def test_background_thread_delivers_and_stops(self) -> None:
        self.backend_online = True
        outbox, event_id = self._queue_one()
        dispatcher = OutboxDispatcher(outbox, interval_seconds=0.05)
        dispatcher.start()
        self.addCleanup(dispatcher.stop)
        dispatcher.wake()

        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and outbox.get(event_id)["state"] != "delivered":
            time.sleep(0.02)

        self.assertEqual(outbox.get(event_id)["state"], "delivered")
        dispatcher.stop()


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
