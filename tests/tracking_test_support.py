"""Accept the new-session setup in tests focused on canvas tracking behavior."""
from unittest.mock import patch


def accept_tracking_setup(test):
    prompt = patch('ui.window.MainWindow.prompt_tracking_setup', return_value=True)
    prompt.start()
    test.addCleanup(prompt.stop)
