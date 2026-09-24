from pathlib import Path


def test_scale_transaction_state_is_initialized_before_build_ui():
    text = (Path(__file__).resolve().parents[1] / "visualize_annotation_reviewer.py").read_text(encoding="utf-8")
    main = text.index("class MainWindow(QMainWindow):")
    build = text.index("        self._build_ui()", main)
    for assignment in (
        "        self.scale_edit_active = False",
        "        self.scale_pending_bars:",
        "        self.scale_pending_constraints:",
        "        self.scale_selected_lines:",
        "        self.scale_angle_editor:",
    ):
        assert main < text.index(assignment, main) < build


def test_startup_exception_is_persisted_instead_of_silent_exit():
    text = (Path(__file__).resolve().parents[1] / "visualize_annotation_reviewer.py").read_text(encoding="utf-8")
    assert "def write_startup_error_log" in text
    assert "annotation_reviewer_startup_error.log" in text
    assert "Annotation Reviewer startup failed" in text
