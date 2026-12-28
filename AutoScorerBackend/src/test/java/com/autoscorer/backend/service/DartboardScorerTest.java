package com.autoscorer.backend.service;

import com.autoscorer.backend.api.ApiModels.PointMm;
import com.autoscorer.backend.api.ApiModels.ScoringResult;
import org.junit.jupiter.api.Test;

import static org.assertj.core.api.Assertions.assertThat;

class DartboardScorerTest {
    private final DartboardScorer scorer = new DartboardScorer();

    @Test
    void scoresSectorAndRingAtBoardCoordinates() {
        assertDart(new PointMm(0.0, 100.0), "triple", 20, 60);
        assertDart(new PointMm(0.0, 150.0), "single", 20, 20);
        assertDart(new PointMm(0.0, 165.0), "double", 20, 40);
        assertDart(new PointMm(0.0, 0.0), "inner_bull", null, 50);
    }

    @Test
    void usesClockwiseNumberingAndScoresOuterRadiiCorrectly() {
        assertDart(new PointMm(30.0, 100.0), "triple", 1, 3);
        assertDart(new PointMm(0.0, 10.0), "outer_bull", null, 25);
        assertDart(new PointMm(0.0, 171.0), "miss", null, 0);
    }

    private void assertDart(
            PointMm point,
            String segment,
            Integer number,
            int points) {
        ScoringResult result = scorer.score(point);
        assertThat(result.segment()).isEqualTo(segment);
        assertThat(result.segmentNumber()).isEqualTo(number);
        assertThat(result.points()).isEqualTo(points);
    }
}
