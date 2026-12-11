#!/usr/bin/env python3
# Allowlisting HTTP proxy on a UNIX socket for a sandboxed coding agent: it forwards only inference and read paths to
# the local Ollama server and logs every request. It also logs 'MODEL <name>' from each POST body's "model" field,
# which run_job.sh uses as proof of which model the agent really asked for (not just which flag was passed).
# usage: model_logging_proxy.py SOCKET_PATH LOG_PATH   (env OLLAMA_HOST_PORT, default localhost:11434)
# HTTP proxy on a UNIX socket -> the local Ollama server, allowlisting read/inference paths only. Logs every request.
import sys, os, json, socketserver, http.server, http.client, time
SOCK, LOG = sys.argv[1], sys.argv[2]
ALLOW = ('/v1/chat/completions','/v1/completions','/v1/responses','/v1/models','/api/tags','/api/show','/api/version','/api/chat','/api/generate')
def log(s):
    with open(LOG,'a') as f: f.write(time.strftime('%H:%M:%S ')+s+'\n')
class H(http.server.BaseHTTPRequestHandler):
    protocol_version='HTTP/1.0'
    def address_string(self): return 'sandbox'
    def log_message(self,*a): pass
    def handle_any(self):
        path=self.path.split('?')[0]
        n=int(self.headers.get('Content-Length') or 0); body=self.rfile.read(n) if n else None
        if not path.startswith(ALLOW) or self.command not in ('GET','POST','HEAD'):
            log(f'DENY {self.command} {self.path}'); self.send_response(403); self.end_headers(); return
        log(f'ALLOW {self.command} {self.path} {n}B')
        if body and self.command=='POST':
            try:
                m=json.loads(body).get('model')
                if m: log(f'MODEL {m}')
            except Exception: pass
        h,_,p=os.environ.get('OLLAMA_HOST_PORT','localhost:11434').partition(':')
        c=http.client.HTTPConnection(h,int(p or 11434),timeout=900)
        hd={k:v for k,v in self.headers.items() if k.lower() not in ('host','connection','content-length','transfer-encoding')}
        c.request(self.command,self.path,body=body,headers=hd); r=c.getresponse()
        self.send_response(r.status)
        for k,v in r.getheaders():
            if k.lower() not in ('transfer-encoding','connection','content-length'): self.send_header(k,v)
        self.send_header('Connection','close'); self.end_headers()
        while True:
            ch=r.read1(65536)
            if not ch: break
            self.wfile.write(ch); self.wfile.flush()
        log(f'DONE {self.command} {path} {r.status}')
    do_GET=do_POST=do_HEAD=do_PUT=do_DELETE=do_PATCH=handle_any
class S(socketserver.ThreadingMixIn, socketserver.UnixStreamServer): daemon_threads=True
if os.path.exists(SOCK): os.unlink(SOCK)
S(SOCK,H).serve_forever()
