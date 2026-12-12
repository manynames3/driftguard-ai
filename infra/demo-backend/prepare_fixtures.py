"""Prepare each exact fixture once during the Lambda image build."""
import hashlib
import gzip
import shutil
from pathlib import Path
import subprocess

from demo_scenarios import DEMO_SCENARIOS


shared = Path("/opt/initialized")
shared.mkdir()
requirements = set()
for text in {scenario.get(field) for scenario in DEMO_SCENARIOS.values()
             for field in ("terraform_hcl", "first_draft") if scenario.get(field)}:
    hcl = text.strip().encode()
    directory = Path("/opt/fixtures") / hashlib.sha256(hcl).hexdigest()
    directory.mkdir(parents=True)
    (directory / "main.tf").write_bytes(hcl)
    requirements.add(hcl.split(b"\n}\n", 1)[0] + b"\n}\n")

# One shared provider installation, only for fixtures with identical requirements.
if len(requirements) != 1:
    raise ValueError("The demo fixtures must have identical provider requirements.")
(shared / "main.tf").write_bytes(requirements.pop())
subprocess.run(["terraform", "init", "-backend=false", "-get=false", "-input=false", "-no-color"],
               cwd=shared, check=True, timeout=360)
for directory in Path("/opt/fixtures").iterdir():
    shutil.copyfile(shared / ".terraform.lock.hcl", directory / ".terraform.lock.hcl")

# Lambda demand-pages container files. Reading a compressed archive once
# avoids repeatedly scanning a large provider executable on the image mount.
provider, = (shared / ".terraform").rglob("terraform-provider-aws_*")
with provider.open("rb") as source, gzip.open(str(provider) + ".gz", "wb", compresslevel=1) as archive:
    shutil.copyfileobj(source, archive, length=1024 * 1024)
provider.unlink()
