"""离线入口实际执行、隔离用户数据，构建顺序用真实shell+受控工具验证。"""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('allow,expected', [(True, 0), (False, 1)])
def test_source_entry_checks_reader_without_gui_or_user_data(tmp_path, allow, expected):
    user = tmp_path / 'user-data'; user.mkdir(); (user / 'sentinel').write_text('untouched')
    dest = tmp_path / 'report.json'
    cmd = [sys.executable, '-m', 'app.app', '--verify-reading-bundle', '--report', str(dest)]
    if allow:cmd.append('--allow-source')
    proc = subprocess.run(cmd, cwd=ROOT, env=dict(os.environ, ASSISTANT_DATA_DIR=str(user)),
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == expected, proc.stderr
    report = json.loads(dest.read_text())
    assert report['mode'] == 'source' and report['bundle_verified'] is False
    assert report['attempts'] == {'network': 0, 'subprocess': 0} and report['data_isolated']
    assert all(c['state']=='passed' for c in report['checks'] if c['name'] not in {'execution_mode','reading_resource_manifest','frozen_skill_cache'})
    assert next(c for c in report['checks'] if c['name']=='reading_resource_manifest')['state']=='not_applicable'
    assert list(user.iterdir()) == [user/'sentinel'] and not list(tmp_path.glob('.reading-check-*'))


def test_offline_guard_blocks_and_counts_swallowed_attempts(tmp_path):
    code='''import socket,subprocess
from app.bundle_verify import offline_guard
with offline_guard() as attempts:
 class ChildPopen(subprocess.Popen):
  pass
 for fn in (lambda:socket.create_connection(('127.0.0.1',1)),lambda:subprocess.Popen(['MUST_NOT_START']),lambda:ChildPopen(['MUST_NOT_START'])):
  try:fn()
  except RuntimeError:pass
 assert attempts=={'network':1,'subprocess':2}
'''
    result = subprocess.run([sys.executable, '-c', code], cwd=ROOT, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr


def fake_build(tmp_path, failure=''):
    tools=tmp_path/'tools';tools.mkdir();log=tmp_path/'events.jsonl'
    def script(name, body):
        p=tools/name;p.write_text('#!'+sys.executable+'\n'+body);p.chmod(0o755);return p
    script('uname', 'print("Darwin")\n')
    script('codesign', '''import os,sys,json
from pathlib import Path
stage='sign' if '--force' in sys.argv else 'signature_verify'
with Path(os.environ['EVENT_LOG']).open('a') as f:f.write(json.dumps(stage)+'\\n')
raise SystemExit(23 if os.environ.get('FAIL_STAGE')==stage else 0)
''')
    binary='''import os,sys,json
from pathlib import Path
with Path(os.environ['EVENT_LOG']).open('a') as f:f.write(json.dumps('reading_verify')+'\\n')
if os.environ.get('REPORT_MODE')!='missing':
 Path(sys.argv[sys.argv.index('--report')+1]).write_text(json.dumps({'state':'passed','bundle_verified':os.environ.get('REPORT_MODE')!='invalid','attempts':{'network':0,'subprocess':0}}))
'''
    python=script('fixture-python', '''import os,sys,json
from pathlib import Path
args=sys.argv[1:]
def event(s):
 with Path(os.environ['EVENT_LOG']).open('a') as f:f.write(json.dumps(s)+'\\n')
if args[:2]==['-m','PyInstaller']:
 import plistlib
 with Path('packaging/macos/Info.plist').open('rb') as stream: info=plistlib.load(stream)
 event('build');app=Path(args[args.index('--distpath')+1])/(info['CFBundleName']+'.app');bin=app/'Contents/MacOS'/info['CFBundleExecutable'];bin.parent.mkdir(parents=True,exist_ok=True)
 bin.write_text('#!'+sys.executable+'\\n'+os.environ['FAKE_APP_BODY']);bin.chmod(0o755)
elif args and args[0]=='-' and len(args)>1:
 sys.argv=args;exec(sys.stdin.read())
elif args and args[0].endswith('write_source_manifest.py'):
 event('manifest');dest=Path(args[1])/'Contents/Resources/SOURCE_MANIFEST.json';dest.parent.mkdir(parents=True,exist_ok=True);dest.write_text('{}')
''')
    env=dict(os.environ, PATH=str(tools)+os.pathsep+os.environ['PATH'], EVENT_LOG=str(log),
             FAKE_APP_BODY=binary, FAIL_STAGE=failure, ASSISTANT_BUILD_PYTHON=str(python),
             ASSISTANT_BUILD_WORK_DIR=str(tmp_path/'build'), ASSISTANT_BUILD_DIST_DIR=str(tmp_path/'dist'))
    return env, log


def test_build_writes_resources_then_signs_and_verifies_runtime(tmp_path):
    env,log=fake_build(tmp_path)
    result=subprocess.run(['bash',str(ROOT/'packaging/macos/build_app.sh')],cwd=ROOT,env=env,capture_output=True,text=True,timeout=20)
    assert result.returncode==0,result.stderr+result.stdout
    assert [json.loads(x) for x in log.read_text().splitlines()]==['build','manifest','sign','signature_verify','reading_verify','signature_verify']


@pytest.mark.parametrize('failure',['sign','signature_verify'])
def test_failed_signature_never_returns_success_or_runs_app(tmp_path,failure):
    env,log=fake_build(tmp_path,failure)
    result=subprocess.run(['bash',str(ROOT/'packaging/macos/build_app.sh')],cwd=ROOT,env=env,capture_output=True,text=True,timeout=20)
    assert result.returncode!=0
    assert 'reading_verify' not in [json.loads(x) for x in log.read_text().splitlines()]


def test_custom_clean_is_refused_without_deleting_output(tmp_path):
    env,log=fake_build(tmp_path);dist=Path(env['ASSISTANT_BUILD_DIST_DIR']);dist.mkdir();(dist/'sentinel').write_text('keep')
    result=subprocess.run(['bash',str(ROOT/'packaging/macos/build_app.sh'),'--clean'],cwd=ROOT,env=env,capture_output=True,text=True,timeout=10)
    assert result.returncode!=0 and (dist/'sentinel').read_text()=='keep' and not log.exists()


@pytest.mark.parametrize('mode',['missing','invalid'])
def test_exit_zero_without_fresh_valid_bundle_report_is_rejected(tmp_path,mode):
    env,log=fake_build(tmp_path);env['REPORT_MODE']=mode
    build=Path(env['ASSISTANT_BUILD_WORK_DIR']);build.mkdir()
    (build/'reading-verification.json').write_text(json.dumps({'state':'passed','bundle_verified':True,'attempts':{'network':0,'subprocess':0}}))
    result=subprocess.run(['bash',str(ROOT/'packaging/macos/build_app.sh')],cwd=ROOT,env=env,capture_output=True,text=True,timeout=20)
    assert result.returncode!=0
    assert [json.loads(x) for x in log.read_text().splitlines()].count('signature_verify')==1
