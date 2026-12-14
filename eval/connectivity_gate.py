#!/usr/bin/env python3
"""Conservative adapter around the unchanged research LVL checker.

This screens for mismatches under the supplied extraction model; it is not
signoff LVS. Unchecked or failed checks never become connectivity successes.
"""
import argparse
import json
import os
import re
import signal
from pathlib import Path
import subprocess
import sys
import tempfile

EXIT={'PASS':0,'FAIL':1,'ERROR':2,'INDETERMINATE':2,'NA':4}
POLICY_ENV = {
    'T3_ENFORCE': 'always', 'TIERS': '1,2,3', 'QUANT_NM': '2',
    'STRICT_FILL': '0', 'T1_MOVE_IS_FAIL': '0', 'AREA_KEEP': '0.5',
    'CENSUS_AREA_TOL': '0.25', 'CENSUS_AREA_WARN': '0.02',
    'T3_MAX_INST': '3000000', 'T3_MAX_DEV': '20000', 'T0_MAX_INST': '300000',
    'SD_CONTACT': 'sdt', 'LINK_SDT_V0': '0', 'ALLOW_MULTI_TOP': '0',
}

def checker_environment():
    env = {k: v for k, v in os.environ.items()
           if not k.startswith('PYTHON')
           and k not in ('TOP_CELL', 'LVL_PY', 'LVL_SUMMARIZE', 'KLAYOUT')}
    env.update(POLICY_ENV, QT_QPA_PLATFORM='offscreen', PYTHONDONTWRITEBYTECODE='1')
    return env

# Checker warnings accepted once tiers 2 and 3 have passed:
#   - limited device-census area drift;
#   - instances moved (tier 1 notes the new position; the master multiset is
#     unchanged, or tier 1 would have failed);
#   - filler/decap instances changed (a filler or decap that loses its power
#     connections changes tier 2's nets and fails there).
TOLERATED_WARNING=re.compile(r'T2 device census area drift in '
                             r'|T1 \d+ signal cell instance\(s\) moved/removed$'
                             r'|T1 filler/decap instances changed by \d+$')

def assess(raw, process_rc, allow_na=False):
    if not isinstance(raw,dict):
        return 'ERROR','Malformed checker result.'
    status=raw.get('lvl_status','ERROR')
    if not isinstance(status,str):
        return 'ERROR','Malformed checker status.'
    if status not in EXIT or process_rc != EXIT.get(status):
        return 'ERROR','Checker status and process exit do not agree.'
    if status in ('ERROR','INDETERMINATE','FAIL'):
        return status,str(raw.get('reason') or 'Checker did not pass.')
    ck=raw.get('checker_result')
    if not isinstance(ck,dict):
        return 'ERROR','Malformed checker result.'
    if any(not isinstance(ck.get(k,{}),dict) for k in ('t0','t1','t2','t3','t3_policy','degenerate_basis')):
        return 'ERROR','Malformed check details.'
    if not isinstance(ck.get('warnings',[]),list) or any(not isinstance(w,str) for w in ck.get('warnings',[])):
        return 'ERROR','Malformed checker warnings.'
    if raw.get('klayout_rc') != 0:
        return 'ERROR','KLayout did not exit successfully; its partial verdict is not accepted.'
    if ck.get('tiers') != [1,2,3] or 't0' not in ck or 't1' not in ck or 't2' not in ck:
        return 'INDETERMINATE','Required geometry, instance, and connectivity tiers are missing.'
    for obj,keys in [(ck,('skipped_hard_checks','warnings')), (ck['t0'],('violations','label_texts_lost','label_texts_added')),
                     (ck.get('t3',{}),('findings','named_net_violations'))]:
        if any(not isinstance(obj.get(k),list) for k in keys):
            return 'INDETERMINATE','Required explicit findings fields are missing or malformed.'
    if type(ck.get('advisory_fail')) is not bool:
        return 'INDETERMINATE','Missing explicit advisory status.'
    if ck.get('skipped_hard_checks') or ck.get('t3',{}).get('xref_error'):
        return 'INDETERMINATE','A required check was skipped or its named-net comparison failed to run.'
    if ck['t0']['violations'] or ck['t0']['label_texts_lost'] or ck['t0']['label_texts_added']:
        return 'FAIL','Geometry or reference labels were lost.'
    if status=='NA':
        basis=ck.get('degenerate_basis',{})
        if not allow_na or not ck.get('degenerate') or basis.get('n_inst_gold')!=0 or basis.get('n_nets_gold')!=0 or not basis.get('device_extraction'):
            return 'INDETERMINATE','NA is allowed only for explicitly declared circuit-free tasks.'
        return 'NA','Circuit-free reference: geometry screen only; excluded from circuit-equivalence denominators.'
    if not ck.get('t3_policy',{}).get('enforced') or ck.get('t3',{}).get('netlist_comparer_equal') is not True:
        return 'INDETERMINATE','An enforced device-netlist comparison did not pass.'
    if ck.get('t3',{}).get('findings') or ck['t3']['named_net_violations'] or ck.get('advisory_fail'):
        return 'INDETERMINATE','Unresolved device-check findings remain.'
    if not (ck['t3'].get('devices_gold',0)>0 or ck['t2'].get('nets_gold',0)>0):
        return 'INDETERMINATE','No usable device or terminal connectivity was extracted.'
    # Here the checker passed tiers 2 and 3: every pin connects as before and the
    # enforced device comparison found the circuits equal. The warnings that
    # leaves nothing to resolve are accepted; any other warning still needs
    # investigation rather than silently becoming success.
    if any(not TOLERATED_WARNING.match(w) for w in ck['warnings']):
        return 'INDETERMINATE','Unresolved checker warning.'
    return 'PASS','No mismatch detected by the required LVL checks; not a proof of signoff equivalence.'

