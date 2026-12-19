"""HTTPS for the consoles, and certificate pinning for their clients.

A console serves HTTPS with its own certificate, or a self-signed one made
here (as an HMC has until one is assigned). A Support Element attaching to a
storage or tape library console at an https:// address pins that console's
certificate: it keeps its SHA-256 fingerprint with the definition and checks
it on every connection, so a self-signed certificate needs no certificate
authority and another certificate (another server) is refused."""

import asyncio
import hashlib
import os
import socket
import ssl
import subprocess

import aiohttp


def self_signed(folder: str, prefix: str) -> tuple[str, str]:
    """(certificate, key) files in folder, made with openssl when missing."""
    cert, key = os.path.join(folder, f"{prefix}-cert.pem"), os.path.join(folder, f"{prefix}-key.pem")
    if not (os.path.exists(cert) and os.path.exists(key)):
        os.makedirs(folder, exist_ok=True)
        name = socket.gethostname()
        r = subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "3650",
                            "-subj", f"/CN={name}", "-addext", f"subjectAltName=DNS:{name},DNS:localhost,IP:127.0.0.1",
                            "-keyout", key, "-out", cert], capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError("openssl could not make the certificate: " + (r.stderr.strip().splitlines() or ["?"])[-1])
        os.chmod(key, 0o600)
    return cert, key


def server_context(cert: str, key: str) -> ssl.SSLContext:
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cert, key)
    return ctx


def fingerprint_of_file(cert: str) -> str:
    """The SHA-256 fingerprint of a PEM certificate, as AA:BB:...."""
    der = ssl.PEM_cert_to_DER_cert(open(cert).read())
    return fmt(hashlib.sha256(der).hexdigest())


def fmt(hexdigest: str) -> str:
    h = hexdigest.replace(":", "").upper()
    return ":".join(h[i:i + 2] for i in range(0, len(h), 2))


def normal(fp: str) -> str:
    """A fingerprint as the user gives it (with or without colons, any case),
    or "" when it is not one."""
    h = (fp or "").replace(":", "").replace(" ", "").strip().upper()
    return fmt(h) if len(h) == 64 and all(c in "0123456789ABCDEF" for c in h) else ""


async def peer_fingerprint(url: str, timeout: float = 10) -> str:
    """The SHA-256 fingerprint of the certificate an https:// server shows."""
    u = aiohttp.client.URL(url)
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE           # read, not trusted: the caller compares or pins it
    r, w = await asyncio.wait_for(asyncio.open_connection(u.host, u.port or 443, ssl=ctx, server_hostname=u.host), timeout)
    try:
        der = w.get_extra_info("ssl_object").getpeercert(binary_form=True)
    finally:
        w.close()
    return fmt(hashlib.sha256(der).hexdigest())


def client_ssl(definition: dict):
    """What aiohttp's ssl= is for a definition: the pinned fingerprint for an
    https:// address, nothing for http://."""
    if not str(definition.get("url", "")).startswith("https://"):
        return None
    fp = normal(definition.get("fingerprint", ""))
    if not fp:
        raise RuntimeError("No certificate fingerprint is kept for this https:// address: change the definition")
    return aiohttp.Fingerprint(bytes.fromhex(fp.replace(":", "")))


async def pin(url: str, given: str = "", old: dict | None = None) -> str:
    """The fingerprint to keep for a definition at url: the one given (it
    must be the server's), the one kept already for the same address, or
    the server's own (trust on first use: the user compares it with the one
    the console printed). "" for http://."""
    if not url.startswith("https://"):
        return ""
    want = normal(given)
    if given and not want:
        raise ValueError("A certificate fingerprint is 32 bytes of hexadecimal (SHA-256), for example AB:CD:...")
    seen = await peer_fingerprint(url)
    if want and want != seen:
        raise ValueError(f"The console's certificate has fingerprint {seen}, not {want}")
    if not want and old and old.get("url") == url and normal(old.get("fingerprint", "")) not in ("", seen):
        raise ValueError(f"The console's certificate changed (now {seen}): give its new fingerprint to accept it")
    return seen
