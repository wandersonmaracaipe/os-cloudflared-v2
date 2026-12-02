#!/usr/bin/env python3
"""
Builds FreeBSD PKG packages and repository metadata (packagesite.pkg, data.pkg)
for os-cloudflared-v2 and cloudflared without requiring a FreeBSD host.
"""

import argparse
import glob
import hashlib
import io
import json
import os
import re
import subprocess
import tarfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGES_DIR = ROOT / "packages"
SRC_DIR = ROOT / "src"

ZBASE32_ALPHABET = "ybndrfg8ejkmcpqxot1uwisza345h769"

RC_CLOUDFLARED = """#!/bin/sh

# PROVIDE: cloudflared
# REQUIRE: cleanvar DAEMON NETWORKING
#
# Options to configure cloudflared via /etc/rc.conf:
#
# cloudflared_enable (bool)\tEnable service on boot
# \t\t\t\tDefault: NO
#
# cloudflared_conf (str)\tConfig file to use
# \t\t\t\tDefault: /usr/local/etc/cloudflared/config.yml
#
# cloudflared_mode (str)\tMode to run cloudflared as (e.g. 'tunnel',
# \t\t\t\tor 'proxy-dns'). Should you use the default, a free
# \t\t\t\ttunnel is set up for you.
# \t\t\t\tDefault: "tunnel"
#
# cloudflare_mode_options (str)\tAdditional options used by the mode cloudflared
# \t\t\t\twill be running.
# \t\t\t\tDefault: "--url 127.0.0.1:8080"

. /etc/rc.subr

name="cloudflared"
rcvar="cloudflared_enable"
logfile="/var/log/cloudflared.log"
pidfile="/var/run/cloudflared.pid"
procname="/usr/local/bin/cloudflared"

load_rc_config $name

: ${cloudflared_enable:="NO"}
: ${cloudflared_conf:="/usr/local/etc/cloudflared/config.yml"}
: ${cloudflared_mode:="tunnel"}
: ${cloudflared_mode_options:="--url 127.0.0.1:8080"}

command="/usr/sbin/daemon"
command_args="-o ${logfile} -p ${pidfile} -f ${procname} --config ${cloudflared_conf} ${cloudflared_mode} ${cloudflared_mode_options}"

run_rc_command "$1"
""".encode("utf-8")


def freebsd_pkg_sum(data: bytes) -> str:
    """Compute FreeBSD pkg v2 checksum: 2$ + LSB-first zbase32(BLAKE2b-512)."""
    digest = hashlib.blake2b(data, digest_size=64).digest()
    out = []
    bits = 0
    val = 0
    for b in digest:
        val |= b << bits
        bits += 8
        while bits >= 5:
            out.append(ZBASE32_ALPHABET[val & 0x1F])
            val >>= 5
            bits -= 5
    if bits > 0:
        out.append(ZBASE32_ALPHABET[val & 0x1F])
    return "2$" + "".join(out)


def zstd_compress(raw: bytes) -> bytes:
    """Compress bytes using Python 3.14 compression.zstd or the zstd CLI."""
    try:
        from compression import zstd  # Python 3.14+
        return zstd.compress(raw, level=19)
    except ImportError:
        proc = subprocess.run(
            ["zstd", "-q", "-19", "-c"],
            input=raw,
            stdout=subprocess.PIPE,
            check=True,
        )
        return proc.stdout


