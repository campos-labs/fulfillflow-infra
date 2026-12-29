"""Ephemeral HTTPS frontends for the Kind check. No system trust changes."""

import asyncio
import datetime as dt
import ipaddress
import os
import ssl
import subprocess
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from kind_tls import CORE, PROVIDER
from starlette.requests import Request
from starlette.responses import Response


def certificate(root):
    if os.name == "nt":
        account = subprocess.check_output(["whoami"], text=True).strip()
        subprocess.run(
            ["icacls", str(root), "/inheritance:r", "/grant:r", account + ":(OI)(CI)F"],
            check=True,
            stdout=subprocess.DEVNULL,
        )
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=1))
        .not_valid_after(now + dt.timedelta(minutes=30))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            False,
        )
        .sign(key, hashes.SHA256())
    )
    public = cert.public_bytes(serialization.Encoding.PEM)
    pem = root / "proxy.pem"
    pem.write_bytes(
        public
        + key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return pem, ssl.create_default_context(cadata=public.decode())


def frontend(origin, port):
    target = urlsplit(origin)

    async def proxy(scope, receive, send):
        request = Request(scope, receive)
        if request.headers.get("host") != target.netloc or request.method not in {"GET", "POST"}:
            await Response(status_code=400)(scope, receive, send)
            return
        headers = {
            k: v
            for k, v in request.headers.items()
            if k
            in {
                "cookie",
                "content-type",
                "accept",
                "x-csrf-token",
                "origin",
                "referer",
                "user-agent",
            }
        }
        headers.update(
            {
                "host": target.netloc,
                "x-forwarded-host": target.netloc,
                "x-forwarded-proto": "https",
                "x-forwarded-port": str(target.port),
                "x-forwarded-for": "127.0.0.1",
            }
        )
        async with httpx.AsyncClient(trust_env=False, timeout=15) as client:
            path = scope["raw_path"].decode("ascii")
            upstream = await client.request(
                request.method,
                f"http://127.0.0.1:{port}" + path,
                params=request.query_params.multi_items(),
                headers=headers,
                content=await request.body(),
            )
        response = Response(upstream.content, status_code=upstream.status_code)
        response.raw_headers.extend(
            (k, v)
            for k, v in upstream.headers.raw
            if k.lower()
            not in {
                b"connection",
                b"transfer-encoding",
                b"content-encoding",
                b"content-length",
                b"keep-alive",
            }
        )
        await response(scope, receive, send)

    return proxy


@asynccontextmanager
async def frontends(cmd):
    servers = []
    processes = []
    tasks = []
    try:
        with tempfile.TemporaryDirectory() as folder:
            pem, trust = certificate(Path(folder))
            for origin, service, port in ((CORE, "core", 8000), (PROVIDER, "keycloak", 8080)):
                proc = subprocess.Popen(
                    [
                        *cmd,
                        "port-forward",
                        "--address",
                        "127.0.0.1",
                        "svc/" + service,
                        ":" + str(port),
                    ],
                    stdout=subprocess.PIPE,
                    text=True,
                )
                processes.append(proc)
                line = await asyncio.wait_for(asyncio.to_thread(proc.stdout.readline), 30)
                if not line.startswith("Forwarding from 127.0.0.1:"):
                    raise RuntimeError("Port forwarding failed")
                local = int(line.split()[2].split(":")[1])
                config = uvicorn.Config(
                    frontend(origin, local),
                    host="127.0.0.1",
                    port=urlsplit(origin).port,
                    ssl_certfile=str(pem),
                    access_log=False,
                    log_level="critical",
                    lifespan="off",
                    proxy_headers=False,
                    interface="asgi3",
                    log_config=None,
                )
                config.load()
                server = uvicorn.Server(config)
                servers.append(server)
                tasks.append(asyncio.create_task(server.serve()))
            pem.unlink()
            async with asyncio.timeout(10):
                while not all(s.started for s in servers):
                    await asyncio.sleep(0.05)
            yield trust
    finally:
        for server in servers:
            server.should_exit = True
        await asyncio.gather(*tasks, return_exceptions=True)
        for proc in processes:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
