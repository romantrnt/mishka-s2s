"""Maintenance only for the bundled, loopback-only synthetic expo demo."""
import datetime as dt
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import secrets
import shutil
import ssl
import stat
import subprocess
import tempfile
import time
from types import SimpleNamespace

log = logging.getLogger(__name__)
_DAY = 86400

def _private_file(p):
    st = p.lstat()
    if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()
            or st.st_mode & 0o077 or st.st_nlink != 1 or p.resolve() != p):
        raise ValueError("local_demo_file_not_private")

def _run(*args):
    return subprocess.run(["/usr/bin/openssl", *args], check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=8).stdout

def _hash_public(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def _cert_info(p):
    return ssl._ssl._test_decode_cert(str(p))

def _expires(p):
    return ssl.cert_time_to_seconds(_cert_info(p)["notAfter"])

def _replace_pair(cert, meta, new_cert, new_meta, backup, verify):
    for file in (cert, meta):
        shutil.copy2(file, backup / file.name)
        if _hash_public(file) != _hash_public(backup / file.name):
            raise IOError("local_demo_backup_failed")
    try:
        os.replace(new_cert, cert)
        os.replace(new_meta, meta)
        verify(cert)
    except BaseException:
        for file in (cert, meta):
            tmp = new_cert.parent / file.name
            shutil.copy2(backup / file.name, tmp)
            os.replace(tmp, file)
        raise

def maintain_localhost_leaf(state, tls):
    """Return immediately when healthy. Never create/replace a CA, key or demo state."""
    root = state / "tls"
    for directory in (state, root):
        st = directory.lstat()
        if (not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid()
                or st.st_mode & 0o022 or directory.resolve() != directory):
            raise ValueError("local_demo_directory_not_private")
    paths = tls.TlsIdentityPaths(root)
    # Use an advisory lock on the TLS directory; a read-only check leaves no files.
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        old, meta, ca = paths.server_certificate, paths.metadata, paths.ca_certificate
        for p in paths.all_files():
            _private_file(p)
        now = time.time()
        if _expires(old) - now > 7 * _DAY:
            return "current"
        if _cert_info(old).get("subjectAltName") != (("DNS", "localhost"),):
            raise ValueError("local_demo_unknown_san")
        info = tls.inspect_identity(paths, advertised_host="localhost")
        saved = json.loads(meta.read_text(encoding="utf8"))
        if not all(info[k] == saved[k] for k in ("ca_sha256", "server_sha256", "advertised_host")):
            raise ValueError("local_demo_metadata_changed")
        _run("verify", "-CAfile", ca, ca)
        days = min(90, int((_expires(ca) - now) // _DAY) - 1)
        if days < 8:
            log.warning("local_demo_ca_renewal_required")
            return "ca_maintenance_required"
        ca_hash = _hash_public(ca)
        old_hash = _hash_public(old)
        old_key = _run("x509", "-in", old, "-pubkey", "-noout")
        def verify(candidate):
            _run("verify", "-purpose", "sslserver", "-verify_hostname", "localhost",
                 "-CAfile", ca, candidate)
            if (_cert_info(candidate).get("subjectAltName") != (("DNS", "localhost"),)
                    or _run("x509", "-in", candidate, "-pubkey", "-noout") != old_key
                    or _hash_public(ca) != ca_hash):
                raise ValueError("local_demo_leaf_identity_changed")
            if candidate == old:
                if tls.inspect_identity(paths, advertised_host="localhost")["server_sha256"] != issued["server_sha256"]:
                    raise ValueError("local_demo_install_failed")
        with tempfile.TemporaryDirectory(dir=root, prefix=".localhost-issue-") as td:
            tmp = Path(td)
            cfg, csr = tmp / "server.cnf", tmp / "req.csr"
            new, new_meta = tmp / old.name, tmp / meta.name
            cfg.write_text(tls._server_config((("DNS", "localhost"),)))
            _run("req", "-new", "-sha256", "-key", paths.server_private_key, "-config", cfg, "-out", csr)
            _run("x509", "-req", "-sha256", "-days", str(days), "-in", csr, "-CA", ca,
                 "-CAkey", paths.ca_private_key, "-set_serial", "0x" + secrets.token_hex(16),
                 "-extfile", cfg, "-extensions", "server_ext", "-out", new)
            verify(new)
            staged = SimpleNamespace(ca_certificate=ca, server_certificate=new,
                server_private_key=paths.server_private_key,
                all_files=lambda: (ca, paths.ca_private_key, new, paths.server_private_key))
            issued = tls.inspect_identity(staged, advertised_host="localhost")
            new_meta.write_text(json.dumps(issued, indent=2) + "\n", encoding="utf8")
            new.chmod(0o600)
            new_meta.chmod(0o600)
            if _hash_public(old) != old_hash or _hash_public(ca) != ca_hash:
                raise ValueError("local_demo_concurrent_change")
            backup = state / (".localhost-leaf-backup-" + dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + secrets.token_hex(3))
            backup.mkdir(mode=0o700)
            _replace_pair(old, meta, new, new_meta, backup, verify)
            log.info("local_demo_localhost_leaf_renewed days=%s", days)
            return "renewed"
    finally:
        os.close(fd)
