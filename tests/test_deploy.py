"""deploy/: static guarantees for the Coolify + Pangolin stack that do not need Docker.

Text checks on purpose (no YAML parser in the standard library); the files are written so that
these patterns are stable.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COMPOSE = (ROOT / "deploy" / "compose.yaml").read_text(encoding="utf-8")
CHECKED = {
    "compose.yaml": COMPOSE,
    "hub.example.toml": (ROOT / "deploy" / "hub.example.toml").read_text(encoding="utf-8"),
    "README.md": (ROOT / "deploy" / "README.md").read_text(encoding="utf-8"),
    "deploy-hub.md": (ROOT / "docs" / "runbooks" / "deploy-hub.md").read_text(encoding="utf-8"),
}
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

    # ---------------------------------------------------------------- Coolify / compose shape
    def test_project_name_and_service_keys(self):
        self.assertIn("\nname: athrbox\n", COMPOSE)
        for name, container in (("athrBOX", "athrBOX"), ("publisher", "athrBOX-publisher"),
                                ("docker-proxy", "athrBOX-docker-proxy"), ("newt", "athrBOX-newt")):
            self.assertIn(f"  container_name: {container}", service(name), name)

    def test_compose_publishes_no_ports(self):
        for ln in code_lines(COMPOSE):
            self.assertNotRegex(ln, r"^\s*ports\s*:", ln)
        self.assertNotRegex(COMPOSE.replace("\n", " "), r"\bpublished\s*:")
        # The hub is reachable on the compose network only, at 8787, for newt to target.
        hub = "\n".join(code_lines(service("athrBOX")))
        self.assertIn('expose:\n      - "8787"', hub)

    def test_image_is_built_from_the_repository(self):
        for name in ("athrBOX", "publisher"):
            blk = service(name)
            self.assertIn("    build:\n      context: ..\n      dockerfile: deploy/Dockerfile", blk, name)
        self.assertNotIn("ATHRBOX_IMAGE", COMPOSE)
        self.assertNotIn("IMAGE_TAG", COMPOSE)
        self.assertNotIn(":\n      context: ..", service("docker-proxy"))

    def test_no_ipv4_literal_in_deploy_files(self):
        for name, text in CHECKED.items():
            for m in IPV4.finditer("\n".join(code_lines(text))):
                self.assertIn(m.group(0), LOOPBACK_OK, f"{name}: {m.group(0)}")

    def test_every_bind_mount_is_read_only_and_never_created(self):
        lines = COMPOSE.splitlines()
        starts = [i for i, ln in enumerate(lines) if ln.strip() == "- type: bind"]
        self.assertEqual(len(starts), 3)                    # hub.toml, secrets/, publish/
        for i in starts:
            blk = "\n".join(lines[i:i + 7])
            self.assertIn("read_only: true", blk, blk)
            self.assertIn("create_host_path: false", blk, blk)
        # the Docker socket is the one short-syntax bind and must be :ro
        self.assertIn("/var/run/docker.sock:/var/run/docker.sock:ro", COMPOSE)

    def test_hub_mounts_only_its_config_and_secrets(self):
        hub = "\n".join(code_lines(service("athrBOX")))
        self.assertNotRegex(hub, r'target: /run/athrBOX\s*\n')
        self.assertIn("target: /run/athrBOX/hub.toml", hub)
        self.assertIn("target: /run/athrBOX/secrets", hub)
        self.assertNotIn("ts_authkey", hub)
        self.assertNotIn("tailscale", hub)

    def test_named_volume_is_only_the_hub_data(self):
        m = re.search(r"^volumes:\n((?:  \S.*\n?)+)", COMPOSE, re.M)
        self.assertIsNotNone(m)
        keys = re.findall(r"^  (\S+):", m.group(1), re.M)
        self.assertEqual(keys, ["athrBOX-data"])

    def test_hub_keeps_the_hardened_posture_and_healthcheck(self):
        hub = "\n".join(code_lines(service("athrBOX")))
        for ln in ("read_only: true", "cap_drop: [ALL]", 'security_opt: ["no-new-privileges:true"]',
                   "init: true", 'tmpfs: ["/tmp"]',
                   'test: ["CMD", "python", "-c", "import urllib.request as u; '
                   "u.urlopen('http://127.0.0.1:8787/healthz', timeout=3)\"]",
                   "condition: service_started"):
            self.assertIn(ln, hub)

    def test_publisher_uses_its_own_uid_and_the_service_dns_name(self):
        pub = "\n".join(code_lines(service("publisher")))
        self.assertIn('user: "10002:10002"', pub)
        self.assertIn('entrypoint: ["python", "-m", "hub.publish", "--loop"]', pub)
        self.assertIn('ATHRBOX_PUBLISH_SOURCE: "http://athrBOX:8787/page.json"', pub)
        self.assertIn("condition: service_healthy", pub)

    def test_docker_proxy_allows_only_the_hub_and_only_the_listing(self):
        blk = "\n".join(code_lines(service("docker-proxy")))
        self.assertIn('image: wollomatic/socket-proxy:1.13.2@sha256:', blk)
        self.assertIn('"-allowfrom=athrBOX"', blk)
        self.assertIn('"-allowGET=^(/v[0-9.]+)?/containers/json$$"', blk)
        self.assertIn('user: "65534:${DOCKER_GID:?set DOCKER_GID}"', blk)

    def test_newt_is_an_outbound_userspace_site_connector(self):
        blk = "\n".join(code_lines(service("newt")))
        self.assertRegex(blk, r'image: fosrl/newt:\d+\.\d+\.\d+')   # pinned tag, not :latest
        self.assertIn("TODO: pin digest", blk)
        self.assertIn("CONFIG_FILE: /run/secrets/newt-config", blk)
        self.assertIn("HEALTH_FILE: /tmp/healthy", blk)
        self.assertIn('test: ["CMD-SHELL", "[ -f /tmp/healthy ]"]', blk)
        self.assertIn("condition: service_started", blk)
        for ln in ("read_only: true", "cap_drop: [ALL]",
                   'security_opt: ["no-new-privileges:true"]', 'tmpfs: ["/tmp"]'):
            self.assertIn(ln, blk)
        code = "\n".join(code_lines(COMPOSE))
        self.assertNotIn("NET_ADMIN", code)
        self.assertNotIn("/dev/net/tun", code)
        self.assertNotIn("privileged", code)

    def test_newt_config_is_a_compose_secret_from_the_vm_directory(self):
        self.assertIn('CONFIG_FILE: /run/secrets/newt-config', COMPOSE)
        self.assertIn("    secrets:\n      - newt-config", service("newt"))
        self.assertIn('    file: "${ATHRBOX_DIR:-/opt/athrBOX}/newt-config.secret"', COMPOSE)

    def test_private_files_come_from_the_vm_directory(self):
        self.assertIn('${ATHRBOX_DIR:-/opt/athrBOX}', COMPOSE)
        self.assertNotIn("./secrets", COMPOSE)
        self.assertNotIn("newt-config.secret", service("athrBOX"))   # no compose secrets from the checkout

    def test_no_tailscale_anywhere_in_the_stack(self):
        for ln in code_lines(COMPOSE):
            self.assertNotRegex(ln, r"(?i)tailscale|ts_authkey|\bTS_[A-Z]")
        self.assertNotIn("network_mode", COMPOSE)
        self.assertNotIn("serve.json", COMPOSE)

    def test_sidecar_advertises_no_routes_or_exit_node(self):
        for ln in code_lines(COMPOSE):
            self.assertNotRegex(ln, r"advertise-routes|advertise-exit-node|exit-node|accept-routes")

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


if __name__ == "__main__":
    unittest.main()
