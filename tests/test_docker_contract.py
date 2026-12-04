import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]

class DockerContractTests(unittest.TestCase):
    def test_host_entrypoints_keep_executable_mode(self):
        for relative in ("bin/mcp-lab","scripts/compile_runtime_lock.sh"):
            with self.subTest(path=relative):
                self.assertTrue(os.stat(ROOT/relative).st_mode & 0o111, f"{relative} must remain executable")

    def test_host_launcher_is_a_shell_compose_dispatcher(self):
        launcher=(ROOT/"bin"/"mcp-lab").read_text()
        self.assertTrue(launcher.startswith("#!/bin/sh"))
        self.assertIn("docker compose",launcher)
        self.assertIn("MCP_LAB_HOST_PROJECT_ROOT",launcher)
        self.assertNotIn("systemctl",launcher)
        self.assertNotIn("python -m",launcher)
        self.assertIn("run as the project owner",launcher)
    def test_help_is_available_before_docker_without_creating_state(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)/"project";(root/"bin").mkdir(parents=True)
            shutil.copy2(ROOT/"bin/mcp-lab",root/"bin/mcp-lab")
            for name in ("Dockerfile","compose.yaml"):(root/name).touch()
            fake=Path(temporary)/"fake-bin";fake.mkdir()
            log=Path(temporary)/"docker.log"
            (fake/"id").write_text('#!/bin/sh\nprintf "1000\\n"\n')
            (fake/"docker").write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$MCP_LAB_TEST_DOCKER_LOG"\n')
            for item in fake.iterdir():item.chmod(0o755)
            env={**os.environ,"PATH":str(fake)+os.pathsep+os.environ["PATH"],"MCP_LAB_TEST_DOCKER_LOG":str(log)}
            for argv in ([],["--help"],["-h"]):
                with self.subTest(argv=argv):
                    result=subprocess.run(["sh",str(root/"bin/mcp-lab"),*argv],env=env,capture_output=True,text=True,timeout=10)
                    self.assertEqual(result.returncode,0,result.stderr)
                    self.assertIn("Usage: ./bin/mcp-lab",result.stdout)
                    self.assertFalse((root/".state").exists())
                    self.assertFalse((root/".secrets").exists())
                    self.assertFalse(log.exists())
    def test_compose_has_non_root_readonly_container_boundary(self):
        compose=(ROOT/"compose.yaml").read_text()
        self.assertIn("user:",compose)
        self.assertIn("read_only: true",compose)
        self.assertIn("cap_drop:",compose)
        self.assertIn("no-new-privileges:true",compose)
        self.assertIn("create_host_path: false",compose)
        self.assertIn("com.mcp-lab.tunnel-id",compose)
        self.assertNotIn("ports:",compose)
        self.assertNotIn("/var/run/docker.sock",compose)
        self.assertNotIn("network_mode: host",compose)
        self.assertIn('image: "mcp-lab:${MCP_LAB_PROJECT_NAME:-local}"',compose)
    def test_compose_uses_image_defaults_without_repeating_runtime_environment(self):
        compose=(ROOT/"compose.yaml").read_text()
        dockerfile=(ROOT/"Dockerfile").read_text()
        self.assertIn("WORKDIR /workspace",dockerfile)
        self.assertIn('ENTRYPOINT ["python","-m","mcp_lab_control.cli"]',dockerfile)
        self.assertNotIn("working_dir:",compose)
        self.assertNotIn("entrypoint:",compose)
        common_env=compose.split("x-common-env: &common-env",1)[1].split("\nx-common: &common",1)[0]
        for name in (
            "MCP_LAB_IN_CONTAINER","MCP_LAB_ROOT","MCP_LAB_CONFIG_PATH","HOME",
            "XDG_CONFIG_HOME","XDG_DATA_HOME","XDG_STATE_HOME",
        ):
            self.assertNotIn(f"  {name}:",common_env)

    def test_secret_scan_avoids_duplicate_feature_branch_push_runs(self):
        workflow=(ROOT/".github/workflows/secrets.yml").read_text()
        self.assertIn("on:\n  push:\n    branches: [main]\n  pull_request:\n",workflow)
        self.assertIn("schedule:",workflow)
        self.assertIn("workflow_dispatch:",workflow)

    def test_agent_gets_server_secrets_but_not_openai_tunnel_key(self):
        compose=(ROOT/"compose.yaml").read_text()
        agent=compose.split("\n  agent:",1)[1]
        tunnel=compose.split("\n  tunnel:",1)[1].split("\n  agent:",1)[0]
        cli=compose.split("\n  cli:",1)[1].split("\n  tunnel:",1)[0]
        self.assertIn("MCP_LAB_SECRET_PATH: /run/secrets/runtime-api-key",cli)
        self.assertIn("MCP_LAB_SECRET_PATH: /run/secrets/runtime-api-key",tunnel)
        self.assertNotIn("MCP_LAB_SECRET_PATH",agent)
        self.assertIn("./.secrets/server.env",agent)
        self.assertIn("source: ./.secrets/server",agent)
        self.assertIn("target: /run/secrets/server",agent)
        self.assertIn("read_only: true",agent)
        self.assertNotIn("source: ./.secrets\n",agent)
        self.assertIn("./.secrets/server.env",tunnel)
        self.assertIn("source: ./.secrets\n",tunnel)
        self.assertIn("target: /run/secrets",tunnel)
        self.assertIn("read_only: true",tunnel)
    def test_only_explicit_project_subdirectories_are_mounted(self):
        compose=(ROOT/"compose.yaml").read_text()
        expected={
            "cli":{"./.state","./.secrets"},
            "tunnel":{"./.state","./.secrets"},
            "agent":{"./.state","./.secrets/server"},
            "developer":{"./","./.state"},
        }
        services=compose.split("\nservices:\n",1)[1]
        import re
        for service,sources in expected.items():
            body=services.split("\n  "+service+":",1)[1] if not services.startswith("  "+service+":") else services.split("  "+service+":",1)[1]
            body=re.split(r"\n  [a-z]+:[^\n]*\n",body,maxsplit=1)[0]
            self.assertEqual(set(re.findall(r"^\s+source: (.+)$",body,re.M)),sources,service)
            self.assertNotIn("target: /workspace\n",body)
        self.assertIn("COPY runtime /workspace/runtime",(ROOT/"Dockerfile").read_text())
    def test_stdio_launcher_requires_built_image_and_does_not_build_in_stream(self):
        launcher=(ROOT/"bin"/"mcp-lab").read_text()
        self.assertIn('docker image inspect "mcp-lab:$PROJECT_NAME"',launcher)
        self.assertIn("compose run --rm -T --no-deps agent server run",launcher)
        self.assertNotIn("compose run --rm -T --build --no-deps agent server run",launcher)
    def test_server_set_runs_in_agent_not_tunnel_credential_container(self):
        launcher=(ROOT/"bin/mcp-lab").read_text()
        branch=launcher.split('elif [ "${2:-}" = "set" ]; then',1)[1].split("    else",1)[0]
        self.assertIn('compose run --rm -T --no-deps agent "$@"',branch)
        self.assertNotIn(" cli ",branch)
    def test_global_options_cannot_dispatch_server_into_operator_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/"project";(root/"bin").mkdir(parents=True)
            shutil.copy2(ROOT/"bin/mcp-lab",root/"bin/mcp-lab")
            for name in ("Dockerfile","compose.yaml"):(root/name).touch()
            fake=Path(tmp)/"fake-bin";fake.mkdir();log=Path(tmp)/"docker.log"
            (fake/"id").write_text('#!/bin/sh\nprintf "1000\\n"\n')
            (fake/"docker").write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$MCP_LAB_TEST_DOCKER_LOG"\n')
            for item in fake.iterdir():item.chmod(0o755)
            env={**os.environ,"PATH":str(fake)+os.pathsep+os.environ["PATH"],"MCP_LAB_TEST_DOCKER_LOG":str(log)}
            for argv in (["--config","/tmp/other.json","server","run"],["--config=/tmp/other.json","verify"],["--conf","/tmp/other.json","verify"],["--help","server","run"],["server","unknown"]):
                with self.subTest(argv=argv):
                    log.write_text("")
                    result=subprocess.run(["sh",str(root/"bin/mcp-lab"),*argv],env=env,capture_output=True,text=True,timeout=10)
                    self.assertEqual(result.returncode,2,result.stderr)
                    self.assertNotIn(" run ",log.read_text())
    def test_tunnel_dispatch_and_docker_inventory_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/"project";(root/"bin").mkdir(parents=True)
            shutil.copy2(ROOT/"bin/mcp-lab",root/"bin/mcp-lab")
            # Scope the fixture to an empty synthetic proc tree, not the live host.
            launcher=root/"bin/mcp-lab"
            launcher.write_text(launcher.read_text().replace("/proc/[0-9]*/cmdline",str(root/"empty-proc/[0-9]*/cmdline")))
            (root/"empty-proc").mkdir()
            for name in ("Dockerfile","compose.yaml"):(root/name).touch()
            fake=Path(tmp)/"fake-bin";fake.mkdir()
            log=Path(tmp)/"docker.log"
            (fake/"id").write_text('#!/bin/sh\nprintf "1000\\n"\n')
            (fake/"docker").write_text(
                '#!/bin/sh\nprintf "%s\\n" "$*" >> "$MCP_LAB_TEST_DOCKER_LOG"\n'
                'case "$*" in\n'
                '  *"config tunnel-id") printf "tunnel_0123456789abcdef0123456789abcdef\\n" ;;\n'
                '  ps*) [ "${FAIL_PS:-0}" = 0 ] || exit 9 ;;\n'
                'esac\n')
            for item in fake.iterdir():item.chmod(0o755)
            env={**os.environ,"PATH":str(fake)+os.pathsep+os.environ["PATH"],"MCP_LAB_TEST_DOCKER_LOG":str(log)}
            def run(args,fail=False):
                log.write_text("")
                result=subprocess.run(["sh",str(launcher),"tunnel",*args],
                    env={**env,"FAIL_PS":"1" if fail else "0"},capture_output=True,text=True,timeout=10)
                return result,log.read_text()
            for action in ("start","run","restart","stop","status","logs","doctor"):
                with self.subTest(action=action):
                    result,calls=run([action,"unexpected"])
                    self.assertEqual(result.returncode,2,result.stderr)
                    self.assertNotIn(" run ",calls)
                    self.assertNotIn(" up ",calls)
                    self.assertNotIn(" stop ",calls)
            for action in ("start","run","restart"):
                with self.subTest(action=action):
                    result,calls=run([action],fail=True)
                    self.assertNotEqual(result.returncode,0)
                    self.assertNotIn(" up ",calls)
                    result,calls=run([action])
                    self.assertEqual(result.returncode,0,result.stderr)
                    self.assertEqual(calls.count("config tunnel-id"),1)
                    self.assertIn(" up -d --no-build ",calls)
                    self.assertEqual("--force-recreate" in calls,action=="restart")

    def test_tunnel_uses_native_bounded_logging(self):
        compose=(ROOT/"compose.yaml").read_text()
        tunnel=compose.split("\n  tunnel:",1)[1].split("\n  agent:",1)[0]
        self.assertIn("logging:",tunnel)
        self.assertIn("driver: local",tunnel)
        self.assertIn('max-size: "10m"',tunnel)
        self.assertIn('max-file: "3"',tunnel)
        cli=(ROOT/"apps/control-plane/src/mcp_lab_control/cli.py").read_text()
        self.assertNotIn("subprocess.Popen",cli)
        self.assertNotIn("tunnel.log",cli)
    def test_no_unused_host_package_metadata_in_product(self):
        self.assertFalse((ROOT/"pyproject.toml").exists())
        self.assertNotIn("pyproject.toml",(ROOT/"Dockerfile").read_text())
    def test_single_runtime_build_is_explicit(self):
        launcher=(ROOT/"bin/mcp-lab").read_text()
        compose=(ROOT/"compose.yaml").read_text()
        self.assertIn('docker build --pull --target runtime --tag "mcp-lab:$PROJECT_NAME" "$ROOT"',launcher)
        self.assertNotIn("--target migration",launcher)
        self.assertNotIn("--target candidate",launcher)
        self.assertNotIn("MIGRATION_IMAGE",launcher)
        self.assertNotIn("--maintenance",launcher)
        self.assertNotIn("compose build",launcher)
        self.assertNotIn("  build:",compose)

    def test_build_context_defaults_to_deny(self):
        rules=(ROOT/".dockerignore").read_text().splitlines()
        rules=[line for line in rules if line and not line.startswith("#")]
        self.assertEqual(rules[0],"**")
        self.assertEqual(set(rules[1:]),{
            "!Dockerfile","!Dockerfile.developer",
            "!apps/","!apps/control-plane/","!apps/control-plane/src/",
            "!apps/control-plane/src/mcp_lab_control/","apps/control-plane/src/mcp_lab_control/**",
            "!apps/control-plane/src/mcp_lab_control/__init__.py",
            "!apps/control-plane/src/mcp_lab_control/cli.py",
            "!apps/control-plane/src/mcp_lab_control/config.py",
            "!scripts/","scripts/**","!scripts/verify_runtime.py","!scripts/fetch_pinned_artifact.py","!scripts/fetch_developer_profile.py",
            "!versions/","!versions/developer-ecosystem.lock.json",
            "!licenses/","licenses/**","!licenses/beads-MIT.txt","!licenses/openspec-MIT.txt","!licenses/codebase-memory-MIT.txt","!licenses/superpowers-MIT.txt","!licenses/THIRD_PARTY_NOTICES.md",
            "!runtime/","runtime/**","!runtime/server.py","!runtime/requirements.lock","!runtime/README.md",
        })
    def test_dockerfile_pins_base_and_downloaded_tool_checksums(self):
        dockerfile=(ROOT/"Dockerfile").read_text()
        self.assertIn("ARG PYTHON_BASE_IMAGE=",dockerfile)
        self.assertIn("ARG TUNNEL_CLIENT_VERSION=0.0.20",dockerfile)
        self.assertIn("tc_sha=2f06ce5a17425c74a827e7038692936e973ae388e7eec728c40efee1fb5f139d",dockerfile)
        self.assertIn("tc_sha=2d89946c23111eb910f1bd4e7c5c4bfedfd73ac0dc9828aefc36294cfeae491f",dockerfile)
        self.assertNotIn("gitleaks",dockerfile.lower())
        self.assertNotIn(" AS migration",dockerfile)
        self.assertNotIn(" AS candidate",dockerfile)
        self.assertIn("USER 65532:65532",dockerfile)
        self.assertIn("python -m pip uninstall --yes pip",dockerfile)
        self.assertIn("rm -f /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.12",dockerfile)
        self.assertIn("rm -rf /usr/local/lib/python3.12/ensurepip",dockerfile)

class ResolvedComposeTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("MCP_LAB_COMPOSE_INTEGRATION")=="1","native Compose integration job")
    def test_resolved_compose_contains_only_product_services(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            (root/".state").mkdir()
            (root/".secrets/server").mkdir(parents=True)
            (root/".secrets/server.env").write_text("")
            shutil.copy2(ROOT/"compose.yaml",root/"compose.yaml")
            env={**os.environ,"MCP_LAB_PROJECT_NAME":"ci",
                "MCP_LAB_UID":str(os.getuid()),"MCP_LAB_GID":str(os.getgid()),
                "USER":"mcp-lab-test","LOGNAME":"mcp-lab-test"}
            result=subprocess.run(["docker","compose","--project-directory",str(root),
                "--project-name","mcp-lab-ci","-f",str(root/"compose.yaml"),"config","--format","json"],
                env=env,capture_output=True,text=True,check=True,timeout=30)
            services=json.loads(result.stdout)["services"]
            self.assertEqual(set(services),{"cli","tunnel","agent","developer"})
            expected={
                "cli":{"/workspace/.state":(".state",False),"/run/secrets":(".secrets",False)},
                "tunnel":{"/workspace/.state":(".state",False),"/run/secrets":(".secrets",True)},
                "agent":{"/workspace/.state":(".state",False),"/run/secrets/server":(".secrets/server",True)},
                "developer":{"/workspace/project":(".",False),"/workspace/project/.state":(".state",False)},
            }
            for name,service in services.items():
                with self.subTest(service=name):
                    self.assertTrue(service["read_only"])
                    self.assertIn("ALL",service["cap_drop"])
                    self.assertIn("no-new-privileges:true",service["security_opt"])
                    self.assertFalse(service.get("privileged",False))
                    self.assertFalse(service.get("ports"))
                    self.assertEqual(service["pull_policy"],"never")
                    expected_image="mcp-lab-developer:ci" if name=="developer" else "mcp-lab:ci"
                    self.assertEqual(service["image"],expected_image)
                    mounts={item["target"]:item for item in service["volumes"]}
                    self.assertEqual(set(mounts),set(expected[name]))
                    for target,(relative,read_only) in expected[name].items():
                        mount=mounts[target]
                        self.assertEqual(mount["type"],"bind")
                        self.assertEqual(mount["source"],str(root/relative))
                        self.assertEqual(mount.get("read_only",False),read_only)
                        self.assertIs(mount.get("bind",{}).get("create_host_path",False),False)
                    environment=service.get("environment",{})
                    if name in ("agent","developer"):
                        self.assertNotIn("MCP_LAB_SECRET_PATH",environment)
                        self.assertNotIn("CONTROL_PLANE_API_KEY",environment)
                    else:
                        self.assertEqual(environment["MCP_LAB_SECRET_PATH"],"/run/secrets/runtime-api-key")
                    if name=="developer":
                        self.assertIn("developer",service.get("profiles",[]))
                        self.assertEqual(environment["MCP_LAB_PROFILE"],"developer")
                        self.assertEqual(environment["MCP_LAB_ROOT"],"/workspace/project")
                        self.assertFalse(service.get("env_file"))
                        self.assertIn("/workspace/project/.secrets:rw,noexec,nosuid,size=1m",service.get("tmpfs",[]))

    def test_developer_profile_is_opt_in_and_secret_free(self):
        compose=(ROOT/"compose.yaml").read_text()
        developer=compose.split("\\n  developer:",1)[1]
        self.assertIn('profiles: ["developer"]',developer)
        self.assertIn('image: "mcp-lab-developer:',developer)
        self.assertIn("MCP_LAB_PROFILE: developer",developer)
        self.assertIn("MCP_LAB_ROOT: /workspace/project",developer)
        self.assertIn("target: /workspace/project",developer)
        self.assertIn("target: /workspace/project/.state",developer)
        self.assertIn("/workspace/project/.secrets:rw,noexec,nosuid,size=1m",developer)
        self.assertNotIn("MCP_LAB_SECRET_PATH",developer)
        self.assertNotIn(".secrets/server",developer)
        self.assertNotIn("CONTROL_PLANE_API_KEY",developer)

    def test_developer_image_is_separate_and_keeps_core_base(self):
        dockerfile=(ROOT/"Dockerfile.developer").read_text()
        self.assertIn("ARG CORE_IMAGE=mcp-lab:local",dockerfile)
        self.assertIn("FROM ${CORE_IMAGE}",dockerfile)
        self.assertIn("scripts/fetch_developer_profile.py",dockerfile)
        self.assertIn("versions/developer-ecosystem.lock.json",dockerfile)
        self.assertIn("COPY licenses/",dockerfile)
        self.assertIn("MCP_LAB_PROFILE=developer",dockerfile)
        self.assertIn("USER 65532:65532",dockerfile)
        self.assertNotIn("pip install",dockerfile.lower())
        self.assertNotIn("gitleaks",dockerfile.lower())

    def test_developer_launcher_builds_and_verifies_profile(self):
        launcher=(ROOT/"bin/mcp-lab").read_text()
        self.assertIn("install [--profile core|developer]",launcher)
        self.assertIn('docker build --file "$ROOT/Dockerfile.developer"',launcher)
        self.assertIn('docker image inspect "mcp-lab-developer:$PROJECT_NAME"',launcher)
        self.assertIn('compose --profile developer run --rm -T --no-deps developer developer "$action"',launcher)


if __name__=="__main__":unittest.main()
