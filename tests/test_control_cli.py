import argparse,contextlib,io,json,os,stat,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"apps"/"control-plane"/"src"))
from mcp_lab_control.config import (ConfigError,MCPConfig,default_config_path,default_secret_path,
 load_config,load_optional_config,save_config,validate_api_key_ref,validate_secret_available,validate_tunnel_id,write_secret,server_environment)
from mcp_lab_control.cli import (_agent_config,_config_tunnel_id,_migrate,_parser,_resolve_tunnel_client,
 _server_set,_setup,_tunnel_argv,_tunnel_run,_server_run,main)

class ConfigTests(unittest.TestCase):
    def test_server_environment_preserves_unselected_openai_key(self):
        env={"CONTROL_PLANE_API_KEY":"synthetic-tunnel","MCP_LAB_TUNNEL_CLIENT":"/unused",
             "OPENAI_API_KEY":"synthetic-server-provider","SERVER_PROVIDER_ENV":"fixture"}
        with patch.dict(os.environ,env,clear=True):
            self.assertEqual(server_environment(),{"OPENAI_API_KEY":"synthetic-server-provider","SERVER_PROVIDER_ENV":"fixture"})
            self.assertEqual(server_environment({"OPENAI_API_KEY"}),{"SERVER_PROVIDER_ENV":"fixture"})

    def test_generic_runtime_migration_command_is_exposed(self):
        args=_parser().parse_args(["migrate-runtime","--check"])
        self.assertEqual(args.command,"migrate-runtime")

    def test_migration_cli_rejects_host_source_path_override(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as error:
                _parser().parse_args(["migrate-runtime","--source-root","/host/source"])
        self.assertEqual(error.exception.code,2)

    def test_project_local_default_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            with patch.dict(os.environ,{"MCP_LAB_ROOT":str(root)},clear=True):
                self.assertEqual(default_config_path(),root/".state"/"config.json")
                self.assertEqual(default_secret_path(),root/".secrets"/"runtime-api-key")
    def test_explicit_config_and_secret_paths_override_project_defaults(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            with patch.dict(os.environ,{"MCP_LAB_CONFIG_PATH":str(root/"custom"/"config.json"),
                "MCP_LAB_SECRET_PATH":str(root/"secret")},clear=True):
                self.assertEqual(default_config_path(),root/"custom"/"config.json")
                self.assertEqual(default_secret_path(),root/"secret")
    def test_tunnel_id_accepts_legacy_and_namespaced_forms(self):
        self.assertEqual(validate_tunnel_id("tunnel_0123456789abcdef0123456789abcdef"),"tunnel_0123456789abcdef0123456789abcdef")
        self.assertEqual(validate_tunnel_id("tunnel_abcd_0123456789abcdef0123456789abcdef"),"tunnel_abcd_0123456789abcdef0123456789abcdef")
    def test_invalid_tunnel_id_is_rejected(self):
        with self.assertRaises(ConfigError):validate_tunnel_id("tunnel_short")
    def test_inline_api_key_is_rejected(self):
        with self.assertRaises(ConfigError):validate_api_key_ref("sk-example-not-a-reference")
    def test_config_round_trip_and_private_mode(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);key=root/"runtime-api-key";write_secret("runtime-key-material-that-is-long-enough",key)
            config_path=root/"config.json"
            config=MCPConfig("tunnel_0123456789abcdef0123456789abcdef","file:"+str(key),("/usr/bin/python3","/srv/mcp-lab/runtime/server.py"))
            save_config(config,config_path);self.assertEqual(load_config(config_path),config)
            self.assertEqual(config_path.stat().st_mode&0o777,0o600);self.assertEqual(key.stat().st_mode&0o777,0o600)
            self.assertNotIn("runtime-key-material",config_path.read_text())
    def test_server_only_config_needs_no_tunnel_secret(self):
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)/"config.json";config=MCPConfig(None,None,("/usr/bin/python3","/srv/mcp-lab/runtime/server.py"))
            save_config(config,path);self.assertEqual(load_config(path),config);self.assertIsNone(load_config(path).tunnel_id)
    def test_secret_file_must_be_owned_by_current_user_and_readable(self):
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)/"runtime-api-key"
            path.write_text("synthetic-runtime-key-material")
            path.chmod(0o600)
            cases=(
                (os.geteuid()+1,stat.S_IFREG|0o600,"owned by the current user"),
                (os.geteuid(),stat.S_IFREG,"readable by the current user"),
                (os.geteuid(),stat.S_IFREG|0o644,"permissions must be 0600"),
                (os.geteuid(),stat.S_IFREG|0o700,"permissions must be 0600"),
            )
            for owner,mode,message in cases:
                info=os.stat_result((mode,0,0,1,owner,os.getegid(),32,0,0,0))
                with self.subTest(owner=owner,mode=mode),patch("mcp_lab_control.config.os.fstat",return_value=info):
                    with self.assertRaisesRegex(ConfigError,message):
                        validate_secret_available("file:"+str(path))

    def test_secret_validation_rejects_symlinked_ancestor(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);real=root/"real";real.mkdir()
            key=real/"runtime-api-key";key.write_text("synthetic-runtime-key-material");key.chmod(0o600)
            link=root/"redirect";link.symlink_to(real,target_is_directory=True)
            with self.assertRaisesRegex(ConfigError,"symlink components"):
                validate_secret_available("file:"+str(link/"runtime-api-key"))

    def test_secret_validation_rejects_nonsticky_group_writable_parent(self):
        with tempfile.TemporaryDirectory() as temporary:
            parent=Path(temporary)/"unsafe";parent.mkdir();parent.chmod(0o777)
            key=parent/"runtime-api-key";key.write_text("synthetic-runtime-key-material");key.chmod(0o600)
            with self.assertRaisesRegex(ConfigError,"group/world-writable"):
                validate_secret_available("file:"+str(key))

    def test_secret_validation_does_not_create_missing_parent(self):
        with tempfile.TemporaryDirectory() as temporary:
            parent=Path(temporary)/"missing"
            with self.assertRaisesRegex(ConfigError,"private file parent"):
                validate_secret_available("file:"+str(parent/"runtime-api-key"))
            self.assertFalse(parent.exists())


    def test_secret_file_rejects_symlink_without_following(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            target=root/"real-key";target.write_text("synthetic-runtime-key-material");target.chmod(0o600)
            link=root/"runtime-api-key";link.symlink_to(target)
            with self.assertRaisesRegex(ConfigError,"not accessible or is a symlink"):
                validate_secret_available("file:"+str(link))
    def test_duplicate_json_keys_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)/"config.json";path.write_text('{"schema_version":1,"schema_version":1}')
            with self.assertRaises(ConfigError):load_config(path)

    def test_create_only_secret_does_not_replace_concurrent_writer(self):
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)/"runtime-api-key"
            real_link=os.link
            def race(src,dst,**kwargs):
                fd=os.open(dst,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600,dir_fd=kwargs["dst_dir_fd"])
                with os.fdopen(fd,"w") as handle:handle.write("competing-key-fixture")
                return real_link(src,dst,**kwargs)
            with patch("mcp_lab_control.config.os.link",side_effect=race):
                with self.assertRaisesRegex(ConfigError,"already exists"):
                    write_secret("synthetic-key-fixture",path)
            self.assertEqual(path.read_text(),"competing-key-fixture")
            self.assertEqual(list(path.parent.iterdir()),[path])
    def test_invalid_config_cannot_be_saved(self):
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)/"config.json"
            original=MCPConfig(None,None,("/bin/sh",))
            save_config(original,path)
            with self.assertRaises(ConfigError):
                save_config(MCPConfig(None,"file:/tmp/key",("/bin/sh",)),path)
            self.assertEqual(load_config(path),original)
    def test_optional_config_does_not_hide_dangling_symlink(self):
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)/"config.json"
            self.assertIsNone(load_optional_config(path))
            path.symlink_to(path.parent/"missing")
            with self.assertRaises(ConfigError):load_optional_config(path)
    @unittest.skipUnless(hasattr(os,"mkfifo"),"POSIX FIFO")
    def test_config_fifo_is_rejected_without_waiting(self):
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)/"config.json";os.mkfifo(path)
            with self.assertRaisesRegex(ConfigError,"regular file"):load_config(path)
    def test_schema_version_must_be_integer(self):
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)/"config.json"
            path.write_text('{"schema_version":true,"tunnel":null,"server":{"command":["python"]}}')
            with self.assertRaises(ConfigError):load_config(path)
    def test_private_write_refuses_special_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)/"config.json";path.mkdir()
            with self.assertRaisesRegex(ConfigError,"regular"):
                save_config(MCPConfig(None,None,("python",)),path)
            self.assertTrue(path.is_dir())

    def test_private_write_rejects_symlinked_ancestor(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);outside=root/"outside";outside.mkdir()
            link=root/"redirect";link.symlink_to(outside,target_is_directory=True)
            with self.assertRaisesRegex(ConfigError,"symlink components"):
                write_secret("runtime-key-material-that-is-long-enough",link/"nested"/"secret")
            self.assertFalse((outside/"nested").exists())

    def test_private_write_does_not_change_existing_parent_permissions(self):
        with tempfile.TemporaryDirectory() as temporary:
            parent=Path(temporary)/"shared";parent.mkdir();parent.chmod(0o755)
            path=parent/"runtime-api-key"
            write_secret("runtime-key-material-that-is-long-enough",path)
            self.assertEqual(parent.stat().st_mode&0o777,0o755)
            self.assertEqual(path.stat().st_mode&0o777,0o600)

    def test_private_write_rejects_nonsticky_group_writable_parent(self):
        with tempfile.TemporaryDirectory() as temporary:
            parent=Path(temporary)/"unsafe";parent.mkdir();parent.chmod(0o777)
            with self.assertRaisesRegex(ConfigError,"group/world-writable"):
                write_secret("runtime-key-material-that-is-long-enough",parent/"runtime-api-key")

    def test_private_write_supports_sticky_shared_parent_without_chmod(self):
        with tempfile.TemporaryDirectory() as temporary:
            parent=Path(temporary)/"shared";parent.mkdir();parent.chmod(0o1777)
            path=parent/"runtime-api-key"
            write_secret("runtime-key-material-that-is-long-enough",path)
            self.assertEqual(parent.stat().st_mode&0o7777,0o1777)
            self.assertEqual(path.stat().st_mode&0o777,0o600)

    def test_private_write_rejects_final_symlink_without_touching_target(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);outside=root/"outside";outside.write_text("unchanged")
            link=root/"runtime-api-key";link.symlink_to(outside)
            with self.assertRaisesRegex(ConfigError,"regular file owned"):
                write_secret("runtime-key-material-that-is-long-enough",link,replace=True)
            self.assertEqual(outside.read_text(),"unchanged")
            self.assertTrue(link.is_symlink())

