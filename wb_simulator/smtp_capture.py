"""Disposable SMTP/HTTP capture, only inside the WB sandbox network."""
import asyncore
import json
import smtpd
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

messages = []
class Capture(smtpd.SMTPServer):
    def process_message(self, peer, mailfrom, rcpttos, data, **kwargs):
        messages.append({'sender':mailfrom,'recipients':rcpttos,'message':data.decode('utf-8',errors='replace')})

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != '/messages':
            self.send_error(404); return
        data=json.dumps(messages).encode()
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(data)))
        self.end_headers(); self.wfile.write(data)
    def log_message(self, *args):
        pass

Capture(('0.0.0.0',1025),None)
threading.Thread(target=asyncore.loop,daemon=True).start()
HTTPServer(('0.0.0.0',8025),Handler).serve_forever()
