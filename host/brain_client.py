"""Host side of the brain: boots one smol machine and asks it questions.

The machine gets:
  - the app/ folder, read-only
  - a network allow-list (OpenAI, Notte, traceroot, and PyPI to install its libraries)
  - API keys bound per host: inside the machine each key is a placeholder that only
    turns into the real key on requests to its own host.
It never gets Telegram or Gmail access.

BRAIN=local runs the same brain.py as a plain subprocess (for quick development).
"""
import json
import os
import pathlib
import subprocess
import sys
import time
import uuid

ROOT = pathlib.Path(__file__).resolve().parent.parent
APP = ROOT / "app"
RUN = ROOT / ".run"
RUNTIME_HOSTS = ["api.openai.com", "app.traceroot.ai", "api.notte.cc"]
INSTALL_HOSTS = ["pypi.org", "files.pythonhosted.org"]
BOUND_KEYS = {"OPENAI_API_KEY": "api.openai.com", "NOTTE_API_KEY": "api.notte.cc"}


class Brain:
    def __init__(self, mode=None, owner="the user"):
        self.mode = mode or os.environ.get("BRAIN", "smol")
        self.owner = owner
        self.run_id = time.strftime("%H%M%S-") + uuid.uuid4().hex[:6]
        self.machine = None
        RUN.mkdir(exist_ok=True)

    # ---- lifecycle ----
    def start(self):
        if self.mode != "smol":
            return self
        from smol import ConnectOptions, CredentialSpec, ExecOptions, Machine, MachineConfig, MountSpec, ResourceSpec
        cfg = MachineConfig(
            image=os.environ.get("BRAIN_IMAGE", "public.ecr.aws/docker/library/python:3.12-slim"),
            resources=ResourceSpec(cpus=2, memory_mb=2048, allow_hosts=RUNTIME_HOSTS + INSTALL_HOSTS),
            mounts=[MountSpec(source=str(APP), target="/app", read_only=True)],
            env={"TRACEROOT_API_KEY": os.environ["TRACEROOT_API_KEY"], "OWNER_NAME": self.owner,
                 "MODEL": os.environ.get("MODEL", "gpt-5.4-mini")},
            credentials=[CredentialSpec(name=k.lower(), env_var=k, hosts=[h], value=os.environ[k])
                         for k, h in BOUND_KEYS.items()],
        )
        self._cm = Machine.create(cfg, ConnectOptions(target="local"))
        self.machine = self._cm.__enter__()
        r = self.machine.exec(["pip", "install", "-q", "--root-user-action=ignore", "openai", "traceroot", "notte-sdk"],
                              ExecOptions(timeout=420))
        if r.exit_code != 0:
            raise RuntimeError("pip install failed in machine: " + (r.stderr or "")[-400:])
        return self

    def stop(self):
        if self.machine is not None:
            self._cm.__exit__(None, None, None)
            self.machine = None

    # ---- one question ----
    def call(self, op, **kw):
        req = json.dumps({"op": op, "run_id": self.run_id, **kw})
        t = time.time()
        if self.mode == "smol":
            from smol import ExecOptions
            r = self.machine.exec(["python", "/app/brain.py"], ExecOptions(stdin=req, timeout=240))
            out, err = r.stdout or "", r.stderr or ""
        else:
            p = subprocess.run([sys.executable, str(APP / "brain.py")], input=req, capture_output=True, text=True,
                               timeout=240, env={**os.environ, "OWNER_NAME": self.owner})
            out, err = p.stdout, p.stderr
        if "@@RESULT@@" not in out:
            raise RuntimeError(f"brain op {op} gave no result: {err[-500:]}")
        res = json.loads(out.rsplit("@@RESULT@@", 1)[1])
        with (RUN / "traces.jsonl").open("a") as f:  # index for the learning loop
            f.write(json.dumps({"run_id": self.run_id, "op": op, "trace_id": res.get("trace_id"),
                                "secs": round(time.time() - t, 1), "ts": time.time()}) + "\n")
        if "error" in res:
            raise RuntimeError(f"brain op {op} failed: {res['error']}")
        return res

    def probe(self):
        """Evidence for the trust story: what the machine can see and reach."""
        if self.mode != "smol":
            return {"mode": self.mode}
        sh = lambda c: (self.machine.exec(["sh", "-c", c]).stdout or "").strip()
        return {
            "openai_key_in_machine": sh('printf %s "$OPENAI_API_KEY" | cut -c1-12'),
            "can_reach_telegram": sh("python -c \"import urllib.request as u; u.urlopen('https://api.telegram.org', timeout=6); print('yes')\" 2>&1 | tail -1")[:80],
            "can_reach_gmail": sh("python -c \"import urllib.request as u; u.urlopen('https://gmail.googleapis.com', timeout=6); print('yes')\" 2>&1 | tail -1")[:80],
        }


if __name__ == "__main__":
    b = Brain(owner=os.environ.get("OWNER_NAME", "Kidus")).start()
    try:
        print(json.dumps(b.probe(), indent=1))
        ev = b.call("understand_signup", url=sys.argv[1] if len(sys.argv) > 1 else None, today=time.strftime("%Y-%m-%d"),
                    email={"subject": "Registration confirmed", "text": "You're in for the Personal Agents Hackathon, Sunday Dec 13 2026 9:00-19:30 PT at Frontier Tower, San Francisco."})
        print(json.dumps(ev, indent=1))
        picks = b.call("pick", event=ev)
        print(json.dumps(picks, indent=1))
    finally:
        b.stop()
