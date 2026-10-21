"""Cancelable loading jobs; never mutate the session currently displayed by Qt."""
from threading import Event, Thread


class DocumentLoadJob:
    def __init__(self, operation, cleanup=None):
        self.operation=operation
        self.cleanup=cleanup
        self.cancelled=Event()
        self.done=Event()
        self.result=self.error=None

    def start(self):
        Thread(target=self.run,daemon=True,name='annotation-load').start()

    def run(self):
        try:
            if self.cancelled.is_set():
                return
            value=self.operation(self.cancelled.is_set)
            if self.cancelled.is_set():
                if self.cleanup and value is not None:
                    self.cleanup(value)
            else:
                self.result=value
        except Exception as exc:
            self.error=exc
        finally:
            self.done.set()

    def cancel(self):
        self.cancelled.set()
        if self.done.is_set() and self.result is not None:
            if self.cleanup:
                self.cleanup(self.result)
            self.result=None
