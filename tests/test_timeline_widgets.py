from __future__ import annotations

import unittest

from PySide6.QtWidgets import QApplication

from ui.timeline_widgets import SeekSlider


class SeekSliderReviewRangeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_review_ranges_are_kept_separate_from_candidate_ranges(self) -> None:
        slider = SeekSlider()
        candidate = [(1, 3, (80, 160, 220), "1")]
        review = [
            (1, 1, (100, 255, 100)),
            (3, 3, (100, 180, 100)),
        ]

        slider.set_marks(
            id_ranges=[],
            analysis_start=None,
            analysis_end=None,
            capture_frame=None,
            binding_ranges=candidate,
            review_ranges=review,
        )

        self.assertEqual(slider.binding_ranges, candidate)
        self.assertEqual(slider.review_ranges, review)

    def test_clearing_marks_clears_review_ranges(self) -> None:
        slider = SeekSlider()
        slider.set_marks(
            id_ranges=[],
            analysis_start=None,
            analysis_end=None,
            capture_frame=None,
            review_ranges=[(4, 8, (255, 100, 100))],
        )
        slider.set_marks(
            id_ranges=[],
            analysis_start=None,
            analysis_end=None,
            capture_frame=None,
        )

        self.assertEqual(slider.review_ranges, [])

    def test_event_ranges_are_kept_as_an_independent_timeline_layer(self) -> None:
        slider = SeekSlider()
        events = [
            (2, 4, "bee_slip"),
            (7, 9, "loss_or_blur"),
        ]

        slider.set_marks(
            id_ranges=[],
            analysis_start=None,
            analysis_end=None,
            capture_frame=None,
            event_ranges=events,
        )

        self.assertEqual(slider.event_ranges, events)


if __name__ == "__main__":
    unittest.main()
