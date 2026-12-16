"""
Stage 5, step 5: fix a Windows-only packaging gap before deploying with tracing.

    python fix_otel_launcher.py

Why: tracing runs the agents through a small launcher, bin/opentelemetry-instrument.
When the toolkit builds the package on WINDOWS, the installer writes a Windows
launcher (bin/opentelemetry-instrument.exe). AgentCore runs Linux, so it can't use
it and fails with "OpenTelemetry instrumentation executable not found".

This adds the Linux launcher (a 6-line Python script, the same one a Linux
install would create) into the toolkit's cached package. requirements.txt is
unchanged, so the next 'agentcore deploy' reuses this fixed package.
Run it again after any change to requirements.txt (that triggers a rebuild).
"""

import zipfile
from pathlib import Path

PACKAGE = Path(".bedrock_agentcore") / "mini_surveillance" / "dependencies.zip"
LAUNCHER = "bin/opentelemetry-instrument"

# Exactly what pip/uv write for this command on Linux.
SCRIPT = (
    "#!/usr/bin/env python3\n"
    "import re\n"
    "import sys\n"
    "from opentelemetry.instrumentation.auto_instrumentation import run\n"
    "if __name__ == '__main__':\n"
    "    sys.argv[0] = re.sub(r'(-script\\.pyw|\\.exe)?$', '', sys.argv[0])\n"
    "    sys.exit(run())\n"
)

if not PACKAGE.exists():
    raise SystemExit(f"{PACKAGE} not found. Run 'agentcore deploy' once first, so it builds the package.")

with zipfile.ZipFile(PACKAGE) as z:
    names = set(z.namelist())
if LAUNCHER in names:
    raise SystemExit("Already fixed: the Linux launcher is in the package. Run 'agentcore deploy'.")
if not any(n.startswith("opentelemetry/instrumentation/auto_instrumentation/") for n in names):
    raise SystemExit("The tracing package isn't in the build. Is aws-opentelemetry-distro in requirements.txt?")

info = zipfile.ZipInfo(LAUNCHER)
info.create_system = 3                       # mark it as a Unix file...
info.external_attr = (0o100755 << 16)        # ...that is executable (chmod 755)
info.compress_type = zipfile.ZIP_DEFLATED
with zipfile.ZipFile(PACKAGE, "a") as z:
    z.writestr(info, SCRIPT.encode())

print(f"Added the Linux launcher {LAUNCHER} to {PACKAGE}.")
print("Now run: agentcore deploy")
