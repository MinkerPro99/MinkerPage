"""Restricted same-host Unix socket client for the unprivileged media helper."""
import http.client
import json
import os
import re
import socket
from pathlib import Path

DEFAULT='/home/minkerpro99/.local/share/screenroom-helper/control.sock'

class HelperUnavailable(Exception):pass
class HelperRejected(Exception):pass

class LocalConnection(http.client.HTTPConnection):
    def __init__(self,path):super().__init__('localhost',timeout=4);self.path=path
    def connect(self):
        self.sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);self.sock.settimeout(self.timeout);self.sock.connect(self.path)

def request(method, route, data=None):
    if (method,route) not in {('GET','/status'),('POST','/compress'),('POST','/track'),('POST','/delete')} and not (method=='GET' and (re.fullmatch(r'/(?:inspect|preview)/local-[0-9a-f]{32}',route) or re.fullmatch(r'/imports/(?:SABnzbd_nzo_[A-Za-z0-9_-]{1,100}|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})',route))):
        raise ValueError('Unsupported media-helper action')
    path=Path(os.environ.get('MINKER_MOVIES_HELPER_SOCKET',DEFAULT))
    if not path.is_absolute() or not path.is_socket() or path.is_symlink():raise HelperUnavailable('Private media helper is not installed yet.')
    conn=LocalConnection(str(path))
    try:
        conn.request(method,route,body=json.dumps(data) if data is not None else None,headers={'Content-Type':'application/json'})
        response=conn.getresponse();raw=response.read(128*1024+1)
        if len(raw)>128*1024:raise ValueError()
        value=json.loads(raw)
        if not isinstance(value,dict):raise ValueError()
        if response.status>=400:raise HelperRejected(str(value.get('error','The media helper rejected the action.'))[:250])
        return value
    except (OSError,http.client.HTTPException,ValueError):raise HelperUnavailable('Private media helper is unavailable.') from None
    finally:conn.close()
