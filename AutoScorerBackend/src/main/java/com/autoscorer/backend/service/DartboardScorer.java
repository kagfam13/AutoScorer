package com.autoscorer.backend.service;

import com.autoscorer.backend.api.ApiModels.PointMm;
import com.autoscorer.backend.api.ApiModels.ScoringResult;
import com.autoscorer.backend.api.ApiModels.SegmentPreview;
import org.springframework.stereotype.Component;

import java.util.List;

import static com.autoscorer.backend.service.ContractValues.*;

@Component
public class DartboardScorer {
    private static final double INNER_BULL_RADIUS_MM = 6.35;
    private static final double OUTER_BULL_RADIUS_MM = 15.9;
    private static final double TREBLE_INNER_RADIUS_MM = 99.0;
    private static final double TREBLE_OUTER_RADIUS_MM = 107.0;
    private static final double DOUBLE_INNER_RADIUS_MM = 162.0;
    private static final double BOARD_RADIUS_MM = 170.0;
    private static final double[] RING_RADII_MM = {
            INNER_BULL_RADIUS_MM, OUTER_BULL_RADIUS_MM, TREBLE_INNER_RADIUS_MM,
            TREBLE_OUTER_RADIUS_MM, DOUBLE_INNER_RADIUS_MM, BOARD_RADIUS_MM};
    private static final double SECTOR_WIDTH_DEGREES = 18.0;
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
            return result(SEGMENT_MISS, null, 0, 0);
        }
        if (radius <= INNER_BULL_RADIUS_MM) {
            return result(SEGMENT_INNER_BULL, null, 2, 50);
        }
        if (radius <= OUTER_BULL_RADIUS_MM) {
            return result(SEGMENT_OUTER_BULL, null, 1, 25);
        }

        int sectorIndex = (int) Math.floor(
                (clockwiseAngleDegrees(point) + SECTOR_WIDTH_DEGREES / 2) / SECTOR_WIDTH_DEGREES)
                % CLOCKWISE_SECTORS.size();
        int number = CLOCKWISE_SECTORS.get(sectorIndex);
        if (radius >= TREBLE_INNER_RADIUS_MM && radius <= TREBLE_OUTER_RADIUS_MM) {
            return result(SEGMENT_TRIPLE, number, 3, number * 3);
        }
        if (radius >= DOUBLE_INNER_RADIUS_MM && radius <= BOARD_RADIUS_MM) {
            return result(SEGMENT_DOUBLE, number, 2, number * 2);
        }
        return result(SEGMENT_SINGLE, number, 1, number);
    }

    /**
     * Board geometry only: the segment a coordinate falls into and how far it is from the
     * nearest scoring boundary. It applies no game rules and is never a recorded score.
     */
    public SegmentPreview preview(PointMm point) {
        ScoringResult nominal = score(point);
        return new SegmentPreview(
                nominal.segment(), nominal.segmentNumber(), nominal.multiplier(),
                nominal.points(), boundaryDistanceMm(point));
    }

    private static double boundaryDistanceMm(PointMm point) {
        double radius = Math.hypot(point.x(), point.y());
        double distance = Double.MAX_VALUE;
        for (double ringRadius : RING_RADII_MM) {
            distance = Math.min(distance, Math.abs(radius - ringRadius));
        }
        if (radius >= OUTER_BULL_RADIUS_MM && radius <= BOARD_RADIUS_MM) {
            // Sector wires lie at 9 + 18k degrees; the offset is zero on a wire.
            double offset = (clockwiseAngleDegrees(point) + SECTOR_WIDTH_DEGREES / 2)
                    % SECTOR_WIDTH_DEGREES;
            double wireAngle = Math.min(offset, SECTOR_WIDTH_DEGREES - offset);
            distance = Math.min(distance, radius * Math.sin(Math.toRadians(wireAngle)));
        }
        return Math.round(distance * 10.0) / 10.0;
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
        return new ScoringResult(segment, number, multiplier, points, OUTCOME_CONTINUE, 0);
    }
}
