import argparse,contextlib,io,json,os,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"apps"/"control-plane"/"src"))
from mcp_lab_control.config import ConfigError,MCPConfig,default_secret_path,load_config,save_config,validate_api_key_ref,validate_tunnel_id,write_secret
from mcp_lab_control.cli import _tunnel_argv,_agent_config,_external_tunnel_clients,_server_set,_resolve_tunnel_client,_setup,_service_install

class ConfigTests(unittest.TestCase):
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
    def test_duplicate_json_keys_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)/"config.json";path.write_text('{"schema_version":1,"schema_version":1}')
            with self.assertRaises(ConfigError):load_config(path)

class CommandTests(unittest.TestCase):
    def test_tunnel_command_uses_secret_reference_not_secret(self):
        config=MCPConfig("tunnel_0123456789abcdef0123456789abcdef","file:/home/core/.config/mcp-lab/runtime-api-key",
            ("/home/core/mcp-lab/.venv/bin/python","/home/core/mcp-lab/runtime/server.py"))
        with patch("mcp_lab_control.cli._resolve_tunnel_client",return_value="/usr/bin/tunnel-client"):
            command=_tunnel_argv(config,"run")
        self.assertIn("--control-plane.tunnel-id",command);self.assertIn("--control-plane.api-key",command)
        self.assertIn(config.api_key_ref,command);self.assertIn("--mcp.command",command)
        self.assertNotIn("runtime-key-material"," ".join(command))
    def test_local_agent_config_does_not_require_openai_tunnel(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);(root/"runtime").mkdir()
            (root/"runtime"/"server.py").write_text("print('mcp')\n")
            args=argparse.Namespace(config=root/"missing-config.json",ssh_target=None,remote_root=None)
            output=io.StringIO()
            with patch("mcp_lab_control.cli.ROOT",root),contextlib.redirect_stdout(output):
                _agent_config(args)
            payload=json.loads(output.getvalue())
            entry=payload["mcpServers"]["mcp-lab"]
            self.assertEqual(entry["command"],sys.executable)
            self.assertEqual(entry["args"],[str(root/"bin"/"mcp-lab"),"server","run"])
            config=root/"config.json"
            save_config(MCPConfig(None,None,(sys.executable,"/opt/alternate/server.py")),config)
            args.config=config
            second=io.StringIO()
            with patch("mcp_lab_control.cli.ROOT",root),contextlib.redirect_stdout(second):
                _agent_config(args)
            self.assertEqual(json.loads(second.getvalue())["mcpServers"]["mcp-lab"],entry)
    def test_remote_agent_uses_ssh_stdio_without_tunnel_key(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);(root/"runtime").mkdir()
            (root/"runtime"/"server.py").write_text("print('mcp')\n")
            args=argparse.Namespace(config=root/"missing-config.json",ssh_target="core@192.168.2.100",remote_root="/home/core/mcp-lab")
            output=io.StringIO()
            with patch("mcp_lab_control.cli.ROOT",root),contextlib.redirect_stdout(output):
                _agent_config(args)
            entry=json.loads(output.getvalue())["mcpServers"]["mcp-lab"]
            self.assertEqual(entry["command"],"ssh")
            self.assertEqual(entry["args"][:5],["-T","-o","BatchMode=yes","-o","StrictHostKeyChecking=yes"])
            self.assertEqual(entry["args"][5],"core@192.168.2.100")
            self.assertEqual(entry["args"][-1],"exec /home/core/mcp-lab/bin/mcp-lab server run")

    def test_remote_agent_requires_an_explicit_remote_root(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);(root/"runtime").mkdir()
            (root/"runtime"/"server.py").write_text("print('mcp')\n")
            args=argparse.Namespace(config=root/"missing-config.json",ssh_target="core@mini-pc",remote_root=None)
            with patch("mcp_lab_control.cli.ROOT",root):
                with self.assertRaises(ConfigError):_agent_config(args)

    def test_remote_agent_quotes_remote_paths_and_rejects_unsafe_targets(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);(root/"runtime").mkdir()
            (root/"runtime"/"server.py").write_text("print('mcp')\n")
            args=argparse.Namespace(config=root/"missing-config.json",ssh_target="core@mini-pc",remote_root="/home/core/mcp lab")
            output=io.StringIO()
            with patch("mcp_lab_control.cli.ROOT",root),contextlib.redirect_stdout(output):
                _agent_config(args)
            entry=json.loads(output.getvalue())["mcpServers"]["mcp-lab"]
            self.assertIn("'/home/core/mcp lab/bin/mcp-lab'",entry["args"][-1])
            args.ssh_target="core@mini-pc;touch /tmp/pwned"
            with patch("mcp_lab_control.cli.ROOT",root):
                with self.assertRaises(ConfigError):_agent_config(args)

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

    def test_service_install_requires_file_secret_and_pins_absolute_runtime_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);(root/"bin").mkdir()
            launcher=root/"bin"/"mcp-lab";launcher.write_text("#!/bin/sh\n");launcher.chmod(0o755)
            binary=root/"tunnel-client";binary.write_text("#!/bin/sh\n");binary.chmod(0o755)
            tunnel="tunnel_0123456789abcdef0123456789abcdef"
            env_config=root/"env-config.json"
            save_config(MCPConfig(tunnel,"env:TEST_RUNTIME_KEY",(sys.executable,"/srv/server.py")),env_config)
            args=argparse.Namespace(config=env_config)
            with patch.dict(os.environ,{"TEST_RUNTIME_KEY":"runtime-key-material-that-is-long-enough","MCP_LAB_TUNNEL_CLIENT":str(binary)}):
                with patch.object(Path,"home",return_value=root),patch("mcp_lab_control.cli.ROOT",root):
                    with self.assertRaises(ConfigError):_service_install(args)
            secret=root/"runtime-api-key";write_secret("runtime-key-material-that-is-long-enough",secret)
            file_config=root/"file-config.json"
            save_config(MCPConfig(tunnel,"file:"+str(secret),(sys.executable,"/srv/server.py")),file_config)
            args.config=file_config
            with patch.dict(os.environ,{"MCP_LAB_TUNNEL_CLIENT":str(binary)}):
                with patch.object(Path,"home",return_value=root),patch("mcp_lab_control.cli.ROOT",root):
                    with contextlib.redirect_stdout(io.StringIO()):_service_install(args)
                    unit=root/".config"/"systemd"/"user"/"mcp-lab-tunnel.service"
                    content=unit.read_text()
                    self.assertIn(f"ExecStart={Path(sys.executable).resolve()} {launcher} tunnel run",content)
                    self.assertIn(f'Environment="MCP_LAB_TUNNEL_CLIENT={binary.resolve()}"',content)
                    with contextlib.redirect_stdout(io.StringIO()):_service_install(args)
                    self.assertEqual(unit.read_text(),content)
    def test_external_tunnel_process_detection_blocks_same_or_unknown_id_only(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            def process(pid,*argv):
                directory=root/str(pid);directory.mkdir()
                (directory/"cmdline").write_bytes(b"\x00".join(x.encode() for x in argv)+b"\x00")
            tunnel="tunnel_0123456789abcdef0123456789abcdef"
            process(101,"/usr/bin/tunnel-client","run","--control-plane.tunnel-id",tunnel)
            process(102,"/usr/bin/tunnel-client","run","--control-plane.tunnel-id","tunnel_abcdef0123456789abcdef0123456789")
            process(103,"/usr/bin/tunnel-client","run","--profile","homelab2")
            self.assertEqual(_external_tunnel_clients(tunnel,proc_root=root),[(101,tunnel),(103,None)])
            self.assertEqual(_external_tunnel_clients(tunnel,proc_root=root,exclude_pids={101}),[(103,None)])

if __name__=="__main__":unittest.main()
