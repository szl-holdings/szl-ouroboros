"""Local, synthetic demonstration only. Does not inspect hosts."""
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from szl_ouroboros.runtime_observatory import canonical, payload

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path=="/api/observations":
            self.send_bytes(200,"application/json; charset=utf-8",canonical(payload()))
        elif self.path in ("/","/index.html"):
            try:
                body=Path(__file__).with_name("index.html").read_bytes()
            except FileNotFoundError:
                self.send_bytes(503,"text/plain; charset=utf-8",b"Frontend unavailable")
                return
            self.send_bytes(200,"text/html; charset=utf-8",body)
        else:
            self.send_bytes(404,"text/plain; charset=utf-8",b"Not found")
    def do_HEAD(self):
        self.send_bytes(405,"text/plain; charset=utf-8",b"",head=True)
    def do_POST(self):
        self.send_bytes(405,"text/plain; charset=utf-8",b"Read-only")
    do_PUT=do_POST
    do_PATCH=do_POST
    do_DELETE=do_POST
    def send_bytes(self,status,content_type,body,head=False):
        self.send_response(status)
        self.send_header("Content-Type",content_type)
        self.send_header("Content-Length",str(len(body)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.end_headers()
        if not head:
            self.wfile.write(body)
    def log_message(self,*args):
        pass

def serve(port=8000):
    """Only local loopback; no remote exposure, no dynamic routes or inputs."""
    with ThreadingHTTPServer(("127.0.0.1",port),Handler) as httpd:
        print(f"Synthetic read-only observatory: http://127.0.0.1:{httpd.server_port}",flush=True)
        httpd.serve_forever()

if __name__=="__main__":
    serve()