def write_tar_zst(dest: Path, entries: list[tuple[str, bytes, int, int]]) -> bytes:
    """Create a deterministic tar.zst archive and return its raw compressed bytes."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tf:
        for arcname, data, mode, mtime in entries:
            ti = tarfile.TarInfo(name=arcname)
            ti.size = len(data)
            ti.mode = mode
            ti.mtime = mtime
            ti.uid = 0
            ti.gid = 0
            ti.uname = "root"
            ti.gname = "wheel"
            tf.addfile(ti, io.BytesIO(data))
    compressed = zstd_compress(buf.getvalue())
    dest.write_bytes(compressed)
    return compressed


def read_makefile_var(name: str) -> str:
    text = (ROOT / "Makefile").read_text(encoding="utf-8")
    m = re.search(rf"^{re.escape(name)}\s*=\s*(.+)$", text, re.MULTILINE)
    if not m:
        raise RuntimeError(f"Could not find {name} in Makefile")
    return m.group(1).strip()


def read_current_cloudflared_info() -> dict:
    """Read current cloudflared metadata from packagesite.pkg."""
    ps_path = PACKAGES_DIR / "packagesite.pkg"
    try:
        with tarfile.open(ps_path) as tf:
            yaml_text = tf.extractfile("packagesite.yaml").read().decode("utf-8")
    except tarfile.ReadError:
        raw_tar = subprocess.run(["zstd", "-dc", str(ps_path)], stdout=subprocess.PIPE, check=True).stdout
        with tarfile.open(fileobj=io.BytesIO(raw_tar)) as tf:
            yaml_text = tf.extractfile("packagesite.yaml").read().decode("utf-8")
    for line in yaml_text.splitlines():
        if not line.strip():
            continue
        obj = json.loads(line)
        if obj.get("name") == "cloudflared":
            return obj
    raise RuntimeError("cloudflared entry not found in packagesite.yaml")


def build_cloudflared_pkg(bin_path: Path, version: str, mtime: int) -> dict:
    bin_bytes = bin_path.read_bytes()
    files = [
        ("/usr/local/bin/cloudflared", bin_bytes, 0o755),
        ("/usr/local/etc/rc.d/cloudflared", RC_CLOUDFLARED, 0o755),
    ]
    flatsize = sum(len(b) for _, b, _ in files)
    base_meta = {
        "name": "cloudflared",
        "origin": "net/cloudflared",
        "version": version,
        "comment": "Cloudflare's Argo Tunnel client",
        "maintainer": "egypcio@FreeBSD.org",
        "www": "https://developers.cloudflare.com/argo-tunnel/",
        "abi": "FreeBSD:15:amd64",
        "arch": "freebsd:15:x86:64",
        "prefix": "/usr/local",
        "flatsize": flatsize,
        "licenselogic": "single",
        "licenses": ["APACHE20"],
        "desc": "cloudflared is the command-line client for Argo Tunnel",
        "deps": {
            "ca_root_nss": {
                "origin": "security/ca_root_nss",
                "version": "3.132",
            }
        },
        "categories": ["net", "www"],
    }
    compact_bytes = json.dumps(base_meta, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    full_meta = dict(base_meta)
    full_meta["files"] = {
        path: {
            "sum": freebsd_pkg_sum(data),
            "uname": "root",
            "gname": "wheel",
            "perm": f"{mode:04o}",
            "mtime": mtime,
        }
        for path, data, mode in files
    }
    manifest_bytes = json.dumps(full_meta, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    # Remove old cloudflared-*.pkg
    for old in PACKAGES_DIR.glob("cloudflared-*.pkg"):
        old.unlink()

    pkg_name = f"cloudflared-{version}.pkg"
    entries = [
        ("+COMPACT_MANIFEST", compact_bytes, 0o644, mtime),
        ("+MANIFEST", manifest_bytes, 0o644, mtime),
    ] + [(p, d, m, mtime) for p, d, m in files]

    pkg_bytes = write_tar_zst(PACKAGES_DIR / pkg_name, entries)

    site_entry = dict(base_meta)
    site_entry.update({
        "sum": freebsd_pkg_sum(pkg_bytes),
        "path": pkg_name,
        "repopath": pkg_name,
        "pkgsize": len(pkg_bytes),
    })
    return site_entry


def build_plugin_pkg(plugin_version: str, cloudflared_version: str, mtime: int) -> dict:
    plugin_name = read_makefile_var("PLUGIN_NAME")
    pkg_title = f"os-{plugin_name}"
    comment = read_makefile_var("PLUGIN_COMMENT")
    maintainer = read_makefile_var("PLUGIN_MAINTAINER")
    desc = (ROOT / "pkg-descr").read_text(encoding="utf-8").replace("\r\n", "\n").strip()

    annotations = {
        "FreeBSD_version": "1501000",
        "product_abi": "26.7",
        "product_arch": "amd64",
        "product_conflicts": "os-cloudflared-v2-devel os-os-cloudflared os-os-cloudflared-devel",
        "product_email": maintainer,
        "product_hash": hashlib.sha1(f"{pkg_title}:{plugin_version}".encode()).hexdigest()[:9],
        "product_id": pkg_title,
        "product_name": plugin_name,
        "product_tier": "3",
        "product_version": plugin_version,
        "product_website": "https://opnsense.org/",
    }

    version_json = json.dumps({
        "product_abi": annotations["product_abi"],
        "product_arch": annotations["product_arch"],
        "product_conflicts": annotations["product_conflicts"],
        "product_email": annotations["product_email"],
        "product_hash": annotations["product_hash"],
        "product_id": annotations["product_id"],
        "product_name": annotations["product_name"],
        "product_tier": annotations["product_tier"],
        "product_version": annotations["product_version"],
        "product_website": annotations["product_website"],
    }, indent=4) + "\n"

    files: list[tuple[str, bytes, int]] = []
    for p in sorted(SRC_DIR.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(SRC_DIR).as_posix()
        arc = f"/usr/local/{rel}"
        raw = p.read_bytes()
        # Normalize CRLF -> LF for all text/script files so FreeBSD /bin/sh & PHP stay clean
        raw = raw.replace(b"\r\n", b"\n")
        is_exec = p.suffix in {".py", ".sh"} or "/scripts/" in f"/{rel}"
        mode = 0o755 if is_exec else 0o644
        files.append((arc, raw, mode))

    files.append((f"/usr/local/opnsense/version/{plugin_name}", version_json.encode("utf-8"), 0o644))
    flatsize = sum(len(b) for _, b, _ in files)

    base_meta = {
        "name": pkg_title,
        "origin": f"opnsense/{pkg_title}",
        "version": plugin_version,
        "comment": comment,
        "maintainer": maintainer,
        "www": "https://opnsense.org/",
        "abi": "FreeBSD:15:amd64",
        "arch": "freebsd:15:x86:64",
        "prefix": "/usr/local",
        "flatsize": flatsize,
        "licenselogic": "single",
        "licenses": ["BSD2CLAUSE"],
        "desc": desc,
        "deps": {
            "cloudflared": {
                "origin": "net/cloudflared",
                "version": cloudflared_version,
            }
        },
        "categories": ["net"],
        "annotations": annotations,
    }
    compact_bytes = json.dumps(base_meta, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    full_meta = dict(base_meta)
    full_meta["files"] = {
        path: {
            "sum": freebsd_pkg_sum(data),
            "uname": "root",
            "gname": "wheel",
            "perm": f"{mode:04o}",
            "mtime": mtime,
        }
        for path, data, mode in files
    }
    full_meta["scripts"] = {
        "post-install": (
            "if [ -f /usr/local/etc/rc.d/configd ]; then /usr/local/etc/rc.d/configd restart; fi\n"
            "if [ -f /usr/local/opnsense/mvc/script/run_migrations.php ]; then /usr/local/opnsense/mvc/script/run_migrations.php OPNsense/Cloudflared; fi\n"
            "if [ -f /usr/local/etc/rc.configure_plugins ]; then echo \"Reloading plugin configuration\"; /usr/local/etc/rc.configure_plugins POST_INSTALL; fi\n"
            "if [ -f /usr/local/sbin/configctl ]; then echo -n \"Reloading template OPNsense/Cloudflared: \"; /usr/local/sbin/configctl template reload OPNsense/Cloudflared; fi\n"
            "if [ -f /usr/local/sbin/configctl ]; then echo -n \"Reloading template OPNsense/Syslog: \"; /usr/local/sbin/configctl template reload OPNsense/Syslog; fi"
        ),
        "post-deinstall": (
            "if [ -f /usr/local/etc/rc.configure_plugins ]; then echo \"Reloading plugin configuration\"; /usr/local/etc/rc.configure_plugins POST_DEINSTALL; fi"
        ),
    }
    manifest_bytes = json.dumps(full_meta, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    for old in PACKAGES_DIR.glob(f"{pkg_title}-*.pkg"):
        old.unlink()

    pkg_file = f"{pkg_title}-{plugin_version}.pkg"
    entries = [
        ("+COMPACT_MANIFEST", compact_bytes, 0o644, mtime),
        ("+MANIFEST", manifest_bytes, 0o644, mtime),
    ] + [(p, d, m, mtime) for p, d, m in files]

    pkg_bytes = write_tar_zst(PACKAGES_DIR / pkg_file, entries)

    site_entry = dict(base_meta)
    site_entry.update({
        "sum": freebsd_pkg_sum(pkg_bytes),
        "path": pkg_file,
        "repopath": pkg_file,
        "pkgsize": len(pkg_bytes),
    })
    return site_entry


def write_catalog(entries: list[dict], mtime: int) -> None:
    yaml_lines = "\n".join(json.dumps(e, separators=(",", ":"), ensure_ascii=False) for e in entries) + "\n"
    write_tar_zst(
        PACKAGES_DIR / "packagesite.pkg",
        [("packagesite.yaml", yaml_lines.encode("utf-8"), 0o644, mtime)],
    )
    data_json = json.dumps(
        {"groups": [], "expired_packages": [], "packages": entries},
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    write_tar_zst(
        PACKAGES_DIR / "data.pkg",
        [("data", data_json, 0o644, mtime)],
    )


def update_docs(plugin_version: str, cloudflared_version: str) -> None:
    for path in [ROOT / "README.md", ROOT / "install.sh"]:
        if not path.exists():
            continue
        txt = path.read_text(encoding="utf-8")
        txt = re.sub(r"cloudflared \d{4}\.\d+\.\d+", f"cloudflared {cloudflared_version}", txt)
        txt = re.sub(r"--branch \d{4}\.\d+\.\d+", f"--branch {cloudflared_version}", txt)
        txt = re.sub(r"main\.Version=\d{4}\.\d+\.\d+", f"main.Version={cloudflared_version}", txt)
        txt = re.sub(r"\(v\d+\.\d+\.\d+\)", f"(v{plugin_version})", txt)
        path.write_text(txt, encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cloudflared-bin", type=Path, default=None)
    parser.add_argument("--cloudflared-version", type=str, default=None)
    args = parser.parse_args()

    mtime = int(time.time())
    plugin_version = read_makefile_var("PLUGIN_VERSION")

    if args.cloudflared_bin and args.cloudflared_version:
        cf_version = args.cloudflared_version.lstrip("v")
        cf_entry = build_cloudflared_pkg(args.cloudflared_bin, cf_version, mtime)
    else:
        cf_entry = read_current_cloudflared_info()
        cf_version = cf_entry["version"]

    plugin_entry = build_plugin_pkg(plugin_version, cf_version, mtime)
    write_catalog([plugin_entry, cf_entry], mtime)
    update_docs(plugin_version, cf_version)
    print(f"Built catalog: os-cloudflared-v2 {plugin_version} + cloudflared {cf_version}")


if __name__ == "__main__":
    main()
