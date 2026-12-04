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
        agent=compose.split("\n  agent:",1)[1].split("\n  migrator:",1)[0]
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
            "migrator":{'"${MCP_LAB_SOURCE_ROOT:-/__mcp_lab_source_root_not_set__}"','"${MCP_LAB_DEPLOYED_ROOT:-/__mcp_lab_deployed_root_not_set__}"'},
            "stager":{"./.migration"},  # read-only source mounts are aliases; CI checks resolved Compose model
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
    def test_migrator_preflight_has_no_writable_project_mounts(self):
        compose=(ROOT/"compose.yaml").read_text()
        migrator=compose.split("\n  migrator:",1)[1].split("\n  stager:",1)[0]
        self.assertIn("MCP_LAB_SOURCE_ROOT: /source",migrator)
        self.assertIn("MCP_LAB_DEPLOYED_ROOT: /deployed",migrator)
        self.assertIn("network_mode: none",migrator)
        self.assertIn("read_only: true",migrator)
        self.assertNotIn("source: ./.state",migrator)
        self.assertNotIn("source: ./runtime",migrator)
        self.assertNotIn("MCP_LAB_SECRET_PATH",migrator)
    def test_stager_only_writes_inactive_migration_directory(self):
        compose=(ROOT/"compose.yaml").read_text()
        stager=compose.split("\n  stager:",1)[1]
        self.assertIn("<<: *migration-job",stager)
        self.assertIn("- *migration-source",stager)
        self.assertIn("- *migration-deployed",stager)
        self.assertIn("target: /migration",stager)
        self.assertNotIn("source: ./.state",stager)
        self.assertNotIn("source: ./.secrets",stager)
        self.assertNotIn("source: ./runtime",stager)
        launcher=(ROOT/"bin"/"mcp-lab").read_text()
        self.assertIn('export MCP_LAB_SOURCE_ROOT="$source_root"',launcher)
        for job,mode in (("migrator","--check"),("stager","--stage")):
            self.assertIn(f"compose run --rm --no-deps {job} migrate-runtime {mode}",launcher)
            self.assertNotIn(f"compose run --rm --no-deps {job} migrate-runtime \"$@\"",launcher)
            self.assertNotIn(f"compose run --rm --build --no-deps {job}",launcher)
    def test_migration_arguments_fail_closed_and_dispatch_only_selected_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/"project"
            (root/"bin").mkdir(parents=True)
            shutil.copy2(ROOT/"bin/mcp-lab",root/"bin/mcp-lab")
            for name in ("Dockerfile","compose.yaml"):
                (root/name).touch()
            source=Path(tmp)/"source with spaces"
            source.mkdir()
            fake=Path(tmp)/"fake-bin"
            fake.mkdir()
            log=Path(tmp)/"docker.log"
            for name,body in (
                ("id", '#!/bin/sh\nprintf "1000\\n"\n'),
                ("docker", '#!/bin/sh\nprintf "%s\\n" "$*" >> "$MCP_LAB_TEST_DOCKER_LOG"\n'),
            ):
                p=fake/name
                p.write_text(body)
                p.chmod(0o755)
            env={**os.environ,"PATH":str(fake)+os.pathsep+os.environ["PATH"],
                 "MCP_LAB_TEST_DOCKER_LOG":str(log)}
            env.pop("MCP_LAB_SOURCE_ROOT",None)
            env.pop("MCP_LAB_DEPLOYED_ROOT",None)
            deployed=Path(tmp)/"deployed"
            deployed.mkdir()
            env["MCP_LAB_DEPLOYED_ROOT"]=str(deployed)
            def run(args):
                log.write_text("")
                result=subprocess.run(["sh",str(root/"bin/mcp-lab"),"migrate-runtime",*args],
                                      env=env,capture_output=True,text=True,timeout=10)
                return result,log.read_text()
            for args in (
                ["--check","--stage"], ["--stage","--check"], ["--stage","--stage"],
                ["--stgae"], ["--apply"], ["--install"], ["--publish"],
                ["--source-root",str(source),"--source-root="+str(source)],
                ["--source-root"], ["--source-root="], ["--source-root","--stage"],
                ["--deployed-root="], ["--deployed-root",str(deployed),"--deployed-root="+str(deployed)],
            ):
                with self.subTest(args=args):
                    # Only append a valid path when the invalid case does not specify one.
                    if "--source-root" not in args and not any(a.startswith("--source-root=") for a in args):
                        args=[*args,"--source-root",str(source)]
                    result,calls=run(args)
                    self.assertEqual(result.returncode,2,result.stderr)
                    self.assertNotIn(" run ",calls)
                    self.assertFalse((root/".migration").exists())
            for args,expected in (
                (["--source-root",str(source)],"migrator migrate-runtime --check"),
                (["--check","--source-root="+str(source)],"migrator migrate-runtime --check"),
                (["--stage","--source-root",str(source),"--deployed-root",str(deployed)],"stager migrate-runtime --stage"),
            ):
                with self.subTest(args=args):
                    result,calls=run(args)
                    self.assertEqual(result.returncode,0,result.stderr)
                    self.assertIn(expected,calls)
            source_link=Path(tmp)/"source-link"
            source_link.symlink_to(source,target_is_directory=True)
            deployed_link=Path(tmp)/"deployed-link"
            deployed_link.symlink_to(deployed,target_is_directory=True)
            source_parent=Path(tmp)/"source-parent"
            source_parent.mkdir()
            nested_source=source_parent/"nested"
            nested_source.mkdir()
            source_parent_link=Path(tmp)/"source-parent-link"
            source_parent_link.symlink_to(source_parent,target_is_directory=True)
            deployed_parent=Path(tmp)/"deployed-parent"
            deployed_parent.mkdir()
            nested_deployed=deployed_parent/"nested"
            nested_deployed.mkdir()
            deployed_parent_link=Path(tmp)/"deployed-parent-link"
            deployed_parent_link.symlink_to(deployed_parent,target_is_directory=True)
            for args in (
                ["--source-root",str(source_link),"--deployed-root",str(deployed)],
                ["--source-root",str(source),"--deployed-root",str(deployed_link)],
                ["--source-root",str(source_parent_link/"nested"),"--deployed-root",str(deployed)],
                ["--source-root",str(source),"--deployed-root",str(deployed_parent_link/"nested")],
                ["--source-root",str(source_parent/".."/"source"),"--deployed-root",str(deployed)],
            ):
                with self.subTest(symlinked_path=args):
                    result,calls=run(args)
                    self.assertEqual(result.returncode,2,result.stderr)
                    self.assertIn("path",result.stderr)
                    self.assertNotIn(" run ",calls)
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
    def test_single_explicit_build_and_no_implicit_pulls(self):
        launcher=(ROOT/"bin/mcp-lab").read_text()
        compose=(ROOT/"compose.yaml").read_text()
        self.assertIn('docker build --pull --target runtime --tag "mcp-lab:$PROJECT_NAME" "$ROOT"',launcher)
        self.assertIn('docker build --pull --target migration --tag "$MIGRATION_IMAGE" "$ROOT"',launcher)
        self.assertIn('MIGRATION_IMAGE="mcp-lab-migration:$PROJECT_NAME"',launcher)
        self.assertIn('install [--maintenance]',launcher)
        self.assertNotIn("compose build",launcher)
        self.assertNotIn("compose run --rm --build",launcher)
        self.assertNotIn("compose up -d --build",launcher)
        self.assertNotIn("  build:",compose)
        self.assertIn("pull_policy: never",compose)
    def test_install_builds_maintenance_image_only_when_requested(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)/"project";(root/"bin").mkdir(parents=True)
            shutil.copy2(ROOT/"bin/mcp-lab",root/"bin/mcp-lab")
            for name in ("Dockerfile","compose.yaml"):(root/name).touch()
            fake=Path(temporary)/"fake-bin";fake.mkdir()
            log=Path(temporary)/"docker.log"
            (fake/"id").write_text('#!/bin/sh\ncase "$1" in -u|-g) echo 1000 ;; *) exit 1 ;; esac\n')
            (fake/"docker").write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$MCP_LAB_TEST_DOCKER_LOG"\n')
            for item in fake.iterdir():item.chmod(0o755)
            env={**os.environ,"PATH":str(fake)+os.pathsep+os.environ["PATH"],"MCP_LAB_TEST_DOCKER_LOG":str(log)}
            normal=subprocess.run(["sh",str(root/"bin/mcp-lab"),"install"],env=env,capture_output=True,text=True,timeout=10)
            self.assertEqual(normal.returncode,0,normal.stderr)
            normal_calls=log.read_text().splitlines()
            self.assertEqual(len([line for line in normal_calls if line.startswith("build ")]),1)
            self.assertIn("--target runtime",normal_calls[-1])
            log.write_text("")
            maintenance=subprocess.run(["sh",str(root/"bin/mcp-lab"),"install","--maintenance"],env=env,capture_output=True,text=True,timeout=10)
            self.assertEqual(maintenance.returncode,0,maintenance.stderr)
            maintenance_calls=[line for line in log.read_text().splitlines() if line.startswith("build ")]
            self.assertEqual(len(maintenance_calls),2)
            self.assertIn("--target runtime",maintenance_calls[0])
            self.assertIn("--target migration",maintenance_calls[1])
    def test_shared_os_base_keeps_maintenance_tools_out_of_runtime(self):
        dockerfile=(ROOT/"Dockerfile").read_text()
        self.assertIn("ARG PYTHON_BASE_IMAGE=",dockerfile)
        self.assertIn("FROM base AS downloads",dockerfile)
        self.assertIn("FROM base AS security-downloads",dockerfile)
        self.assertNotIn("download-tools",dockerfile)
        self.assertIn("FROM base AS common",dockerfile)
        self.assertIn("FROM common AS migration-build",dockerfile)
        self.assertIn("FROM migration-build AS migration",dockerfile)
        self.assertIn("FROM migration-build AS candidate",dockerfile)
        base=dockerfile.split(" AS base",1)[1].split("FROM base AS downloads",1)[0]
        downloads=dockerfile.split("FROM base AS downloads",1)[1].split("FROM base AS security-downloads",1)[0]
        security=dockerfile.split("FROM base AS security-downloads",1)[1].split("FROM base AS common",1)[0]
        common=dockerfile.split("FROM base AS common",1)[1].split("FROM common AS migration-build",1)[0]
        migration_build=dockerfile.split("FROM common AS migration-build",1)[1].split("FROM migration-build AS migration",1)[0]
        migration=dockerfile.split("FROM migration-build AS migration",1)[1].split("FROM migration-build AS candidate",1)[0]
        self.assertIn("ca-certificates",base)
        self.assertNotIn("curl",dockerfile)
        self.assertNotIn("sha256sum",dockerfile)
        self.assertNotIn("tar -x",dockerfile)
        self.assertNotIn("unzip",dockerfile)
        self.assertEqual(dockerfile.count("apt-get update"),0)
        self.assertNotIn("apt-get",base)
        self.assertIn("COPY scripts/fetch_pinned_artifact.py",downloads)
        self.assertIn("--archive-format zip --member tunnel-client",downloads)
        self.assertIn("tc_sha=",downloads)
        self.assertNotIn("gitleaks",downloads.lower())
        self.assertIn("COPY scripts/fetch_pinned_artifact.py",security)
        self.assertIn("--archive-format tar.gz --member gitleaks",security)
        self.assertIn("gl_sha=",security)
        self.assertNotIn("tunnel-client",security)
        self.assertNotIn("fetch_pinned_artifact.py",common)
        self.assertNotIn("fetch_pinned_artifact.py",migration_build)
        self.assertNotIn("apt-get install",common)
        self.assertNotIn("RUN mkdir -p /workspace/.state",common)
        self.assertNotIn("chown -R",common)
        self.assertNotIn("gitleaks",common.lower())
        self.assertNotIn("tunnel-client",common)
        self.assertNotIn("migrate_runtime.py",common)
        self.assertNotIn("qualify_candidate.py",common)
        self.assertNotIn("COPY apps/control-plane/src",common)
        self.assertNotIn("COPY scripts/verify_runtime.py",common)
        self.assertIn("COPY apps/control-plane/src",migration_build)
        self.assertIn("COPY scripts/verify_runtime.py",migration_build)
        self.assertIn("gitleaks",migration_build.lower())
        self.assertNotIn("tunnel-client",migration)
        self.assertIn("migrate_runtime.py",migration_build)
        self.assertIn("qualify_candidate.py",migration_build)
        self.assertIn("COPY lock-input/requirements.in /workspace/lock-input/requirements.in",migration_build)
        self.assertIn("COPY runtime/requirements.lock /workspace/lock-input/requirements.lock",migration_build)
        self.assertNotIn("COPY runtime/requirements.in /workspace/runtime/requirements.in",migration_build)
        self.assertIn("MCP_LAB_REQUIREMENTS_INPUT=/workspace/lock-input/requirements.in",migration_build)
        self.assertIn("MCP_LAB_REQUIREMENTS_LOCK=/workspace/lock-input/requirements.lock",migration_build)
        self.assertEqual(dockerfile.count("--only-binary=:all:"),2)
        candidate=dockerfile.split("FROM migration-build AS candidate",1)[1].split("FROM common AS runtime",1)[0]
        self.assertLess(candidate.index("USER root"),candidate.index("python -m pip install"))
        self.assertIn("USER 65532:65532",candidate)
        self.assertIn("python -m pip uninstall --yes pip",migration)
        self.assertIn("rm -rf /usr/local/lib/python3.12/ensurepip",migration)
        runtime=dockerfile.split("FROM common AS runtime",1)[1]
        self.assertIn("COPY --from=downloads /out/tunnel-client",runtime)
        self.assertIn("[ -f /workspace/runtime/server.py ] && [ -f /workspace/runtime/requirements.lock ]",runtime)
        self.assertLess(runtime.index("python -m pip install"),runtime.index("COPY apps/control-plane/src"))
        self.assertLess(runtime.index("python -m pip install"),runtime.index("COPY scripts/verify_runtime.py"))
        self.assertNotIn("requirements.in",runtime)
    def test_candidate_and_runtime_check_dependency_consistency(self):
        dockerfile=(ROOT/"Dockerfile").read_text()
        candidate=dockerfile.split("FROM migration-build AS candidate",1)[1].split("FROM common AS runtime",1)[0]
        migration=dockerfile.split("FROM migration-build AS migration",1)[1].split("FROM migration-build AS candidate",1)[0]
        runtime=dockerfile.split("FROM common AS runtime",1)[1]
        for stage in (candidate,migration,runtime):
            self.assertIn("python -m pip uninstall --yes pip",stage)
            self.assertIn("rm -rf /usr/local/lib/python3.12/ensurepip",stage)
        self.assertIn("python -m pip check",candidate)
        self.assertIn("python -m pip check",runtime)
        self.assertLess(candidate.index("python -m pip check"),candidate.index("python -m pip uninstall --yes pip"))
        self.assertLess(migration.index("python -m pip uninstall --yes pip"),len(migration))
        self.assertLess(runtime.index("python -m pip check"),runtime.index("python -m pip uninstall --yes pip"))
        self.assertIn("rm -rf /usr/local/lib/python3.12/ensurepip /usr/local/bin/gitleaks",candidate)
        self.assertIn('assert not Path("/usr/local/bin/gitleaks").exists()',candidate)
        self.assertEqual(dockerfile.count("--disable-pip-version-check"),2)

    def test_candidate_uses_separate_image_and_no_secret_mounts(self):
        dockerfile=(ROOT/"Dockerfile").read_text()
        launcher=(ROOT/"bin/mcp-lab").read_text()
        self.assertIn("FROM migration-build AS candidate",dockerfile)
        self.assertIn("USER root",dockerfile.split("FROM migration-build AS candidate",1)[1].split("FROM common AS runtime",1)[0])
        self.assertIn("COPY --from=admitted_runtime . /workspace/runtime",dockerfile)
        self.assertIn("FROM common AS runtime",dockerfile)
        self.assertIn('candidate_tag="mcp-lab-candidate:',launcher)
        self.assertIn("--target candidate --build-context",launcher)
        self.assertIn('require_migration_image',launcher)
        self.assertIn('"$MIGRATION_IMAGE" /workspace/scripts/qualify_candidate.py check',launcher)
        verify=launcher.split('image_id=$(docker image inspect',1)[1].split("    fi",1)[0]
        self.assertIn("--network none",verify)
        self.assertIn("--read-only",verify)
        self.assertNotIn("--mount",verify)
    def test_build_context_defaults_to_deny(self):
        rules=(ROOT/".dockerignore").read_text().splitlines()
        rules=[line for line in rules if line and not line.startswith("#")]
        self.assertEqual(rules[0],"**")
        self.assertEqual(set(rules[1:]),{
            "!Dockerfile",
            "!apps/control-plane/src/mcp_lab_control/*.py","!scripts/migrate_runtime.py",
            "!scripts/qualify_candidate.py","!scripts/verify_runtime.py","!scripts/fetch_pinned_artifact.py",
            "!runtime/*.py","!runtime/requirements.lock",
            "!lock-input/","!lock-input/requirements.in",
            "!runtime/SOURCE-MANIFEST.json","!runtime/TOOL-CATALOGUE.json","!runtime/README.md",
        })
    def test_dockerfile_pins_base_and_downloaded_tool_checksums(self):
        dockerfile=(ROOT/"Dockerfile").read_text()
        self.assertIn("USER 65532:65532",dockerfile)
        self.assertNotIn("MCP_LAB_SECRET_PATH",dockerfile)
        self.assertIn("gitleaks_${GITLEAKS_VERSION}_linux_${gl_arch}.tar.gz",dockerfile)
        self.assertNotIn("gitleaks_$GITLEAKS_VERSION_linux_$gl_arch.tar.gz",dockerfile)

class ResolvedComposeTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("MCP_LAB_COMPOSE_INTEGRATION")=="1","native Compose integration job")
    def test_exact_resolved_migration_boundary(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            for name in ("source","deployed"):(root/name).mkdir()
            env={**os.environ,"MCP_LAB_PROJECT_NAME":"mcp-lab-ci","MCP_LAB_SOURCE_ROOT":str(root/"source"),"MCP_LAB_DEPLOYED_ROOT":str(root/"deployed")}
            result=subprocess.run(["docker","compose","--project-directory",str(ROOT),
                "--project-name","mcp-lab-ci","-f",str(ROOT/"compose.yaml"),"config","--format","json"],
                env=env,capture_output=True,text=True,check=True,timeout=30)
            services=json.loads(result.stdout)["services"]
            expected={"/source":str(root/"source"),"/deployed":str(root/"deployed")}
            for name in ("migrator","stager"):
                with self.subTest(service=name):
                    service=services[name]
                    self.assertEqual(service["image"],"mcp-lab-migration:mcp-lab-ci")
                    self.assertEqual(service["network_mode"],"none")
                    self.assertTrue(service["read_only"])
                    self.assertIn("ALL",service["cap_drop"])
                    self.assertFalse(service.get("privileged",False))
                    self.assertFalse(service.get("ports"))
                    self.assertNotIn("MCP_LAB_SECRET_PATH",service["environment"])
                    self.assertNotIn("CONTROL_PLANE_API_KEY",service["environment"])
                    self.assertEqual(service["environment"]["HOME"],"/tmp")
                    for key,path in (("MCP_LAB_SOURCE_ROOT","/source"),("MCP_LAB_DEPLOYED_ROOT","/deployed")):
                        self.assertEqual(service["environment"][key],path)
                    mounts=service["volumes"]
                    targets={mount["target"]:mount for mount in mounts}
                    self.assertEqual(len(targets),len(mounts))
                    self.assertEqual(set(targets),set(expected)|({"/migration"} if name=="stager" else set()))
                    for target,source in expected.items():
                        mount=targets[target]
                        self.assertEqual(mount["type"],"bind")
                        self.assertEqual(mount["source"],source)
                        self.assertTrue(mount["read_only"])
                        self.assertIs(mount.get("bind",{}).get("create_host_path",False),False)
                    if name=="stager":
                        mount=targets["/migration"]
                        self.assertEqual(mount["type"],"bind")
                        self.assertEqual(mount["source"],str(ROOT/".migration"))
                        self.assertFalse(mount.get("read_only",False))
                        self.assertIs(mount.get("bind",{}).get("create_host_path",False),False)

if __name__=="__main__":unittest.main()
