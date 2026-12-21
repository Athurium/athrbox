"""docker-compose.yaml and deploy/: static guarantees for the stack that do not need Docker.

Text checks on purpose (no YAML parser in the standard library); the files are written so that
these patterns are stable.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COMPOSE = (ROOT / "docker-compose.yaml").read_text(encoding="utf-8")
CHECKED = {
    "docker-compose.yaml": COMPOSE,
    "hub.example.toml": (ROOT / "deploy" / "hub.example.toml").read_text(encoding="utf-8"),
    ".env.example": (ROOT / ".env.example").read_text(encoding="utf-8"),
    "README.md": (ROOT / "README.md").read_text(encoding="utf-8"),
}   # the deploy guide and runbooks are local-only since 2026-12-21: only public files are checked
IPV4 = re.compile(r"(?<![\d.])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?![\d.])")
LOOPBACK_OK = {"127.0.0.1", "0.0.0.0"}


def code_lines(text):
    return [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]


def service(name):
    """The text of one top-level service block (two-space indented keys under `name:`)."""
    m = re.search(rf"^  {re.escape(name)}:\n(.*?)(?=^  \S|^secrets:|^volumes:|\Z)", COMPOSE,
                  re.M | re.S)
    assert m, name
    return m.group(1)


class DeployTest(unittest.TestCase):
    def test_image_contents_can_import_publisher_and_gate(self):
        """Rebuild /app from the Dockerfile's COPY lines (and only those) and import the publisher
        and the gate there: a module-level read of a file the image lacks crashes the container."""
        import shutil
        import subprocess
        import sys
        import tempfile
        df = (ROOT / "deploy" / "Dockerfile").read_text(encoding="utf-8")
        copies = re.findall(r"^COPY\s+(\S+)\s+(/app/\S*)$", df, re.M)
        self.assertTrue(copies)
        with tempfile.TemporaryDirectory() as tmp:
            for src, dst in copies:
                target = Path(tmp) / dst.removeprefix("/app/")
                if (ROOT / src).is_dir():
                    shutil.copytree(ROOT / src, target, ignore=shutil.ignore_patterns("__pycache__"))
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy(ROOT / src, target)
            r = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, '.'); "
                                "import hub.publish as p; p._gate_module(); import hub.server"],
                               cwd=tmp, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr[-800:])

    def test_dockerignore_lets_every_copied_path_through(self):
        df = (ROOT / "deploy" / "Dockerfile").read_text(encoding="utf-8")
        ign = (ROOT / "deploy" / "Dockerfile.dockerignore").read_text(encoding="utf-8")
        for src, _ in re.findall(r"^COPY\s+(\S+)\s+(\S+)$", df, re.M):
            self.assertIn("!" + src, ign.splitlines(), src)

    # ---------------------------------------------------------------- compose shape
    def test_project_name_and_service_keys(self):
        self.assertIn("\nname: athrbox\n", COMPOSE)
        for name, container in (("athrBOX", "athrBOX"), ("publisher", "athrBOX-publisher"),
                                ("docker-proxy", "athrBOX-docker-proxy")):
            self.assertIn(f"  container_name: {container}", service(name), name)

    def test_only_port_is_the_hub_on_loopback(self):
        code = "\n".join(code_lines(COMPOSE))
        self.assertEqual(len(re.findall(r"^\s*ports\s*:", code, re.M)), 1)
        self.assertIn('ports:\n      - "127.0.0.1:${ATHRBOX_PORT:-8787}:8787"\n    expose:',
                      "\n".join(code_lines(service("athrBOX"))))
        self.assertNotRegex(code, r"\bpublished\s*:")

    def test_image_is_built_from_the_repository(self):
        for name in ("athrBOX", "publisher"):
            self.assertIn("    build:\n      context: .\n      dockerfile: deploy/Dockerfile", service(name), name)
        # lower-case image names (Docker refuses one derived from `athrBOX`), one per service
        self.assertEqual(re.findall(r"^    image: (athrbox\S+)$", COMPOSE, re.M),
                         ["athrbox-hub:local", "athrbox-publisher:local"])
        self.assertNotIn("ATHRBOX_IMAGE", COMPOSE)
        self.assertNotIn("IMAGE_TAG", COMPOSE)

    def test_no_ipv4_literal_in_deploy_files(self):
        for name, text in CHECKED.items():
            for m in IPV4.finditer("\n".join(code_lines(text))):
                self.assertIn(m.group(0), LOOPBACK_OK, f"{name}: {m.group(0)}")

    def test_needs_no_host_files(self):
        """The Docker socket (read-only) is the only host path: a deploy needs variables, not files."""
        code = "\n".join(code_lines(COMPOSE))
        self.assertNotIn("type: bind", code)
        self.assertEqual(re.findall(r"^\s*- (/[^:\s]+:.*)$", code, re.M),
                         ["/var/run/docker.sock:/var/run/docker.sock:ro"])

    def test_no_secret_has_a_value_in_the_compose_file(self):
        for ln in code_lines(COMPOSE):
            m = re.match(r"\s*\w*(?:TOKEN|PASSWORD|PING_\w+|TERMS_JSON)\w*: (.*)$", ln)
            if m:
                self.assertRegex(m.group(1), r'^"\$\{\w+:-\}"$', ln)

    def test_named_volume_is_only_the_hub_data(self):
        m = re.search(r"^volumes:\n((?:  \S.*\n?)+)", COMPOSE, re.M)
        self.assertIsNotNone(m)
        self.assertEqual(re.findall(r"^  (\S+):", m.group(1), re.M), ["athrBOX-data"])
        self.assertNotIn("athrBOX-data", service("publisher"))

    def test_every_service_is_hardened_and_bounded(self):
        for name in ("athrBOX", "publisher", "docker-proxy"):
            blk = "\n".join(code_lines(service(name)))
            for ln in ("restart: unless-stopped", "read_only: true", "cap_drop: [ALL]",
                       'security_opt: ["no-new-privileges:true"]', "mem_limit:", "pids_limit:",
                       "logging: *logging"):
                self.assertIn(ln, blk, name)
        self.assertNotIn("privileged", "\n".join(code_lines(COMPOSE)))
        self.assertNotIn("network_mode", COMPOSE)

    def test_hub_healthcheck(self):
        hub = "\n".join(code_lines(service("athrBOX")))
        self.assertIn('test: ["CMD", "python", "-c", "import urllib.request as u; '
                      "u.urlopen('http://127.0.0.1:8787/healthz', timeout=3)\"]", hub)

    def test_publisher_uses_its_own_uid_and_the_service_dns_name(self):
        pub = "\n".join(code_lines(service("publisher")))
        self.assertIn('user: "10002:10002"', pub)
        self.assertIn('command: ["publish"]', pub)
        self.assertIn('ATHRBOX_PUBLISH_SOURCE: "http://athrBOX:8787/page.json"', pub)
        self.assertIn("condition: service_healthy", pub)

    def test_docker_proxy_allows_only_the_hub_and_only_the_listing(self):
        blk = "\n".join(code_lines(service("docker-proxy")))
        self.assertIn('image: wollomatic/socket-proxy:1.13.2@sha256:', blk)
        self.assertIn('"-allowfrom=athrBOX"', blk)
        self.assertIn('"-allowGET=^(/v[0-9.]+)?/containers/json$$"', blk)
        self.assertIn('user: "65534:${DOCKER_GID:?}"', blk)

    def test_no_tailscale_anywhere_in_the_stack(self):
        for ln in code_lines(COMPOSE):
            self.assertNotRegex(ln, r"(?i)tailscale|ts_authkey|\bTS_[A-Z]")

    # ---------------------------------------------------------------- image and entrypoint
    def test_container_user_has_pinned_uid_and_gid(self):
        df = (ROOT / "deploy" / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("groupadd --system --gid 10001 athrbox", df)
        self.assertIn("--uid 10001 --gid 10001", df)
        self.assertIn("USER 10001:10001", df)

    def test_entrypoint_fails_closed_on_missing_secrets_dir(self):
        ep = (ROOT / "deploy" / "entrypoint.sh").read_text(encoding="utf-8")
        self.assertIn('[ -n "${ATHRBOX_SECRETS_DIR:-}" ]', ep)
        self.assertIn("exit 1", ep)

    def test_entrypoint_exits_1_on_empty_secrets_dir(self):
        import os, subprocess, tempfile
        ep = str(ROOT / "deploy" / "entrypoint.sh")
        with tempfile.TemporaryDirectory() as d:
            env = {**os.environ, "ATHRBOX_SECRETS_DIR": d}
            r = subprocess.run(["sh", ep, "check-secrets"], env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertIn("no readable non-empty secret file", r.stderr)
            Path(d, "github_token").write_text("x", encoding="utf-8")
            r = subprocess.run(["sh", ep, "check-secrets"], env=env, capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stdout.strip()), (0, "GITHUB_TOKEN: set"))

    def test_default_time_zone_can_be_published(self):
        """The public allowlist enumerates zones: a default outside it would block every publish."""
        import json
        allowed = json.loads((ROOT / "schema" / "public_fields.json").read_text(encoding="utf-8"))
        allowed = allowed["paths"]["tz"].removeprefix("enum:").split("|")
        ep = (ROOT / "deploy" / "entrypoint.sh").read_text(encoding="utf-8")
        for text, rx in ((COMPOSE, r"\$\{ATHRBOX_TZ:-([^}]+)\}"), (ep, r"\$\{ATHRBOX_TZ:-([^}]+)\}")):
            self.assertIn(re.search(rx, text).group(1), allowed)

    def test_entrypoint_builds_the_hub_config_from_variables(self):
        import os, subprocess, tempfile, tomllib
        ep = str(ROOT / "deploy" / "entrypoint.sh")
        with tempfile.TemporaryDirectory() as d:
            stub = Path(d, "python")                        # prints the --config file it is given
            stub.write_text('#!/bin/sh\ncat "$4"\n', encoding="utf-8")
            stub.chmod(0o755)
            env = {"PATH": f"{d}:{os.environ['PATH']}", "TMPDIR": d,
                   "ATHRBOX_DOMAIN": "box.example", "ATHRBOX_HUB_TOML": '[docker]\nmachine = "a$(id)"'}
            r = subprocess.run(["sh", ep, "page"], env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            cfg = tomllib.loads(r.stdout)
            self.assertEqual(cfg["serve"]["hosts"], ["box.example", "athrBOX"])
            self.assertEqual((cfg["tz"], cfg["docker"]["machine"]), ("Asia/Dhaka", "a$(id)"))
            # [beszel] from its own variables, with [beszel.map] given before it in ATHRBOX_HUB_TOML
            bz = {**env, "ATHRBOX_HUB_TOML": '[beszel.map]\n"sys" = "rp05"',
                  "BESZEL_URL": "https://beszel.example", "BESZEL_USER": "ro@example.com"}
            r = subprocess.run(["sh", ep, "page"], env=bz, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(tomllib.loads(r.stdout)["beszel"],
                             {"url": "https://beszel.example", "user": "ro@example.com",
                              "password_env": "BESZEL_PASSWORD", "map": {"sys": "rp05"}})
            for bad in ({"BESZEL_USER": 'x"\n[serve]'}, {"BESZEL_USER": ""}):
                r = subprocess.run(["sh", ep, "page"], env={**bz, **bad}, capture_output=True, text=True)
                self.assertEqual(r.returncode, 1, bad)
            # a [beszel] table in ATHRBOX_HUB_TOML would duplicate the generated one: fail clearly
            for dup in ("[beszel]\nurl = \"https://old.example\"", "  [beszel] # old table",
                        "[beszel]\r\nurl = \"x\"\r\n", "[beszel]\r # old\r\n",
                        "[ beszel ]\nurl = \"x\"", "[\"beszel\"]\nurl = \"x\"", "['beszel']\nurl = \"x\""):
                r = subprocess.run(["sh", ep, "page"],
                                   env={**bz, "ATHRBOX_HUB_TOML": dup},
                                   capture_output=True, text=True)
                self.assertEqual(r.returncode, 1, dup)
                self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)
                self.assertIn("ATHRBOX_HUB_TOML", r.stderr)
                self.assertIn("[beszel]", r.stderr)
            # without BESZEL_URL the old-style [beszel] table in ATHRBOX_HUB_TOML stays valid
            old = {**env, "ATHRBOX_HUB_TOML": '[beszel]\nurl = "https://old.example"\nuser = "ro@example.com"'}
            r = subprocess.run(["sh", ep, "page"], env=old, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(tomllib.loads(r.stdout)["beszel"]["url"], "https://old.example")
            for bad in ('x"]', "https://box.example", "box.example:8787"):
                r = subprocess.run(["sh", ep, "page"], env={**env, "ATHRBOX_DOMAIN": bad},
                                   capture_output=True, text=True)
                self.assertEqual(r.returncode, 1, bad)

    def test_entrypoint_publish_writes_the_variables_as_private_files(self):
        import os, subprocess, tempfile
        ep = str(ROOT / "deploy" / "entrypoint.sh")
        with tempfile.TemporaryDirectory() as d:
            stub = Path(d, "python")
            stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            stub.chmod(0o755)
            out = Path(d, "publish")
            env = {"PATH": f"{d}:{os.environ['PATH']}", "ATHRBOX_PUBLISH_DIR": str(out),
                   "ATHRBOX_PUBLIC_TOML": "a = 1\nb = 2", "ATHRBOX_TERMS_JSON": ""}
            r = subprocess.run(["sh", ep, "publish"], env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual([p.name for p in out.iterdir()], ["public.toml"])
            self.assertEqual((out / "public.toml").read_text(encoding="utf-8"), "a = 1\nb = 2\n")
            self.assertEqual((out / "public.toml").stat().st_mode & 0o077, 0)


if __name__ == "__main__":
    unittest.main()
