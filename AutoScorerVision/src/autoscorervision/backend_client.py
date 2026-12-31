from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import sqlite3
import threading
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import UUID, uuid4


logger = logging.getLogger(__name__)

_OBSERVATION_PATH = "/api/v1/vision/observations"
_RETRYABLE_HTTP_STATUSES = {408, 425, 429}
_MAX_RETRY_DELAY_SECONDS = 30.0


def retry_delay_seconds(attempts: int) -> float:
    """Wait before the next delivery attempt after `attempts` failed attempts."""
    if attempts <= 0:
        return 0.0
    return min(_MAX_RETRY_DELAY_SECONDS, 2.0 * 2 ** (attempts - 1))


class BackendDeliveryError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool = True,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


def build_vision_observation(prediction: dict[str, object]) -> dict[str, object]:
    cameras = prediction.get("cameras")
    fusion = prediction.get("fusion")
    if not isinstance(cameras, list) or not cameras:
        raise ValueError("Prediction must contain at least one camera result")
    if not isinstance(fusion, dict):
        raise ValueError("Prediction must contain a fusion result")

    captured_at = prediction.get("capturedAt")
    if not isinstance(captured_at, str):
        raise ValueError("Prediction must contain a capture timestamp")
    try:
        parsed_timestamp = datetime.fromisoformat(captured_at.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError("Prediction capture timestamp must be RFC 3339") from error
    if parsed_timestamp.tzinfo is None:
        raise ValueError("Prediction capture timestamp must include a timezone")

    camera_ids = fusion.get("cameraIds", [])
    if (
        not isinstance(camera_ids, list)
        or any(
            not isinstance(camera_id, int) or isinstance(camera_id, bool)
            for camera_id in camera_ids
        )
        or len(set(camera_ids)) != len(camera_ids)
    ):
        raise ValueError("Fusion cameraIds must be a list of unique integers")
    fusion_status = fusion.get("status")
    supplied_event_id = prediction.get("eventId")
    try:
        event_id = (
            str(uuid4())
            if supplied_event_id is None
            else str(UUID(str(supplied_event_id)))
        )
    except ValueError as error:
        raise ValueError("Prediction eventId must be a UUID") from error

    camera_evidence = []
    for camera in cameras:
        if not isinstance(camera, dict):
            raise ValueError("Each camera result must be an object")
        camera_id = camera.get("cameraId")
        status = camera.get("status")
        image_point = camera.get("imagePoint")
        board_point = camera.get("boardMm")
        ranking_margin = camera.get("score")
        detail = camera.get("detail")
        if not isinstance(camera_id, int) or isinstance(camera_id, bool) or camera_id < 0:
            raise ValueError("Camera result must contain a non-negative cameraId")
        if not isinstance(status, str):
            raise ValueError("Camera result must contain a status")

        camera_evidence.append(
            {
                "cameraId": camera_id,
                "status": status,
                "contributesToEstimate": (
                    fusion_status in ("agreement", "outlier_review")
                    and camera_id in camera_ids
                ),
                "imagePointPx": image_point,
                "boardPointMm": board_point,
                "rankingMargin": ranking_margin,
                "detail": detail,
            }
        )

    estimate = {
        "status": fusion_status,
        "boardPointMm": fusion.get("boardMm"),
        "cameraIds": camera_ids,
        "outlierCameraIds": fusion.get("outlierCameraIds", []),
        "maxDisagreementMm": fusion.get("maxDisagreementMm"),
        "toleranceMm": fusion.get("toleranceMm"),
        "reviewRequired": True,
        "detail": fusion.get("detail"),
    }

    model_type = prediction.get("modelType")
    if not isinstance(model_type, str) or not model_type:
        raise ValueError("Prediction must contain a model version")
    return {
        "schemaVersion": "1.0",
        "eventId": event_id,
        "producer": "autoscorer-vision",
        "modelVersion": f"{model_type}/1",
        "capturedAt": captured_at,
        "coordinateSystem": "dartboard-mm-v1",
        "estimate": estimate,
        "cameraEvidence": camera_evidence,
    }


class BackendObservationClient:
    def __init__(self, base_url: str, timeout_seconds: float = 3.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    def post(self, payload: dict[str, object]) -> dict[str, object]:
        request = Request(
            f"{self.base_url}{_OBSERVATION_PATH}",
            data=json.dumps(payload, allow_nan=False).encode("utf-8"),
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                status_code = response.status
                response_body = response.read()
        except HTTPError as error:
            response_body = error.read()
            message = _http_error_message(error.code, response_body)
            retryable = (
                error.code >= 500 or error.code in _RETRYABLE_HTTP_STATUSES
            )
            raise BackendDeliveryError(
                message,
                status_code=error.code,
                retryable=retryable,
            ) from error
        except (URLError, TimeoutError, OSError) as error:
            raise BackendDeliveryError(
                f"Could not reach Java backend: {error}"
            ) from error

        if status_code not in (200, 202):
            raise BackendDeliveryError(
                f"Unexpected Java backend response status {status_code}",
                status_code=status_code,
                retryable=status_code >= 500,
            )
        try:
            receipt = json.loads(response_body)
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise BackendDeliveryError(
                "Java backend returned an invalid JSON receipt",
                status_code=status_code,
            ) from error
        if not isinstance(receipt, dict):
            raise BackendDeliveryError(
                "Java backend receipt must be a JSON object",
                status_code=status_code,
                retryable=False,
            )
        if receipt.get("eventId") != payload["eventId"]:
            raise BackendDeliveryError(
                "Java backend receipt eventId does not match the submitted event",
                status_code=status_code,
                retryable=False,
            )
        required_receipt_fields = {
            "observationId",
            "eventId",
            "state",
            "duplicate",
            "gameId",
        }
        if not required_receipt_fields.issubset(receipt):
            raise BackendDeliveryError(
                "Java backend receipt is missing required contract fields",
                status_code=status_code,
                retryable=False,
            )
        try:
            UUID(receipt["observationId"])
            if receipt["gameId"] is not None:
                UUID(receipt["gameId"])
        except (TypeError, ValueError) as error:
            raise BackendDeliveryError(
                "Java backend receipt contains an invalid UUID",
                status_code=status_code,
                retryable=False,
            ) from error
        if (
            receipt["state"] not in ("pending_review", "pending_without_active_game")
            or not isinstance(receipt["duplicate"], bool)
        ):
            raise BackendDeliveryError(
                "Java backend receipt does not match the observation contract",
                status_code=status_code,
                retryable=False,
            )
        return receipt


class ObservationOutbox:
    def __init__(
        self,
        path: Path,
        backend_url: str,
        timeout_seconds: float = 3.0,
        sender: Callable[[dict[str, object]], dict[str, object]] | None = None,
    ) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._client = BackendObservationClient(backend_url, timeout_seconds)
        self._sender = sender or self._client.post
        self._delivery_lock = threading.Lock()
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS observation_outbox (
                    event_id TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    state TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    receipt_json TEXT,
                    created_at TEXT NOT NULL,
                    last_attempt_at TEXT
                )
                """
            )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        # sqlite3's own context manager only commits; close explicitly so the
        # database file is never held open (Windows cannot delete open files).
        connection = sqlite3.connect(self.path, timeout=5)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def enqueue(self, payload: dict[str, object]) -> dict[str, object]:
        serialized = json.dumps(
            payload,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        event_id = payload.get("eventId")
        if not isinstance(event_id, str):
            raise ValueError("Observation payload must contain an eventId")

        with self._connect() as connection:
            existing = connection.execute(
                """
                SELECT payload_json, state, attempts, last_error, receipt_json,
                       created_at, last_attempt_at
                FROM observation_outbox
                WHERE event_id = ?
                """,
                (event_id,),
            ).fetchone()
            if existing is not None:
                if existing[0] != serialized:
                    raise ValueError("An eventId cannot be reused with a different payload")
                return _outbox_record(event_id, existing)

            created_at = _utc_now()
            connection.execute(
                """
                INSERT INTO observation_outbox (
                    event_id, payload_json, state, created_at
                ) VALUES (?, ?, 'pending_delivery', ?)
                """,
                (event_id, serialized, created_at),
            )
        return {
            "eventId": event_id,
            "state": "pending_delivery",
            "attempts": 0,
            "lastError": None,
            "backendReceipt": None,
            "createdAt": created_at,
            "lastAttemptAt": None,
        }

    def deliver(self, event_id: str) -> dict[str, object]:
        # Serialized so the background dispatcher and a manual retry cannot
        # attempt the same event concurrently and double-count attempts.
        with self._delivery_lock:
            return self._deliver(event_id)

    def _deliver(self, event_id: str) -> dict[str, object]:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT payload_json, state, attempts, last_error, receipt_json,
                       created_at, last_attempt_at
                FROM observation_outbox
                WHERE event_id = ?
                """,
                (event_id,),
            ).fetchone()
        if row is None:
            raise KeyError(f"Unknown observation eventId: {event_id}")
        record = _outbox_record(event_id, row)
        if record["state"] == "delivered":
            return record

        payload = json.loads(row[0])
        last_attempt_at = _utc_now()
        attempts = int(row[2]) + 1
        try:
            receipt = self._sender(payload)
        except BackendDeliveryError as error:
            state = "pending_delivery" if error.retryable else "failed"
            self._update_delivery(
                event_id,
                state=state,
                attempts=attempts,
                error=str(error),
                receipt=None,
                last_attempt_at=last_attempt_at,
            )
        else:
            self._update_delivery(
                event_id,
                state="delivered",
                attempts=attempts,
                error=None,
                receipt=receipt,
                last_attempt_at=last_attempt_at,
            )
        return self.get(event_id)

    def pending(self) -> list[dict[str, object]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT event_id, payload_json, state, attempts, last_error,
                       receipt_json, created_at, last_attempt_at
                FROM observation_outbox
                WHERE state != 'delivered'
                ORDER BY created_at, event_id
                """
            ).fetchall()
        return [
            _outbox_record(row[0], row[1:])
            for row in rows
        ]

    def due_event_ids(self, now: datetime | None = None) -> list[str]:
        """Events waiting for delivery whose retry backoff has elapsed."""
        current = now or datetime.now(timezone.utc)
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT event_id, attempts, last_attempt_at
                FROM observation_outbox
                WHERE state = 'pending_delivery'
                ORDER BY created_at, event_id
                """
            ).fetchall()
        due = []
        for event_id, attempts, last_attempt_at in rows:
            if last_attempt_at is None:
                due.append(event_id)
                continue
            last_attempt = datetime.fromisoformat(last_attempt_at.replace("Z", "+00:00"))
            if current >= last_attempt + timedelta(seconds=retry_delay_seconds(attempts)):
                due.append(event_id)
        return due

    def counts(self) -> dict[str, int]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT state, COUNT(*) FROM observation_outbox
                WHERE state != 'delivered' GROUP BY state
                """
            ).fetchall()
        counts = dict(rows)
        return {
            "pending": int(counts.get("pending_delivery", 0)),
            "failed": int(counts.get("failed", 0)),
        }

    def get(self, event_id: str) -> dict[str, object]:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT payload_json, state, attempts, last_error, receipt_json,
                       created_at, last_attempt_at
                FROM observation_outbox
                WHERE event_id = ?
                """,
                (event_id,),
            ).fetchone()
        if row is None:
            raise KeyError(f"Unknown observation eventId: {event_id}")
        return _outbox_record(event_id, row)

    def _update_delivery(
        self,
        event_id: str,
        *,
        state: str,
        attempts: int,
        error: str | None,
        receipt: dict[str, object] | None,
        last_attempt_at: str,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE observation_outbox
                SET state = ?, attempts = ?, last_error = ?, receipt_json = ?,
                    last_attempt_at = ?
                WHERE event_id = ?
                """,
                (
                    state,
                    attempts,
                    error,
                    None if receipt is None else json.dumps(receipt, allow_nan=False),
                    last_attempt_at,
                    event_id,
                ),
            )


def _outbox_record(event_id: str, row: tuple[object, ...]) -> dict[str, object]:
    _, state, attempts, error, receipt_json, created_at, last_attempt_at = row
    return {
        "eventId": event_id,
        "state": state,
        "attempts": attempts,
        "lastError": error,
        "backendReceipt": None if receipt_json is None else json.loads(receipt_json),
        "createdAt": created_at,
        "lastAttemptAt": last_attempt_at,
    }


class OutboxDispatcher:
    """Background worker that keeps delivering queued observations."""

    def __init__(self, outbox: ObservationOutbox, interval_seconds: float = 1.0) -> None:
        self._outbox = outbox
        self._interval = interval_seconds
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._run,
            name="observation-outbox-dispatcher",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._thread = None

    def wake(self) -> None:
        """Attempt deliveries now instead of waiting for the next interval."""
        self._wake.set()

    def run_once(self, now: datetime | None = None) -> int:
        delivered = 0
        for event_id in self._outbox.due_event_ids(now):
            if self._stop.is_set():
                break
            try:
                record = self._outbox.deliver(event_id)
            except Exception:
                logger.exception("Unexpected error delivering observation %s", event_id)
                continue
            if record["state"] == "delivered":
                delivered += 1
            else:
                logger.warning(
                    "Observation %s not delivered (attempt %s, %s): %s",
                    event_id,
                    record["attempts"],
                    record["state"],
                    record["lastError"],
                )
        return delivered

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(self._interval)
            self._wake.clear()
            if self._stop.is_set():
                break
            self.run_once()


def _http_error_message(status_code: int, body: bytes) -> str:
    try:
        problem = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        problem = None
    if isinstance(problem, dict):
        detail = problem.get("detail") or problem.get("title")
        if isinstance(detail, str) and detail:
            return f"Java backend returned HTTP {status_code}: {detail}"
    return f"Java backend returned HTTP {status_code}"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00",
        "Z",
    )
