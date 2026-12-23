"""Re-export of the packaged faster-whisper batch engine.

The implementation lives in ``dalston.engines.faster_whisper`` so that the
local server can load it from an installed package. This module keeps the
container entry point (``runner.py``) and file-based engine references working.
"""

from dalston.engines.faster_whisper.batch_engine import FasterWhisperBatchEngine

__all__ = ["FasterWhisperBatchEngine"]

if __name__ == "__main__":
    FasterWhisperBatchEngine().run()
