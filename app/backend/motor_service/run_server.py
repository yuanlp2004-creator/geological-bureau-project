"""Run the standalone motor API without loading GeoSpectrum or connecting hardware by default."""
import sys
from pathlib import Path


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    if __package__:
        from .rtumotor_api.cli import main
    else:
        from rtumotor_api.cli import main

    # Keep local credentials and logs outside the source tree. An explicit
    # --runtime-dir on the command line takes precedence over this default.
    runtime = Path(__file__).resolve().parents[2] / ".local" / "runtime" / "motor_service"
    main(["--runtime-dir", str(runtime), *sys.argv[1:]])
