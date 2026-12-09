"""Verify the isolated API image module layout with the public release signer."""

import io
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import yaml

from tests.test_catalog_auto_publish import _package
from tests.test_catalog_auto_publish import signing_key as signing_key


def test_market_image_sdk_loads_without_host_checkout(tmp_path, signing_key):
    from app.infrastructure.mods import trusted_keys

    market = Path(__file__).resolve().parents[1]
    host = market.parents[1] / "xc"
    services = yaml.safe_load((market / "docker-compose.yml").read_text())["services"]
    for service in ("api", "scheduler"):
        build = services[service]["build"]
        assert build["target"] == "trusted-market-runtime"
        assert build["additional_contexts"]["xc_host"] == "${XCAGI_HOST_SOURCE:-../../xc}"

    # Reproduce the exact COPY declarations, then test these bytes in a fresh
    # isolated interpreter without pytest's host path or injected modules.
    runtime = tmp_path / "market-image"
    for line in (market / "Dockerfile").read_text().splitlines():
        if line.startswith("COPY --from=xc_host "):
            *sources, dest = json.loads(line.removeprefix("COPY --from=xc_host "))
            out = runtime / Path(dest).relative_to("/app")
            out.mkdir(parents=True, exist_ok=True)
            for source in sources:
                shutil.copyfile(host / source, out / Path(source).name)
    server = runtime / "modstore_server"
    server.mkdir()
    shutil.copyfile(
        market / "modstore_server/customer_delivery_package.py",
        server / "customer_delivery_package.py",
    )

    signed = runtime / "signed.zip"
    signed.write_bytes(_package("runtime-proof", signing_key=signing_key))
    unsigned = runtime / "unsigned.zip"
    with (
        zipfile.ZipFile(io.BytesIO(signed.read_bytes())) as old,
        zipfile.ZipFile(unsigned, "w") as new,
    ):
        for name in old.namelist():
            if name != "META-INF/signature.json":
                new.writestr(name, old.read(name))
    public = tmp_path / "public.pem"
    public.write_text(trusted_keys.TRUSTED_MOD_PUBLIC_KEYS_PEM[0])
    script = """
from pathlib import Path
import sys
sys.path.insert(0, str(Path.cwd()))
from modstore_server.customer_delivery_package import verify_delivery_package
assert verify_delivery_package(Path("signed.zip").read_bytes())["manifest"]["id"] == "runtime-proof"
try:
    verify_delivery_package(Path("unsigned.zip").read_bytes())
except ValueError:
    pass
else:
    raise AssertionError("unsigned package accepted")
"""
    subprocess.run(
        [sys.executable, "-I", "-c", script],
        cwd=runtime,
        env={**os.environ, "XCAGI_MOD_PUBLIC_KEY": str(public)},
        check=True,
    )
