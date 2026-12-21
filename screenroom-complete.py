#!/usr/bin/env python3
"""SABnzbd post-processing marker: no network, no execution of downloaded files."""
import json,os,re,tempfile
from pathlib import Path

def main(root=Path('/downloads')):
    key=os.environ.get('SAB_NZO_ID','')
    if not re.fullmatch(r'(?:SABnzbd_nzo_[A-Za-z0-9_-]{1,100}|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})',key):return
    folder=Path(os.environ.get('SAB_COMPLETE_DIR',''))
    try:
        rel=folder.resolve().relative_to(root.resolve())
        if not rel.parts or any(p.startswith('.') for p in rel.parts):return
    except (ValueError,OSError):return
    ok=(os.environ.get('SAB_PP_STATUS')=='0' and os.environ.get('SAB_STATUS','').lower() not in ('failed','aborted') and os.environ.get('SAB_UNWANTED_EXT','').lower() not in ('1','true','yes') and os.environ.get('SAB_ENCRYPTED','').lower() not in ('1','true','yes'))
    files=[]
    try:
        value=json.loads(os.environ.get('SAB_FILES','[]'))
        if isinstance(value,list):files=[p for p in value if isinstance(p,str) and len(p)<1024][:100]
    except ValueError:pass
    target=root/'.screenroom-completed'
    if target.is_symlink() or not target.is_dir():return
    fd,name=tempfile.mkstemp(dir=target,prefix='.marker-')
    with os.fdopen(fd,'w') as f:json.dump({'ok':ok,'folder':str(rel),'files':files},f)
    os.replace(name,target/(key+'.json'))
    print('Screenroom completion marker recorded.')
if __name__=='__main__':main()
