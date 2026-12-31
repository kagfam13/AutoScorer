package com.autoscorer.backend.service;

import com.autoscorer.backend.api.ApiModels.PointMm;
import com.autoscorer.backend.api.ApiModels.ScoringResult;
import com.autoscorer.backend.api.ApiModels.SegmentPreview;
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

    @Test
    void previewReportsSegmentAndDistanceToTheNearestRing() {
        assertThat(scorer.preview(new PointMm(0.0, 103.0)))
                .isEqualTo(new SegmentPreview("triple", 20, 3, 60, 4.0));
        assertThat(scorer.preview(new PointMm(0.0, 165.0)))
                .isEqualTo(new SegmentPreview("double", 20, 2, 40, 3.0));
        assertThat(scorer.preview(new PointMm(0.0, 100.123)).boundaryDistanceMm()).isEqualTo(1.1);
    }

    @Test
    void previewMeasuresPerpendicularDistanceToTheNearestSectorWire() {
        // 4 degrees from the 20/1 wire at 9 degrees: 130 mm * sin(4 degrees) = 9.07 mm
        assertThat(scorer.preview(polar(130.0, 5.0)))
                .isEqualTo(new SegmentPreview("single", 20, 1, 20, 9.1));
        // 1 degree from the wire, measured from the other side of it
        assertThat(scorer.preview(polar(135.0, 10.0)).boundaryDistanceMm()).isEqualTo(2.4);
        assertThat(scorer.preview(polar(130.0, 9.0)).boundaryDistanceMm()).isZero();
        assertThat(scorer.preview(polar(130.0, 351.0)).boundaryDistanceMm()).isZero();
    }

    @Test
    void previewHandlesBullAndMissWithoutSectorWires() {
        assertThat(scorer.preview(new PointMm(0.0, 2.35)))
                .isEqualTo(new SegmentPreview("inner_bull", null, 2, 50, 4.0));
        // 9 degrees is a wire angle, but wires only exist between the outer bull and the rim
        assertThat(scorer.preview(polar(12.0, 9.0)))
                .isEqualTo(new SegmentPreview("outer_bull", null, 1, 25, 3.9));
        assertThat(scorer.preview(polar(175.0, 9.0)))
                .isEqualTo(new SegmentPreview("miss", null, 0, 0, 5.0));
        assertThat(scorer.preview(new PointMm(0.0, 300.0)).boundaryDistanceMm()).isEqualTo(130.0);
    }

    // Clockwise degrees from +Y, the same convention the scorer uses.
    private static PointMm polar(double radiusMm, double clockwiseDegrees) {
        double radians = Math.toRadians(clockwiseDegrees);
        return new PointMm(radiusMm * Math.sin(radians), radiusMm * Math.cos(radians));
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
