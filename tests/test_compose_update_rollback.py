import json, os, shutil, subprocess, tempfile, unittest
from pathlib import Path
SCRIPT=Path(__file__).resolve().parents[1]/"scripts"/"compose-update.sh"
DOCKER='''#!/usr/bin/env python3
import json,os,pathlib,subprocess,sys
a=sys.argv[1:]
with open(os.environ["FAKE_LOG"],"a") as f: f.write(json.dumps(a)+"\\n")
if a[:1]==["inspect"]: print("sha256:baseline")
elif a[:2]==["image","inspect"]: print("sha256:candidate")
elif a[:1]==["compose"]:
 if "ps" in a: print("container")
 elif "up" in a and os.environ.get("FAIL_CANDIDATE")=="1":
  flag=pathlib.Path(os.environ["FAKE_DIR"])/"failed-once"
  if not flag.exists(): flag.touch(); sys.exit(7)
 elif "run" in a and "--entrypoint" in a and "/bin/sh" in a:
  i=a.index("-c"); sys.exit(subprocess.run(["sh","-eu","-c",a[i+1],*a[i+2:]],env=os.environ.copy()).returncode)
'''
MCP='''#!/usr/bin/env python3
import os,pathlib,sys
with open(os.environ["FAKE_RESTORE"],"w") as f: f.write(sys.argv[-1])
if os.environ.get("FAIL_RESTORE")=="1": sys.exit(8)
pathlib.Path(os.environ["MCP_LAB_STATE_DIR"]).mkdir()
'''
class RollbackTests(unittest.TestCase):
 def run_scenario(self,candidate=False,sudo=False,restore=False):
  with tempfile.TemporaryDirectory() as temp:
   p=Path(temp); (p/"scripts/ci").mkdir(parents=True); (p/"bin").mkdir(); (p/"state").mkdir()
   shutil.copy2(SCRIPT,p/"scripts/compose-update.sh")
   accept=p/"scripts/ci/accept_upgrade.sh"; accept.write_text("#!/bin/sh\nexit 0\n"); accept.chmod(0o755)
   for name,body in [("docker",DOCKER),("mcp-lab",MCP),("sudo","#!/bin/sh\nexit 1\n" if sudo else "#!/bin/sh\nexit 0\n")]:
    f=p/"bin"/name; f.write_text(body); f.chmod(0o755)
   env=os.environ.copy(); env.update(PATH=str(p/"bin")+":"+env["PATH"],FAKE_DIR=temp,FAKE_LOG=str(p/"log"),FAKE_RESTORE=str(p/"restore"),MCP_LAB_STATE_DIR=str(p/"state"),FAIL_CANDIDATE=str(int(candidate)),FAIL_RESTORE=str(int(restore)))
   run=subprocess.run([str(p/"scripts/compose-update.sh"),"--confirm"]+(["--include-broker"] if sudo else []),env=env,capture_output=True,text=True,timeout=20)
   log=[json.loads(line) for line in (p/"log").read_text().splitlines()]
   return run,log,(p/"restore").read_text() if (p/"restore").exists() else None
 def test_candidate_failure_restores_backup(self):
  run,log,restore=self.run_scenario(candidate=True)
  self.assertNotEqual(run.returncode,0)
  self.assertRegex(restore,r"^/var/lib/mcp-lab/\.state/upgrade-backup-\d+T\d+Z$")
  self.assertEqual(sum("up" in e for e in log),2)
  self.assertIn("Restored baseline image",run.stdout)
 def test_broker_failure_rolls_back(self):
  run,log,restore=self.run_scenario(sudo=True)
  self.assertNotEqual(run.returncode,0); self.assertIsNotNone(restore)
  self.assertEqual(sum("up" in e for e in log),1); self.assertIn("Restored baseline image",run.stdout)
 def test_restore_failure_stays_stopped(self):
  run,log,restore=self.run_scenario(candidate=True,restore=True)
  self.assertNotEqual(run.returncode,0); self.assertIsNotNone(restore)
  self.assertEqual(sum("up" in e for e in log),1)
  self.assertIn("Automatic Core rollback failed",run.stderr); self.assertNotIn("Restored baseline image",run.stdout)
if __name__=="__main__": unittest.main()
