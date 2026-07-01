from slicead.infrastructure.deskew_engine import DeskewEngine


def test_deskew_trigger_threshold_is_more_sensitive():
    assert DeskewEngine.ANGLE_TRIGGER_DEGREES == 0.2
    assert DeskewEngine._should_apply_angle(0.2) is True
    assert DeskewEngine._should_apply_angle(0.19) is False


def test_deskew_angle_estimation_uses_detected_text_boxes():
    result = [
        ([[0, 0], [100, 1], [100, 12], [0, 11]], "alpha", 0.9),
        ([[0, 0], [100, 3], [100, 14], [0, 11]], "beta", 0.9),
        ([[0, 0], [100, 2], [100, 14], [0, 12]], "gamma", 0.9),
    ]

    angle = DeskewEngine._estimate_skew_angle(result)

    assert 1.0 < angle < 2.0
    assert DeskewEngine._should_apply_angle(angle) is True
