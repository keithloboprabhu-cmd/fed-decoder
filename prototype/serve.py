"""Local preview: serves this folder and wraps index.html the way the artifact host does."""
import http.server, os, sys

ROOT = os.path.dirname(os.path.abspath(__file__))
HEAD = ('<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" '
        'content="width=device-width, initial-scale=1, viewport-fit=cover"></head><body style="margin:0">')
TAIL = '</body></html>'


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=ROOT, **k)

    def do_GET(self):
        if self.path.split('?')[0] in ('/', '/index.html'):
            with open(os.path.join(ROOT, 'index.html'), encoding='utf-8') as f:
                body = (HEAD + f.read() + TAIL).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            super().do_GET()


if __name__ == '__main__':
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    print(f'Serving http://localhost:{port}/')
    http.server.ThreadingHTTPServer(('', port), Handler).serve_forever()
