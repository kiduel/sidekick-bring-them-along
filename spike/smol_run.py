"""Spike: run the agent core inside a local smol machine with an egress allow-list and a bound OpenAI key."""
import os, pathlib, time
from smol import ConnectOptions, CredentialSpec, ExecOptions, Machine, MachineConfig, MountSpec, ResourceSpec

APP = str(pathlib.Path(__file__).parent.resolve() / "app")
ALLOW = ["api.openai.com", "app.traceroot.ai", "pypi.org", "files.pythonhosted.org"]
cfg = MachineConfig(
    image="python:3.12-slim",
    resources=ResourceSpec(cpus=2, memory_mb=2048, allow_hosts=ALLOW),
    mounts=[MountSpec(source=APP, target="/app", read_only=True)],
    env={"TRACEROOT_API_KEY": os.environ["TRACEROOT_API_KEY"]},
    credentials=[CredentialSpec(name="openai", env_var="OPENAI_API_KEY", hosts=["api.openai.com"],
                                value=os.environ["OPENAI_API_KEY"])],
)
t = time.time()
with Machine.create(cfg, ConnectOptions(target="local")) as m:
    print(f"machine up in {time.time()-t:.1f}s")
    r = m.exec(["sh", "-c", "echo key-in-guest=$(printf %s \"$OPENAI_API_KEY\" | cut -c1-12)... len=${#OPENAI_API_KEY}"]); print(r.stdout.strip())
    r = m.exec(["sh", "-c", "python -c \"import urllib.request as u; u.urlopen('https://example.com', timeout=8)\" 2>&1 | tail -1"]); print("blocked host ->", r.stdout.strip()[:160])
    r = m.exec(["pip", "install", "-q", "--root-user-action=ignore", "openai", "traceroot"], ExecOptions(timeout=300)); print("pip exit", r.exit_code, (r.stderr or "")[-300:])
    t = time.time()
    r = m.exec(["python", "/app/core.py"], ExecOptions(timeout=180))
    print(f"agent exit {r.exit_code} in {time.time()-t:.1f}s"); print(r.stdout[-1500:]); print((r.stderr or "")[-600:])
