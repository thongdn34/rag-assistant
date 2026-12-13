"""onnxruntime (voice activity detection) reports to a Microsoft collector unless the image turns it off."""

import os
import subprocess
import sys
from pathlib import Path

# onnxruntime 1.32 writes this as soon as it is imported with telemetry on, also without a network.
SESSION_FILE = Path("/tmp/.ses")


def test_onnxruntime_telemetry_is_off() -> None:
    # Checked first: without the variable, the import below would try to send.
    assert os.environ.get("ORT_DISABLE_TELEMETRY") == "1"
    subprocess.run([sys.executable, "-c", "import onnxruntime"], check=True)
    assert not SESSION_FILE.exists()
