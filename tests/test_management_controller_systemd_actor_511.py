"""Identity-only systemd probe on disposable GitHub-hosted Linux CI.

No database, CRIPTA host, production service, secret or file mutation.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest


@pytest.mark.skipif(
    sys.platform != "linux" or os.environ.get("GITHUB_ACTIONS") != "true",
    reason="Requires an isolated GitHub-hosted Linux systemd runner",
)
def test_reviewed_management_uid_contract_on_actual_systemd():
    program = """
import json, os, pwd, subprocess
def status():
    rows = dict(line.split(':', 1) for line in open('/proc/self/status') if ':' in line)
    return {'uid': os.geteuid(), 'eff': int(rows['CapEff'], 16),
            'prm': int(rows['CapPrm'], 16), 'nnp': int(rows['NoNewPrivs'])}
row = status()
child = ("import os,json; "
         "r=dict(l.split(':',1) for l in open('/proc/self/status') if ':' in l); "
         "print(json.dumps({'uid':os.geteuid(),'eff':int(r['CapEff'],16),"
         "'nnp':int(r['NoNewPrivs'])}))")
result = subprocess.run(['/usr/sbin/runuser','-u','nobody','--','/usr/bin/python3','-c',child],
                        capture_output=True,check=False,timeout=10)
row['child_rc'] = result.returncode
row['child'] = json.loads(result.stdout) if result.returncode == 0 else None
row['expected'] = pwd.getpwnam('nobody').pw_uid
print(json.dumps(row), flush=True)
"""
    properties = [
        "User=root", "Group=root", "NoNewPrivileges=yes", "PrivateDevices=yes",
        "ProtectSystem=strict", "ProtectHome=yes", "ProtectKernelTunables=yes",
        "ProtectKernelModules=yes", "ProtectControlGroups=yes", "RestrictSUIDSGID=yes",
        "LockPersonality=yes", "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK",
    ]

    def probe(ambient):
        args = [
            "sudo", "-n", "/usr/bin/systemd-run", "--quiet", "--wait", "--pipe", "--collect",
            "--unit=cripta-test-management-actor-" + str(os.getpid()) + "-" + str(int(ambient)),
            *["--property=" + value for value in properties],
        ]
        if ambient:
            args.append("--property=AmbientCapabilities=CAP_SETUID")
        result = subprocess.run(
            [*args, "/usr/bin/python3", "-c", program],
            capture_output=True, check=False, timeout=45,
        )
        assert result.returncode == 0, "isolated systemd identity probe failed"
        return json.loads(result.stdout.strip().splitlines()[-1])

    baseline, repaired = probe(False), probe(True)
    print("SYSTEMD_ACTOR_BASELINE", baseline)
    print("SYSTEMD_ACTOR_REPAIRED", repaired)
    assert baseline["uid"] == repaired["uid"] == 0
    assert baseline["nnp"] == repaired["nnp"] == 1
    assert repaired["eff"] & 0xc0 == 0xc0 and repaired["prm"] & 0xc0 == 0xc0
    assert repaired["child_rc"] == 0
    assert repaired["child"] == {"uid": repaired["expected"], "eff": 0, "nnp": 1}
