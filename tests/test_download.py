import hashlib
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import unittest
import socket
from etl.download import download
from etl.download_ranges import download_ranges



def loopback_available():
    probe = socket.socket()
    try:
        probe.bind(('127.0.0.1', 0))
        return True
    except OSError:
        return False
    finally:
        probe.close()


class DownloadAcceptance(unittest.TestCase):
    @unittest.skipUnless(loopback_available(), 'loopback sockets unavailable in this environment')
    def test_resume_and_existing_hash_validation(self):
        content=b'fictional download evidence\n'*100
        class Handler(BaseHTTPRequestHandler):
            def do_HEAD(self):
                self.send_response(200)
                self.send_header('ETag','"fixture-v1"')
                self.send_header('Accept-Ranges','bytes')
                self.send_header('Content-Length',str(len(content)))
                self.end_headers()
            def do_GET(self):
                bounds=self.headers.get('Range','bytes=0-').split('=')[1].split('-')
                offset=int(bounds[0])
                end=int(bounds[1]) if bounds[1] else len(content)-1
                ranged='Range' in self.headers
                self.send_response(206 if ranged else 200)
                self.send_header('ETag','"fixture-v1"')
                self.send_header('Content-Length',str(end-offset+1))
                if ranged:
                    self.send_header('Content-Range',f'bytes {offset}-{end}/{len(content)}')
                self.end_headers()
                self.wfile.write(content[offset:end+1])
            def log_message(self,*args):
                pass
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        worker=threading.Thread(target=server.serve_forever,daemon=True)
        worker.start()
        try:
            with tempfile.TemporaryDirectory() as directory:
                target=Path(directory)/'source.gz'
                url=f'http://127.0.0.1:{server.server_port}/fixture'
                Path(str(target)+'.part').write_bytes(content[:123])
                Path(str(target)+'.partial.json').write_text(json.dumps(dict(url=url,validator='"fixture-v1"')))
                result=download(url,target)
                self.assertEqual(target.read_bytes(),content)
                self.assertEqual(result['sha256'],hashlib.sha256(content).hexdigest())
                self.assertEqual(download(url,target),result)
                target.write_bytes(b'changed')
                with self.assertRaises(ValueError):
                    download(url,target)
                ranged=Path(directory)/'ranged.gz'
                result=download_ranges(url,ranged,workers=2,chunk_size=512)
                self.assertEqual(ranged.read_bytes(),content)
                self.assertEqual(result['sha256'],hashlib.sha256(content).hexdigest())
        finally:
            server.shutdown()
            server.server_close()
            worker.join()
