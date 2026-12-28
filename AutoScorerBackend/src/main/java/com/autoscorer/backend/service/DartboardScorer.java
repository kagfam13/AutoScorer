package com.autoscorer.backend.service;

import com.autoscorer.backend.api.ApiModels.PointMm;
import com.autoscorer.backend.api.ApiModels.ScoringResult;
import org.springframework.stereotype.Component;

import java.util.List;

@Component
public class DartboardScorer {
    private static final double INNER_BULL_RADIUS_MM = 6.35;
    private static final double OUTER_BULL_RADIUS_MM = 15.9;
    private static final double TREBLE_INNER_RADIUS_MM = 99.0;
    private static final double TREBLE_OUTER_RADIUS_MM = 107.0;
    private static final double DOUBLE_INNER_RADIUS_MM = 162.0;
    private static final double BOARD_RADIUS_MM = 170.0;
    private static final List<Integer> CLOCKWISE_SECTORS = List.of(
            20, 1, 18, 4, 13, 6, 10, 15, 2, 17,
            3, 19, 7, 16, 8, 11, 14, 9, 12, 5);

    public ScoringResult score(PointMm point) {
        if (point == null || point.x() == null || point.y() == null
                || !Double.isFinite(point.x()) || !Double.isFinite(point.y())) {
            throw new ApiException(org.springframework.http.HttpStatus.UNPROCESSABLE_ENTITY,
                    "invalid_coordinate", "A finite board coordinate is required");
        }

        double radius = Math.hypot(point.x(), point.y());
        if (radius > BOARD_RADIUS_MM) {
            return result("miss", null, 0, 0);
        }
        if (radius <= INNER_BULL_RADIUS_MM) {
            return result("inner_bull", null, 2, 50);
        }
        if (radius <= OUTER_BULL_RADIUS_MM) {
            return result("outer_bull", null, 1, 25);
        }

        int sectorIndex = (int) Math.floor((clockwiseAngleDegrees(point) + 9.0) / 18.0)
                % CLOCKWISE_SECTORS.size();
        int number = CLOCKWISE_SECTORS.get(sectorIndex);
        if (radius >= TREBLE_INNER_RADIUS_MM && radius <= TREBLE_OUTER_RADIUS_MM) {
            return result("triple", number, 3, number * 3);
        }
        if (radius >= DOUBLE_INNER_RADIUS_MM && radius <= BOARD_RADIUS_MM) {
            return result("double", number, 2, number * 2);
        }
        return result("single", number, 1, number);
    }

    private static double clockwiseAngleDegrees(PointMm point) {
        double degrees = Math.toDegrees(Math.atan2(point.x(), point.y()));
        return (degrees + 360.0) % 360.0;
    }

    private static ScoringResult result(
            String segment,
            Integer number,
            int multiplier,
            int points) {
        return new ScoringResult(segment, number, multiplier, points, "continue", 0);
    }
}
