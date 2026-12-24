"""Materialize the unchanged Python corpus around Windows-only fixture paths."""
import os
from pathlib import Path,PurePosixPath
import re
import subprocess
import tarfile
import hashlib
import json
import sys

WINDOWS=os.name=='nt'
RESERVED=re.compile(r'^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)',re.I)


def git_run(command,*,timeout,check=False,capture_output=False,stdout=None,input=None):
    """Read Git source without downloading LFS payloads; stop timed-out children."""
    environment={**os.environ,'GIT_LFS_SKIP_SMUDGE':'1','GIT_TERMINAL_PROMPT':'0','GCM_INTERACTIVE':'Never'}
    process=subprocess.Popen(command,env=environment,stdin=subprocess.PIPE if input is not None else None,
                             stdout=subprocess.PIPE if capture_output else stdout,
                             stderr=subprocess.PIPE if capture_output else None,
                             creationflags=subprocess.CREATE_NO_WINDOW if WINDOWS else 0)
    try:output,error=process.communicate(input,timeout=timeout)
    except subprocess.TimeoutExpired:
        if WINDOWS:
            subprocess.run(['taskkill','/PID',str(process.pid),'/T','/F'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=30,check=False)
        process.kill();output,error=process.communicate()
        raise subprocess.TimeoutExpired(command,timeout,output=output,stderr=error) from None
    result=subprocess.CompletedProcess(command,process.returncode,output,error)
    if check:result.check_returncode()
    return result


def validated_ineligible(directory):
    """Reuse only a bound terminal receipt for this host/runtime and exact snapshot."""
    directory=Path(directory)
    try:
        def read(name):return json.loads((directory/name).read_text(encoding='utf8'))
        receipt=read('ineligible.json');issue=read('issue.json');snap=read('snapshot.json')
        reason=receipt.get('reason')
        if reason=='source_materialization_unavailable':
            if not WINDOWS:return None
        elif reason=='target_not_parseable_by_frozen_runtime':
            if receipt.get('python')!=sys.version.split()[0]:return None
        else:return None
        if receipt.get('training_eligible') is not False:return None
        if any(receipt.get(key)!=issue[key] for key in ('instance_id','repo','issue_number','base_commit')):return None
        if snap['commit']!=issue['base_commit'] or receipt['snapshot_sha256']!=snap['sha256']:return None
        if Path(snap['file']).name!=snap['file']:return None
        with (directory.parent.parent/'snapshots'/snap['file']).open('rb') as stream:
            if hashlib.file_digest(stream,'sha256').hexdigest()!=snap['sha256']:return None
        return receipt
    except (OSError,ValueError,KeyError,TypeError):return None


def windows_path_problem(name,root):
    parts=PurePosixPath(name).parts
    # Refuse DOS short-name aliases of the private .git directory as well.
    if any(part.lower()=='.git' or '~' in part for part in parts):
        return 'invalid Windows path'
    if any(re.search(r'[<>:"\\|?*\x00-\x1f]',part) or part.endswith((' ','.')) or RESERVED.match(part) for part in parts):
        return 'invalid Windows path'
    if len(str(Path(root).resolve()))+1+len(name)>=240:
        return 'long Windows path'
    return None


def windows_omissions(names,root):
    omitted=[];python_names=set()
    for name in names:
        if (PurePosixPath(name).is_absolute() or '..' in PurePosixPath(name).parts
                or any(ord(character)<32 for character in name)):
            raise ValueError('Cannot safely encode Windows checkout path: '+repr(name))
        if name.endswith('.py'):
            if name.casefold() in python_names:raise ValueError('Python path collision on Windows: '+name)
            python_names.add(name.casefold())
        problem=windows_path_problem(name,root)
        if not problem:continue
        if name.endswith('.py'):
            if problem=='invalid Windows path':
                raise ValueError('Cannot materialize Python source on Windows: '+name)
            # Git core.longpaths supports Python sources with long paths.
            continue
        omitted.append(name)
    return omitted


def prepare_windows_checkout(path,sha):
    if not WINDOWS:return []
    path=Path(path)
    command=['git','-C',str(path)]
    result=subprocess.run(command+['ls-tree','-rz','--name-only',sha],capture_output=True,check=True,timeout=120)
    names=result.stdout.decode('utf8').rstrip('\0').split('\0')
    omitted=windows_omissions(names,path)
    subprocess.run(command+['config','core.longpaths','true'],check=True,timeout=30)
    # Write rules before checkout; sparse-checkout set would first materialize HEAD.
    subprocess.run(command+['config','core.sparseCheckout','true'],check=True,timeout=30)
    subprocess.run(command+['config','core.sparseCheckoutCone','false'],check=True,timeout=30)
    rules=path/'.git/info/sparse-checkout';rules.parent.mkdir(parents=True,exist_ok=True)
    escaped=[re.sub(r'([\\*?\[\] ])',r'\\\1',name) for name in omitted]
    rules.write_text('/*\n'+''.join('!/'+name+'\n' for name in escaped),encoding='utf8')
    # Git validates even omitted index paths on Windows. This setting is local
    # to this disposable clone; unsafe names are excluded before materialization.
    subprocess.run(command+['config','core.protectNTFS','false'],check=True,timeout=30)
    return omitted


def extract_snapshot(archive,root):
    root=Path(root)
    def checked(member,destination):
        member=tarfile.data_filter(member,destination)
        if member is None:return None
        if WINDOWS and not member.isdir() and windows_path_problem(member.name,root):
            if member.name.endswith('.py'):
                if windows_path_problem(member.name,root)=='invalid Windows path':
                    raise ValueError('Cannot materialize Python snapshot source on Windows: '+member.name)
            else:return None
        return member
    with tarfile.open(archive) as snapshot:snapshot.extractall(root,filter=checked)