class CommandTests(unittest.TestCase):
    def test_tunnel_replaces_cli_process_without_log_proxy(self):
        config=MCPConfig("tunnel_0123456789abcdef0123456789abcdef","file:/run/secrets/runtime-api-key",
            ("/usr/local/bin/python","/workspace/runtime/server.py"))
        with patch("mcp_lab_control.cli._config",return_value=config), \
             patch("mcp_lab_control.cli._resolve_tunnel_client",return_value="/usr/local/bin/tunnel-client"), \
             patch("mcp_lab_control.cli.os.chdir") as chdir, \
             patch("mcp_lab_control.cli.os.execv") as execute, \
             patch("mcp_lab_control.cli.subprocess.Popen") as popen:
            _tunnel_run(argparse.Namespace())
            execute.assert_called_once_with("/usr/local/bin/tunnel-client",_tunnel_argv(config,"run"))
            chdir.assert_called_once()
            popen.assert_not_called()
    def test_stdio_replaces_cli_process_without_stdout_proxy(self):
        config=MCPConfig("tunnel_0123456789abcdef0123456789abcdef","env:OPENAI_API_KEY",("python","/workspace/runtime/server.py"))
        env={"CONTROL_PLANE_API_KEY":"synthetic-private","OPENAI_API_KEY":"synthetic-openai-fallback","MCP_LAB_TUNNEL_CLIENT":"/unused","TEST_SERVER_ENV":"fixture"}
        with patch.dict(os.environ,env,clear=True), \
             patch("mcp_lab_control.cli._load_server_config",return_value=config), \
             patch("mcp_lab_control.cli.resolve_executable",return_value="/usr/local/bin/python"), \
             patch("mcp_lab_control.cli.os.chdir"),patch("mcp_lab_control.cli.os.execve") as execute:
            _server_run(argparse.Namespace())
            execute.assert_called_once_with("/usr/local/bin/python",("/usr/local/bin/python","/workspace/runtime/server.py"),{"TEST_SERVER_ENV":"fixture"})
    def test_tunnel_run_rejects_native_flag_overrides(self):
        with contextlib.redirect_stderr(io.StringIO()),self.assertRaises(SystemExit):
            _parser().parse_args(["tunnel","run","--","--health.listen-addr","0.0.0.0:8080"])

    def test_tunnel_command_uses_secret_reference_and_container_health_listener(self):
        config=MCPConfig("tunnel_0123456789abcdef0123456789abcdef","file:/run/secrets/runtime-api-key",
            ("/usr/local/bin/python","/workspace/runtime/server.py"))
        with patch("mcp_lab_control.cli._resolve_tunnel_client",return_value="/usr/local/bin/tunnel-client"):
            command=_tunnel_argv(config,"run")
        self.assertIn("--control-plane.tunnel-id",command);self.assertIn("--control-plane.api-key",command)
        self.assertIn(config.api_key_ref,command);self.assertIn("--mcp.command",command)
        self.assertIn("--health.listen-addr",command);self.assertIn("127.0.0.1:8080",command)
        self.assertNotIn("runtime-key-material"," ".join(command))
    def test_local_agent_config_uses_project_scoped_compose_stdio_without_openai_tunnel(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);(root/"runtime").mkdir()
            (root/"runtime"/"server.py").write_text("print('mcp')\n")
            args=argparse.Namespace(config=root/"missing-config.json",ssh_target=None,remote_root=None)
            output=io.StringIO()
            env={"MCP_LAB_HOST_PROJECT_ROOT":str(root),"MCP_LAB_PROJECT_NAME":"mcp-lab-test"}
            with patch.dict(os.environ,env):
                with patch("mcp_lab_control.cli.ROOT",root),contextlib.redirect_stdout(output):
                    _agent_config(args)
            payload=json.loads(output.getvalue())
            entry=payload["mcpServers"]["mcp-lab"]
            self.assertEqual(entry["command"],str(root/"bin"/"mcp-lab"))
            self.assertEqual(entry["args"],["server","run"])
            config=root/"config.json"
            save_config(MCPConfig(None,None,(sys.executable,"/opt/alternate/server.py")),config)
            args.config=config
            second=io.StringIO()
            with patch.dict(os.environ,env):
                with patch("mcp_lab_control.cli.ROOT",root),contextlib.redirect_stdout(second):
                    _agent_config(args)
            self.assertEqual(json.loads(second.getvalue())["mcpServers"]["mcp-lab"],entry)
    def test_local_agent_config_requires_project_launcher_environment(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);(root/"runtime").mkdir();(root/"runtime"/"server.py").write_text("pass\n")
            args=argparse.Namespace(config=root/"missing.json",ssh_target=None,remote_root=None)
            with patch.dict(os.environ,{},clear=True):
                with patch("mcp_lab_control.cli.ROOT",root):
                    with self.assertRaises(ConfigError):_agent_config(args)
    def test_remote_agent_generation_does_not_read_local_runtime_or_config(self):
        args=argparse.Namespace(config=Path("/not-present/config.json"),
            ssh_target="operator@server.example",remote_root="/srv/mcp-lab")
        with patch("mcp_lab_control.cli._load_server_config") as local,contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(_agent_config(args),0)
            local.assert_not_called()
        entry=json.loads(output.getvalue())["mcpServers"]["mcp-lab"]
        self.assertEqual(entry["args"][-1],"exec /srv/mcp-lab/bin/mcp-lab server run")
    def test_remote_root_without_ssh_target_is_rejected(self):
        args=argparse.Namespace(config=None,ssh_target=None,remote_root="/srv/mcp-lab")
        with patch("mcp_lab_control.cli._load_server_config") as local,self.assertRaisesRegex(ConfigError,"requires --ssh-target"):
            _agent_config(args)
        local.assert_not_called()
    def test_remote_agent_uses_ssh_stdio_without_tunnel_key(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);(root/"runtime").mkdir()
            (root/"runtime"/"server.py").write_text("print('mcp')\n")
            args=argparse.Namespace(config=root/"missing-config.json",ssh_target="operator@server.example",remote_root="/srv/mcp-lab")
            output=io.StringIO()
            with patch("mcp_lab_control.cli.ROOT",root),contextlib.redirect_stdout(output):
                _agent_config(args)
            entry=json.loads(output.getvalue())["mcpServers"]["mcp-lab"]
            self.assertEqual(entry["command"],"ssh")
            self.assertEqual(entry["args"][:5],["-T","-o","BatchMode=yes","-o","StrictHostKeyChecking=yes"])
            self.assertEqual(entry["args"][5],"operator@server.example")
            self.assertEqual(entry["args"][-1],"exec /srv/mcp-lab/bin/mcp-lab server run")
    def test_remote_agent_requires_an_explicit_remote_root(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);(root/"runtime").mkdir();(root/"runtime"/"server.py").write_text("pass\n")
            args=argparse.Namespace(config=root/"missing-config.json",ssh_target="operator@server.example",remote_root=None)
            with patch("mcp_lab_control.cli.ROOT",root):
                with self.assertRaises(ConfigError):_agent_config(args)
    def test_remote_agent_quotes_remote_paths_and_rejects_unsafe_targets(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);(root/"runtime").mkdir();(root/"runtime"/"server.py").write_text("pass\n")
            args=argparse.Namespace(config=root/"missing-config.json",ssh_target="operator@server.example",remote_root="/srv/mcp lab")
            output=io.StringIO()
            with patch("mcp_lab_control.cli.ROOT",root),contextlib.redirect_stdout(output):
                _agent_config(args)
            entry=json.loads(output.getvalue())["mcpServers"]["mcp-lab"]
            self.assertIn("'/srv/mcp lab/bin/mcp-lab'",entry["args"][-1])
            args.ssh_target="operator@server.example;touch /tmp/pwned"
            with patch("mcp_lab_control.cli.ROOT",root):
                with self.assertRaises(ConfigError):_agent_config(args)
    def test_server_set_refuses_tunnel_credential_context(self):
        args=argparse.Namespace(config=None,command="python /new/server.py")
        with patch.dict(os.environ,{"MCP_LAB_SECRET_PATH":"/run/secrets/runtime-api-key"}), \
             patch("mcp_lab_control.cli._verify_server_command") as verify:
            with self.assertRaisesRegex(ConfigError,"agent container"):_server_set(args)
            verify.assert_not_called()
    def test_server_run_and_verify_refuse_tunnel_credential_context(self):
        for argv in (["server","run"],["verify"]):
            args=_parser().parse_args(argv)
            with self.subTest(argv=argv), patch.dict(os.environ,{"MCP_LAB_SECRET_PATH":"/run/secrets/runtime-api-key"}), \
                 patch("mcp_lab_control.cli.os.execve") as execute, patch("mcp_lab_control.cli.subprocess.run") as run:
                with self.assertRaisesRegex(ConfigError,"agent container"):args.handler(args)
                execute.assert_not_called();run.assert_not_called()
    def test_server_set_can_initialize_without_canonical_runtime(self):
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)/"config.json"
            args=argparse.Namespace(config=path,command="python /new/server.py")
            with patch.dict(os.environ,{},clear=True), \
                 patch("mcp_lab_control.cli.default_server_command",side_effect=AssertionError("not installed")), \
                 patch("mcp_lab_control.cli.resolve_executable",return_value="/usr/bin/python3"), \
                 patch("mcp_lab_control.cli._verify_server_command",return_value=0) as verify:
                with contextlib.redirect_stdout(io.StringIO()):_server_set(args)
            verify.assert_called_once_with(("/usr/bin/python3","/new/server.py"),None)
            self.assertEqual(load_config(path),MCPConfig(None,None,("/usr/bin/python3","/new/server.py")))
    def test_server_set_keeps_existing_binding_when_candidate_fails(self):
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)/"config.json"
            original=MCPConfig("tunnel_0123456789abcdef0123456789abcdef","file:/tmp/runtime-api-key",("/usr/bin/python3","/old/server.py"))
            save_config(original,path)
            args=argparse.Namespace(config=path,command="/usr/bin/python3 /new/server.py")
            with patch("mcp_lab_control.cli.resolve_executable",return_value="/usr/bin/python3"), \
                 patch("mcp_lab_control.cli._verify_server_command",return_value=1), \
                 patch("mcp_lab_control.cli.save_config") as save:
                with self.assertRaises(ConfigError):_server_set(args)
                save.assert_not_called()
            self.assertEqual(load_config(path),original)
    def test_server_set_persists_only_after_candidate_verifies(self):
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)/"config.json"
            original=MCPConfig("tunnel_0123456789abcdef0123456789abcdef","file:/tmp/runtime-api-key",("/usr/bin/python3","/old/server.py"))
            save_config(original,path)
            args=argparse.Namespace(config=path,command="/usr/bin/python3 /new/server.py")
            with patch("mcp_lab_control.cli.resolve_executable",return_value="/usr/bin/python3"), \
                 patch("mcp_lab_control.cli._verify_server_command",return_value=0) as verify:
                with contextlib.redirect_stdout(io.StringIO()):_server_set(args)
            verify.assert_called_once_with(("/usr/bin/python3","/new/server.py"),original.api_key_ref)
            self.assertEqual(load_config(path).server_command,("/usr/bin/python3","/new/server.py"))
    def test_setup_checks_server_before_prompting_or_rotating_key(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);secret=root/"runtime-api-key"
            write_secret("existing-test-key-material",secret)
            args=argparse.Namespace(tunnel_id="tunnel_0123456789abcdef0123456789abcdef",
                config=root/"config.json",api_key_ref=None,replace_key=True,server_command="missing-server",force=True)
            with patch("mcp_lab_control.cli.resolve_executable",side_effect=ConfigError("server unavailable")), \
                 patch("mcp_lab_control.cli.default_secret_path",return_value=secret), \
                 patch("mcp_lab_control.cli.getpass.getpass") as prompt:
                with self.assertRaisesRegex(ConfigError,"server unavailable"):_setup(args)
                prompt.assert_not_called()
            self.assertEqual(secret.read_text(),"existing-test-key-material")
            self.assertFalse(args.config.exists())
    def test_setup_prefers_a_private_file_secret_even_when_env_key_exists(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);(root/"runtime").mkdir()
            (root/"runtime"/"server.py").write_text("print('mcp')\n")
            secret=root/"runtime-api-key";write_secret("runtime-key-material-that-is-long-enough",secret)
            config=root/"config.json"
            args=argparse.Namespace(tunnel_id="tunnel_0123456789abcdef0123456789abcdef",
                config=config,api_key_ref=None,replace_key=False,server_command=None,force=False)
            with patch.dict(os.environ,{"CONTROL_PLANE_API_KEY":"runtime-key-material-from-env"}):
                with patch("mcp_lab_control.cli.default_secret_path",return_value=secret):
                    with patch("mcp_lab_control.cli.ROOT",root):
                        with contextlib.redirect_stdout(io.StringIO()):_setup(args)
            self.assertEqual(load_config(config).api_key_ref,"file:"+str(secret))
    def test_tunnel_client_override_is_resolved_and_executable(self):
        with tempfile.TemporaryDirectory() as temporary:
            binary=Path(temporary)/"tunnel-client";binary.write_text("#!/bin/sh\n");binary.chmod(0o755)
            with patch.dict(os.environ,{"MCP_LAB_TUNNEL_CLIENT":str(binary)}):
                self.assertEqual(_resolve_tunnel_client(),str(binary.resolve()))
    def test_migration_apply_is_blocked_until_container_orchestrator_exists(self):
        args=argparse.Namespace(apply=True,install=True,publish=True)
        with self.assertRaisesRegex(ConfigError,"two-phase Docker migration pipeline"):_migrate(args)
    def test_runtime_image_explains_maintenance_only_migration_command(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch("mcp_lab_control.cli.ROOT",Path(temporary)):
                args=argparse.Namespace(apply=False,install=False,publish=False,stage=False)
                with self.assertRaisesRegex(ConfigError,"install --maintenance"):
                    _migrate(args)
    def test_config_tunnel_id_outputs_only_the_id(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);secret=root/"runtime-api-key"
            write_secret("runtime-key-material-that-is-long-enough",secret)
            config_path=root/"config.json"
            tunnel_id="tunnel_0123456789abcdef0123456789abcdef"
            save_config(MCPConfig(tunnel_id,"file:"+str(secret),(sys.executable,"/workspace/runtime/server.py")),config_path)
            output=io.StringIO()
            with contextlib.redirect_stdout(output):
                _config_tunnel_id(argparse.Namespace(config=config_path))
            self.assertEqual(output.getvalue().strip(),tunnel_id)
    def test_main_rejects_direct_host_execution(self):
        output=io.StringIO()
        with patch.dict(os.environ,{},clear=True),contextlib.redirect_stderr(output):
            self.assertEqual(main(["status"]),2)
        self.assertIn("direct host execution is disabled",output.getvalue())

class VerifyExportTests(unittest.TestCase):
    def test_generic_verify_accepts_non_migration_tool_counts(self):
        for count in (0, 3, 100):
            args=_parser().parse_args(["verify","--expected-count",str(count)])
            with patch("mcp_lab_control.cli.subprocess.run") as run:
                run.return_value.returncode=0
                self.assertEqual(args.handler(args),0)
                command=run.call_args.args[0]
                self.assertEqual(command[command.index("--expected-count")+1],str(count))

    def test_cli_exports_catalogue(self):
        args=_parser().parse_args(["verify","--expected-count","41","--include-catalogue"])
        with patch("mcp_lab_control.cli.subprocess.run") as run:
            run.return_value.returncode=0
            self.assertEqual(args.handler(args),0)
            command=run.call_args.args[0]
            self.assertIn("--include-catalogue",command)
            self.assertIn("--expected-count",command)

if __name__=="__main__":unittest.main()
