import json, os, re, shutil, signal, subprocess, tempfile, time, unittest
from pathlib import Path
SCRIPT=Path(__file__).resolve().parents[1]/"scripts"/"compose-update.sh"
DOCKER='''#!/usr/bin/env python3
import json,os,pathlib,subprocess,sys,time
a=sys.argv[1:]
with open(os.environ["FAKE_LOG"],"a") as f: f.write(json.dumps(a)+"\\n")
if a[:1]==["inspect"]:
 if "{{.State.Status}}" in a:
  if os.environ.get("FAIL_INSPECT")=="1": sys.exit(10)
  print(os.environ.get("CONTAINER_STATE","exited"))
 else: print("sha256:baseline")
elif a[:2]==["image","inspect"]:
 flag=pathlib.Path(os.environ["FAKE_DIR"])/"image-inspected"
 if os.environ.get("NO_CONTAINER")=="1" and not flag.exists(): flag.touch(); print("sha256:baseline")
 else: print("sha256:candidate")
elif a[:1]==["compose"]:
 if "config" in a and os.environ.get("SLOW_CONFIG")=="1": time.sleep(3)
 if "build" in a and os.environ.get("SLOW_CONFIG")=="1": time.sleep(5)
 if "ps" in a:
  if "--all" in a and os.environ.get("FAIL_PS")=="1": sys.exit(9)
  if os.environ.get("NO_CONTAINER")!="1": print("container")
 elif "stop" in a:
  counter=pathlib.Path(os.environ["FAKE_DIR"])/"stop-count"
  n=int(counter.read_text())+1 if counter.exists() else 1
  counter.write_text(str(n))
  if int(os.environ.get("FAIL_STOP_AT","0"))==n: sys.exit(6)
 elif "up" in a and os.environ.get("FAIL_CANDIDATE")=="1":
  flag=pathlib.Path(os.environ["FAKE_DIR"])/"failed-once"
  if not flag.exists(): flag.touch(); sys.exit(7)
 elif "run" in a and "--entrypoint" in a:
  ep=a[a.index("--entrypoint")+1]; i=a.index("-c")
  if ep=="/bin/sh": sys.exit(subprocess.run(["sh","-eu","-c",a[i+1],*a[i+2:]],env=os.environ.copy()).returncode)
  if "python" in ep: sys.exit(subprocess.run([sys.executable,"-c",a[i+1],*a[i+2:]],env=os.environ.copy()).returncode)
'''
MCP='''#!/usr/bin/env python3
import os,pathlib,sys
with open(os.environ["FAKE_RESTORE"],"w") as f: f.write(sys.argv[-1])
if os.environ.get("FAIL_RESTORE")=="1": sys.exit(8)
pathlib.Path(os.environ["MCP_LAB_STATE_DIR"]).mkdir()
'''
class RollbackTests(unittest.TestCase):
 def setup(self,temp,sudo=False,slow=False):
  p=Path(temp); (p/"scripts/ci").mkdir(parents=True); (p/"bin").mkdir(); (p/"state").mkdir()
  shutil.copy2(SCRIPT,p/"scripts/compose-update.sh")
  accept=p/"scripts/ci/accept_upgrade.sh"; accept.write_text("#!/bin/sh\nexit 0\n"); accept.chmod(0o755)
  (p/".env").write_text(f"MCP_LAB_STATE_ROOT={p/'state'}\n")
  for name,body in [("docker",DOCKER),("mcp-lab",MCP),("sudo","#!/bin/sh\nexit 1\n" if sudo else "#!/bin/sh\nexit 0\n")]:
   f=p/"bin"/name; f.write_text(body); f.chmod(0o755)
  env=os.environ.copy(); env.update(PATH=str(p/"bin")+":"+env["PATH"],FAKE_DIR=temp,FAKE_LOG=str(p/"log"),FAKE_RESTORE=str(p/"restore"),MCP_LAB_STATE_DIR=str(p/"state"),SLOW_CONFIG=str(int(slow)))
  return p,env
 def run_scenario(self,candidate=False,sudo=False,restore=False,stop_at=0,container_state="exited",no_container=False,fail_ps=False,fail_inspect=False):
  temp=tempfile.TemporaryDirectory()
  self.addCleanup(temp.cleanup)
  p,env=self.setup(temp.name,sudo=sudo)
  env.update(FAIL_CANDIDATE=str(int(candidate)),FAIL_RESTORE=str(int(restore)),FAIL_STOP_AT=str(stop_at),CONTAINER_STATE=container_state,NO_CONTAINER=str(int(no_container)),FAIL_PS=str(int(fail_ps)),FAIL_INSPECT=str(int(fail_inspect)))
  run=subprocess.run([str(p/"scripts/compose-update.sh"),"--confirm"]+(["--include-broker"] if sudo else []),env=env,capture_output=True,text=True,timeout=30)
  log=[json.loads(line) for line in (p/"log").read_text().splitlines()]
  return run,log,(p/"restore").read_text() if (p/"restore").exists() else None,p
 def test_failed_initial_stop_never_snapshots_or_restarts(self):
  run,log,restore,p=self.run_scenario(stop_at=1)
  self.assertNotEqual(run.returncode,0); self.assertIsNone(restore)
  self.assertFalse(any("run" in e and "backup" in e for e in log))
  self.assertFalse(any("up" in e for e in log))
  self.assertIn("Core stop could not be verified",run.stderr)
 def test_absent_container_allows_safe_snapshot(self):
  run,log,restore,p=self.run_scenario(no_container=True)
  self.assertEqual(run.returncode,0,run.stderr)
  self.assertTrue(any("run" in e and "backup" in e and "create" in e for e in log))
  self.assertIsNone(restore)
 def test_failed_ps_check_never_snapshots_or_restarts(self):
  run,log,restore,p=self.run_scenario(fail_ps=True)
  self.assertNotEqual(run.returncode,0); self.assertIsNone(restore)
  self.assertFalse(any("run" in e and "backup" in e for e in log))
  self.assertFalse(any("up" in e for e in log))
 def test_inspect_failure_never_snapshots_or_restarts(self):
  run,log,restore,p=self.run_scenario(fail_inspect=True)
  self.assertNotEqual(run.returncode,0); self.assertIsNone(restore)
  self.assertFalse(any("run" in e and "backup" in e for e in log))
  self.assertFalse(any("up" in e for e in log))
 def test_restarting_container_is_not_quiescent(self):
  run,log,restore,p=self.run_scenario(container_state="restarting")
  self.assertNotEqual(run.returncode,0); self.assertIsNone(restore)
  self.assertFalse(any("run" in e and "backup" in e for e in log))
  self.assertFalse(any("up" in e for e in log))
 def test_reported_running_after_stop_never_snapshots_or_restarts(self):
  run,log,restore,p=self.run_scenario(container_state="running")
  self.assertNotEqual(run.returncode,0); self.assertIsNone(restore)
  self.assertFalse(any("run" in e and "backup" in e for e in log))
  self.assertFalse(any("up" in e for e in log))
  self.assertIn("Core is not stopped",run.stderr)
 def test_failed_rollback_stop_never_restores_or_restarts(self):
  run,log,restore,p=self.run_scenario(candidate=True,stop_at=2)
  self.assertNotEqual(run.returncode,0); self.assertIsNone(restore)
  self.assertEqual(sum("up" in e for e in log),1)
  self.assertIn("Automatic Core rollback failed",run.stderr)
 def test_candidate_failure_restores_backup(self):
  run,log,restore,p=self.run_scenario(candidate=True)
  self.assertNotEqual(run.returncode,0)
  self.assertRegex(restore,rf"^{re.escape(str(p/'state'))}/upgrade-backup-\d+T\d+Z$")
  self.assertEqual(sum("up" in e for e in log),2)
  self.assertIn("Restored baseline image",run.stdout)
 def test_broker_failure_rolls_back(self):
  run,log,restore,p=self.run_scenario(sudo=True)
  self.assertNotEqual(run.returncode,0); self.assertIsNotNone(restore)
  self.assertEqual(sum("up" in e for e in log),1); self.assertIn("Restored baseline image",run.stdout)
 def test_restore_failure_stays_stopped(self):
  run,log,restore,p=self.run_scenario(candidate=True,restore=True)
  self.assertNotEqual(run.returncode,0); self.assertIsNotNone(restore)
  self.assertEqual(sum("up" in e for e in log),1)
  self.assertIn("Automatic Core rollback failed",run.stderr); self.assertNotIn("Restored baseline image",run.stdout)
 def test_update_writes_audit_history(self):
  run,log,restore,p=self.run_scenario()
  self.assertEqual(run.returncode,0,run.stderr)
  audit=p/"state"/"update-history.jsonl"
  self.assertTrue(audit.is_file(),run.stderr)
  record=json.loads(audit.read_text().splitlines()[0])
  self.assertEqual(record["status"],"updated")
  self.assertEqual(record["baseline_image_id"],"sha256:baseline")
 def test_rollback_writes_audit_history(self):
  run,log,restore,p=self.run_scenario(candidate=True)
  self.assertNotEqual(run.returncode,0)
  audit=p/"state"/"update-history.jsonl"
  self.assertTrue(audit.is_file(),run.stderr)
  record=json.loads(audit.read_text().splitlines()[0])
  self.assertEqual(record["status"],"rolled_back")
 def test_concurrent_update_is_rejected(self):
  with tempfile.TemporaryDirectory() as temp:
   p,env=self.setup(temp,slow=True)
   first=subprocess.Popen([str(p/"scripts/compose-update.sh"),"--confirm"],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
   time.sleep(0.7)
   second=subprocess.run([str(p/"scripts/compose-update.sh"),"--confirm"],env=env,capture_output=True,text=True,timeout=20)
   self.assertEqual(second.returncode,2)
   self.assertIn("Another compose-update.sh run holds",second.stderr)
   self.assertEqual(first.wait(timeout=40),0)
 def test_sigterm_exits_143(self):
  with tempfile.TemporaryDirectory() as temp:
   p,env=self.setup(temp,slow=True)
   proc=subprocess.Popen([str(p/"scripts/compose-update.sh"),"--confirm"],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
   # Wait until the recovery trap is registered (the script logs its docker
   # calls; the build call happens after the trap is armed) and the script is
   # blocked in the slow fake build.
   deadline=time.time()+15
   while time.time()<deadline:
    try:
     if any("build" in e for e in (json.loads(line) for line in (p/"log").read_text().splitlines())):
      break
    except (OSError, json.JSONDecodeError):
     pass
    time.sleep(0.2)
   time.sleep(0.3)
   proc.send_signal(signal.SIGTERM)
   self.assertEqual(proc.wait(timeout=40),143)
if __name__=="__main__": unittest.main()