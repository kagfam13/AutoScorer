package com.autoscorer.backend.api;

import com.autoscorer.backend.api.ApiModels.*;
import com.autoscorer.backend.service.GameService;
import com.autoscorer.backend.service.ObservationService;
import jakarta.validation.Valid;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

import java.util.UUID;

@RestController
@RequestMapping("/api/v1")
public class BackendController {
    private final ObservationService observations;
    private final GameService games;

    public BackendController(ObservationService observations, GameService games) {
        this.observations = observations;
        this.games = games;
    }

    @PostMapping("/vision/observations")
    public ResponseEntity<ObservationReceipt> ingest(
            @Valid @RequestBody VisionObservation observation) {
        ObservationReceipt receipt = observations.ingest(observation);
        return ResponseEntity.status(receipt.duplicate() ? HttpStatus.OK : HttpStatus.ACCEPTED)
                .body(receipt);
    }

    @GetMapping("/observations/pending")
    public PendingObservations pending(
            @RequestParam(required = false) UUID gameId,
            @RequestParam(defaultValue = "25") int limit,
            @RequestParam(required = false) String cursor) {
        return observations.pending(gameId, limit, cursor);
    }

    @GetMapping("/observations/{observationId}")
    public ObservationRecord getObservation(@PathVariable UUID observationId) {
        return observations.get(observationId);
    }

    @PostMapping("/observations/{observationId}/confirm")
    public ScoredObservation confirm(
            @PathVariable UUID observationId,
            @Valid @RequestBody ReviewCommand command) {
        return observations.confirm(observationId, command);
    }

    @PostMapping("/observations/{observationId}/correct")
    public ScoredObservation correct(
            @PathVariable UUID observationId,
            @Valid @RequestBody CorrectionCommand command) {
        return observations.correct(observationId, command);
    }

    @PostMapping("/observations/{observationId}/reject")
    public ObservationRecord reject(
            @PathVariable UUID observationId,
            @Valid @RequestBody RejectCommand command) {
        return observations.reject(observationId, command);
    }

    @PostMapping("/games")
    public ResponseEntity<GameState> startGame(@Valid @RequestBody StartGameCommand command) {
        return ResponseEntity.status(HttpStatus.CREATED).body(games.start(command));
    }

    @GetMapping("/games/active")
    public GameState activeGame() {
        return games.getActive();
    }

    @GetMapping("/games/{gameId}")
    public GameState getGame(@PathVariable UUID gameId) {
        return games.get(gameId);
    }

    @PostMapping("/games/{gameId}/undo")
    public UndoResult undo(
            @PathVariable UUID gameId,
            @Valid @RequestBody UndoCommand command) {
        return games.undo(gameId, command.expectedGameRevision());
    }

    @PostMapping("/games/{gameId}/darts")
    public ResponseEntity<ScoredObservation> recordManualDart(
            @PathVariable UUID gameId,
            @Valid @RequestBody ManualDartCommand command) {
        return ResponseEntity.status(HttpStatus.CREATED)
                .body(observations.recordManualDart(gameId, command));
    }

    @GetMapping("/games/{gameId}/darts")
    public DartHistory dartHistory(
            @PathVariable UUID gameId,
            @RequestParam(defaultValue = "30") int limit) {
        return games.history(gameId, limit);
    }
}
