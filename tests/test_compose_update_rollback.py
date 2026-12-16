import json, os, re, shutil, signal, sqlite3, subprocess, tempfile, time, unittest
from pathlib import Path
SCRIPT=Path(__file__).resolve().parents[1]/"scripts"/"compose-update.sh"
DOCKER='''#!/usr/bin/env python3
import json,os,pathlib,sqlite3,subprocess,sys,time
a=sys.argv[1:]
root=pathlib.Path(os.environ["FAKE_DIR"])
sidecar=os.environ.get("SIDECAR")=="1"
image=root/"current-image"
with open(os.environ["FAKE_LOG"],"a") as f: f.write(json.dumps(a)+"\\n")
if a[:1]==["inspect"]:
 if "{{.State.Status}}" in a:
  if os.environ.get("FAIL_INSPECT")=="1": sys.exit(10)
  print(os.environ.get("CONTAINER_STATE","exited"))
 elif "{{.State.Health.Status}}" in a: print(os.environ.get("BROKER_HEALTH","healthy"))
 else:
  applied=root/("image-"+a[-1])
  print("sha256:other" if a[-1]=="broker-container" and os.environ.get("BROKER_DRIFT")=="1" else applied.read_text() if applied.exists() else "sha256:baseline")
elif a[:1]==["tag"] and a[-1]!="mcp-lab:rollback": image.write_text(a[1])
elif a[:2]==["image","inspect"]:
 flag=pathlib.Path(os.environ["FAKE_DIR"])/"image-inspected"
 if os.environ.get("NO_CONTAINER")=="1" and not flag.exists(): flag.touch(); print("sha256:baseline")
 else: print("sha256:candidate")
elif a[:1]==["compose"]:
 if "config" in a and os.environ.get("SLOW_CONFIG")=="1": time.sleep(3)
 if "build" in a and os.environ.get("SLOW_CONFIG")=="1": time.sleep(5)
 if "build" in a: image.write_text("sha256:candidate")
 if "config" in a and "--services" in a and os.environ.get("SIDECAR")=="1": print("mcp\\nbroker")
 if "build" in a and os.environ.get("DIRTY_DURING_BUILD")=="1":
  (pathlib.Path(os.environ["FAKE_DIR"])/"scripts/ci/accept_upgrade.sh").write_text("#!/bin/sh\\nexit 1\\n")
 if "ps" in a:
  if "--all" in a and os.environ.get("FAIL_PS")=="1": sys.exit(9)
  if a[-1]=="broker":
   if os.environ.get("NO_BROKER")!="1": print("broker-container")
  elif os.environ.get("NO_CONTAINER")!="1": print("container")
 elif "exec" in a and "query_broker_capacity" in a[-1] and os.environ.get("BROKER_BUSY")=="1": sys.exit(11)
 elif "exec" in a and "verify_catalog" in a[-2] and os.environ.get("STALE_BUILD")=="1": sys.exit(12)
 elif "stop" in a:
  counter=pathlib.Path(os.environ["FAKE_DIR"])/"stop-count"
  n=int(counter.read_text())+1 if counter.exists() else 1
  counter.write_text(str(n))
  if int(os.environ.get("FAIL_STOP_AT","0"))==n: sys.exit(6)
 elif "up" in a:
  if sidecar:
   selected=image.read_text() if image.exists() else "sha256:baseline"
   (root/("image-"+("broker-container" if a[-1]=="broker" else "container"))).write_text(selected)
   if a[-1]=="broker" and selected=="sha256:candidate":
    with sqlite3.connect(root/"state"/"broker"/"broker.sqlite3") as db: db.execute("UPDATE marker SET value = ?",("candidate",))
  if os.environ.get("FAIL_CANDIDATE")=="1":
   flag=root/"failed-once"
   if not flag.exists(): flag.touch(); sys.exit(7)
 elif "run" in a and "--entrypoint" in a:
  ep=a[a.index("--entrypoint")+1]; i=a.index("-c")
  if ep=="/bin/sh": sys.exit(subprocess.run(["sh","-eu","-c",a[i+1],*a[i+2:]],env=os.environ.copy()).returncode)
  if "python" in ep:
   if "query_broker_capacity" in a[i+1]: sys.exit(11 if os.environ.get("BROKER_BUSY_AFTER_STOP")=="1" else 0)
   sys.exit(subprocess.run([sys.executable,"-c",a[i+1],*a[i+2:]],env=os.environ.copy()).returncode)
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
 def run_scenario(self,candidate=False,sudo=False,restore=False,stop_at=0,container_state="exited",no_container=False,fail_ps=False,fail_inspect=False,sidecar=False,no_broker=False,broker_drift=False,broker_health="healthy",broker_busy=False,broker_busy_after_stop=False,before_update=None):
  temp=tempfile.TemporaryDirectory()
  self.addCleanup(temp.cleanup)
  p,env=self.setup(temp.name,sudo=sudo)
  env.update(FAIL_CANDIDATE=str(int(candidate)),FAIL_RESTORE=str(int(restore)),FAIL_STOP_AT=str(stop_at),CONTAINER_STATE=container_state,NO_CONTAINER=str(int(no_container)),FAIL_PS=str(int(fail_ps)),FAIL_INSPECT=str(int(fail_inspect)))
  env.update(SIDECAR=str(int(sidecar)),NO_BROKER=str(int(no_broker)),BROKER_DRIFT=str(int(broker_drift)),BROKER_HEALTH=broker_health,BROKER_BUSY=str(int(broker_busy)),BROKER_BUSY_AFTER_STOP=str(int(broker_busy_after_stop)))
  if sidecar:
   (p/"state"/"registry").mkdir(); (p/"state"/"broker").mkdir()
   env["MCP_LAB_STATE_DIR"]=str(p/"state"/"registry")
   with sqlite3.connect(p/"state"/"broker"/"broker.sqlite3") as db:
    db.executescript("CREATE TABLE broker_reservations(worker_id TEXT); CREATE TABLE broker_intents(state TEXT); CREATE TABLE marker(value TEXT);")
    db.execute("INSERT INTO marker VALUES (?)",("baseline",))
  if before_update is not None:
   before_update(Path(env["MCP_LAB_STATE_DIR"]))
  run=subprocess.run([str(p/"scripts/compose-update.sh"),"--confirm"]+(["--include-broker"] if sudo else []),env=env,capture_output=True,text=True,timeout=30)
  log=[json.loads(line) for line in (p/"log").read_text().splitlines()]
  return run,log,(p/"restore").read_text() if (p/"restore").exists() else None,p
 def test_sidecar_preflight_refuses_inconsistent_or_busy_topology(self):
  scenarios=[({"sudo":True},"Legacy --include-broker"),({"no_broker":True},"must both exist"),({"broker_drift":True},"image identities differ"),({"broker_health":"unhealthy"},"not healthy"),({"broker_busy":True},"busy or unreachable")]
  for options,message in scenarios:
   with self.subTest(options=options):
    run,log,restore,p=self.run_scenario(sidecar=True,**options)
    self.assertNotEqual(run.returncode,0)
    self.assertIn(message,run.stderr)
    self.assertIsNone(restore)
    self.assertFalse(any("build" in e or "stop" in e or "up" in e or e[0]=="tag" for e in log))
 def test_sidecar_update_and_rollback_preserve_pair_identity(self):
  for failure in (False,True):
   with self.subTest(failure=failure):
    run,log,restore,p=self.run_scenario(sidecar=True,candidate=failure)
    self.assertEqual(run.returncode!=0,failure,run.stderr)
    self.assertEqual([e[-1] for e in log if "stop" in e][:2],["mcp","broker"])
    self.assertTrue(list((p/"state").glob("upgrade-backup-*-broker/sha256")))
    expected="sha256:baseline" if failure else "sha256:candidate"
    self.assertEqual((p/"image-container").read_text(),expected)
    self.assertEqual((p/"image-broker-container").read_text(),expected)
    with sqlite3.connect(p/"state"/"broker"/"broker.sqlite3") as db:
     self.assertEqual(db.execute("SELECT value FROM marker").fetchone()[0],"baseline" if failure else "candidate")
    self.assertEqual(restore is not None,failure)
 def test_sidecar_busy_after_core_stop_never_stops_broker(self):
  run,log,restore,p=self.run_scenario(sidecar=True,broker_busy_after_stop=True)
  self.assertNotEqual(run.returncode,0); self.assertIsNone(restore)
  self.assertEqual([e[-1] for e in log if "stop" in e],["mcp"])
  self.assertFalse(any("backup" in e and "create" in e for e in log))
 def test_sidecar_rollback_stop_failure_never_restores(self):
  run,log,restore,p=self.run_scenario(sidecar=True,candidate=True,stop_at=4)
  self.assertNotEqual(run.returncode,0); self.assertIsNone(restore)
  self.assertIn("Automatic Core rollback failed",run.stderr)
  self.assertFalse(list((p/"state").glob("broker-candidate-failed-*")))
 def test_rollback_leaves_private_registry_and_broker_untouched(self):
  for name,link in (("beads",False),("migrated",False),("beads",True)):
   with self.subTest(name=name,link=link):
    def prepare(registry):
     nonlocal inode
     private=registry/name
     if link:
      private.symlink_to("missing",target_is_directory=True)
     else:
      private.mkdir(mode=0o700)
      (private/"dummy").write_text("private fixture")
     inode=private.lstat().st_ino
    inode=None
    run,log,restore,p=self.run_scenario(sidecar=True,candidate=True,before_update=prepare)
    self.assertEqual(run.returncode,7,run.stderr)
    self.assertIn("Automatic rollback blocked",run.stderr)
    self.assertIn("docs/recovery.md",run.stderr)
    self.assertNotIn("Restored baseline image",run.stdout)
    self.assertIsNone(restore)
    self.assertEqual([e[-1] for e in log if "stop" in e],["mcp","broker","mcp","broker"])
    self.assertEqual(sum("up" in e for e in log),1)
    self.assertEqual((p/"current-image").read_text(),"sha256:candidate")
    self.assertFalse(list((p/"state").glob("*-candidate-failed-*")))
    self.assertTrue(list((p/"state").glob("upgrade-backup-*-broker/sha256")))
    private=p/"state"/"registry"/name
    self.assertEqual(private.lstat().st_ino,inode)
    if link:
     self.assertEqual(private.readlink(),Path("missing"))
    else:
     self.assertEqual((private/"dummy").read_text(),"private fixture")
    with sqlite3.connect(p/"state"/"broker"/"broker.sqlite3") as db:
     self.assertEqual(db.execute("SELECT value FROM marker").fetchone()[0],"candidate")
 def git_fixture(self,p):
  (p/".gitignore").write_text("/*\n!/.gitignore\n!/scripts/\n")
  def git(*args):
   return subprocess.check_output(["git","-C",str(p),*args],stderr=subprocess.STDOUT,text=True).strip()
  git("init","-q")
  git("add","--",".gitignore","scripts")
  git("-c","user.name=MCP Lab Test","-c","user.email=test@example.invalid","-c","commit.gpgsign=false","-c","core.hooksPath=/dev/null","commit","-qm","fixture")
  return git("rev-parse","HEAD")
 def guarded_scenario(self,*,wrong=False,dirty=False,during_build=False,stale=False):
  temp=tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
  p,env=self.setup(temp.name); head=self.git_fixture(p)
  if dirty: (p/"scripts/ci/accept_upgrade.sh").write_text("#!/bin/sh\nexit 1\n")
  env["STALE_BUILD"]=str(int(stale))
  env["DIRTY_DURING_BUILD"]=str(int(during_build))
  run=subprocess.run([str(p/"scripts/compose-update.sh"),"--confirm","--expected-head","0"*len(head) if wrong else head],env=env,capture_output=True,text=True,timeout=30)
  log=[json.loads(line) for line in (p/"log").read_text().splitlines()] if (p/"log").exists() else []
  return run,log
 def test_prepared_release_binds_baseline_and_checks_deployed_sha(self):
  with tempfile.TemporaryDirectory() as tmp:
   p,env=self.setup(tmp)
   baseline="sha256:"+"a"*64
   image="sha256:"+"b"*64
   fake=p/"bin/docker"
   fake.write_text(DOCKER.replace("sha256:baseline",baseline).replace("sha256:candidate",image))
   head=self.git_fixture(p)
   command=[str(p/"scripts/compose-update.sh"),"--confirm","--expected-head",head,
            "--release-sha","e"*64,"--prepared-image",image,"--expected-baseline"]
   failed=subprocess.run([*command,image],env=env,capture_output=True,timeout=30)
   self.assertNotEqual(failed.returncode,0)
   self.assertFalse((p/"stop-count").exists())
   run=subprocess.run([*command,baseline],env=env,capture_output=True,text=True,timeout=30)
   self.assertEqual(run.returncode,0,run.stderr)
   log=[json.loads(line) for line in (p/"log").read_text().splitlines()]
   self.assertFalse(any("build" in e for e in log))
   self.assertTrue(any("exec" in e and "verify_catalog" in e[-2] and e[-1]=="e"*64 for e in log))
 def test_guarded_update_accepts_exact_clean_checkout(self):
  run,log=self.guarded_scenario()
  self.assertEqual(run.returncode,0,run.stderr)
  self.assertTrue(any("build" in e for e in log))
  self.assertTrue(any("exec" in e and "verify_catalog" in e[-2] for e in log))
 def test_guarded_update_rolls_back_on_runtime_revision_mismatch(self):
  run,log=self.guarded_scenario(stale=True)
  self.assertNotEqual(run.returncode,0)
  self.assertIn("Restored baseline image",run.stdout)
 def test_guarded_update_rejects_wrong_head_before_docker(self):
  run,log=self.guarded_scenario(wrong=True)
  self.assertNotEqual(run.returncode,0); self.assertEqual(log,[])
  self.assertIn("does not match the rollout checkout",run.stderr)
 def test_guarded_update_rejects_dirty_checkout_before_docker(self):
  run,log=self.guarded_scenario(dirty=True)
  self.assertNotEqual(run.returncode,0); self.assertEqual(log,[])
  self.assertIn("requires a clean Git checkout",run.stderr)
 def test_guarded_update_detects_drift_without_stopping_or_restarting(self):
  run,log=self.guarded_scenario(during_build=True)
  self.assertNotEqual(run.returncode,0)
  self.assertIn("requires a clean Git checkout",run.stderr)
  self.assertTrue(any(e[:2]==["tag","sha256:baseline"] and e[-1]=="mcp-lab:local" for e in log))
  self.assertFalse(any("stop" in e or "up" in e or "backup" in e for e in log))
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