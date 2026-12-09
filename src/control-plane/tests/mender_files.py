"""Small but real Mender artifacts (``.mender`` tars) for upload tests."""

from __future__ import annotations

import gzip
import io
import json
import lzma
import tarfile


def _tar(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for name, content in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def mender_artifact(
    artifact_name: str = "meteor-os-2",
    device_types: tuple[str, ...] = (),
    *,
    version: int = 3,
    compression: str = "gz",
    payload: bytes = b"rootfs",
) -> bytes:
    """A ``.mender`` file as mender-artifact writes it: version, manifest, header, then data."""
    if version == 3:
        info = {
            "payloads": [{"type": "rootfs-image"}],
            "artifact_provides": {"artifact_name": artifact_name},
            "artifact_depends": {"device_type": list(device_types)},
        }
    else:
        info = {
            "updates": [{"type": "rootfs-image"}],
            "device_types_compatible": list(device_types),
            "artifact_name": artifact_name,
        }
    header = _tar({"header-info": json.dumps(info).encode()})
    packed = gzip.compress(header) if compression == "gz" else lzma.compress(header)
    data = gzip.compress(_tar({"rootfs.img": payload}))
    return _tar(
        {
            "version": json.dumps({"format": "mender", "version": version}).encode(),
            "manifest": b"0000 header.tar." + compression.encode() + b"\n",
            f"header.tar.{compression}": packed,
            "data/0000.tar.gz": data,
        }
    )