def run_checker(cmd,env,timeout,stdout_path,stderr_path,cwd=None):
    # GNU timeout may put KLayout in another process group in the SAME session.
    # File-backed output prevents a descendant-held pipe from blocking cleanup.
    with open(stdout_path,'w') as stdout,open(stderr_path,'w') as stderr:
        proc=subprocess.Popen(cmd,env=env,stdout=stdout,stderr=stderr,start_new_session=True,cwd=cwd)
        try:
            return proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:os.killpg(proc.pid,signal.SIGKILL)
            except ProcessLookupError:pass
            try:subprocess.run(['pkill','-KILL','-s',str(proc.pid)],capture_output=True,timeout=5)
            except (OSError, subprocess.SubprocessError):pass
            try:proc.wait(timeout=5)
            except subprocess.TimeoutExpired:pass
            raise

def write_result(out, status_file, payload):
    # Publish the machine-readable verdict only after the status write succeeds.
    # A failed write must not leave a PASS JSON from this invocation behind.
    status_file.parent.mkdir(parents=True,exist_ok=True)
    status_file.write_text(f"{payload['lvl_status']} {payload['exit_code']} {payload['reason']}\n")
    with tempfile.TemporaryDirectory(prefix='.connectivity-',dir=out.parent) as tmp:
        pending=Path(tmp)/'verdict.json'
        pending.write_text(json.dumps(payload,indent=2))
        os.replace(pending,out)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for n in ['golden','modified','out-json','status-file']:p.add_argument('--'+n,required=True)
    p.add_argument('--task-dir',default='')
    p.add_argument('--allow-na',action='store_true')
    p.add_argument('--timeout',type=int,default=3600)
    p.add_argument('--quiet',action='store_true')
    a=p.parse_args()
    out=Path(a.out_json).resolve();out.parent.mkdir(parents=True,exist_ok=True)
    status_file=Path(a.status_file).resolve()
    golden=str(Path(a.golden).resolve());modified=str(Path(a.modified).resolve())
    task_dir=str(Path(a.task_dir).resolve()) if a.task_dir else ''
    raw_path=out.with_suffix(out.suffix+'.raw.json');raw_status=out.with_suffix(out.suffix+'.raw.status')
    # Never accept an old verdict if this invocation failed to create a new one.
    for f in [raw_path,raw_status,out,status_file]:f.unlink(missing_ok=True)
    env=checker_environment()
    cmd=['bash',str(Path(__file__).resolve().parent/'lvl/lvl_check.sh'),
         '--golden',golden,'--modified',modified,'--task-dir',task_dir,
         '--tiers','1,2,3','--out-json',str(raw_path),'--status-file',str(raw_status),
         '--timeout',str(a.timeout),'--quiet']
    raw={}; process_rc=None
    try:
        # Child Python/KLayout processes must not import from the agent sandbox.
        with tempfile.TemporaryDirectory(prefix='posteda-lvl-') as checker_cwd:
            process_rc=run_checker(cmd,env,a.timeout+30,out.with_suffix('.stdout.log'),out.with_suffix('.stderr.log'),cwd=checker_cwd)
        raw=json.loads(raw_path.read_text())
        status,reason=assess(raw,process_rc,a.allow_na)
    except Exception as e:
        status,reason='ERROR',f'{type(e).__name__}: {e}'
    payload={'schema':'posteda-connectivity-screen/1','lvl_status':status,
             'exit_code':EXIT[status],'reason':reason,
             'connectivity_screen_passed':status=='PASS',
             'geometry_only':status=='NA','process_rc':process_rc,'raw':raw,
             'checker_policy':POLICY_ENV}
    # A write failure is a process failure, never a successful verification.
    write_result(out,status_file,payload)
    if not a.quiet:print(status+': '+reason)
    return EXIT[status]

if __name__=='__main__':sys.exit(main())
