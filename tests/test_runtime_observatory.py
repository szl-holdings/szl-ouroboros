import json, unittest, threading, urllib.request, urllib.error
from http.server import ThreadingHTTPServer
from pathlib import Path
from szl_ouroboros.runtime_observatory import BASE, DRIFT, REF, verdict, payload, digest
import importlib.util
DEMO = Path(__file__).resolve().parents[1] / "examples" / "runtime_observatory" / "serve.py"
spec = importlib.util.spec_from_file_location("runtime_observatory_demo", DEMO)
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)
Handler = demo.Handler

class Contract(unittest.TestCase):
    def test_controls(self):
        cases=[
          ({}, "OBSERVED_DIFFERENCE"),
          ({"composition":DRIFT}, "COMPOSITION_DRIFT"),
          ({"fresh":False}, "UNKNOWN"),
          ({"declared_label":"Reported"},"UNKNOWN"),
          ({"declared_label":"Unavailable"},"UNKNOWN"),
          ({"declared_label":"Synthetic"},"UNKNOWN"),
          ({"unit":"GB"},"UNKNOWN"),
          ({"same_subject":False},"INCOMPARABLE"),
          ({"same_window":False},"INCOMPARABLE"),
          ({"resource_claim":"allocated"},"UNKNOWN_ALLOCATION"),
          ({"resource_claim":"allocated","allocation_label":"Reported"},"UNKNOWN_ALLOCATION"),
          ({"after":BASE["before"]},"NO_CHANGE"),
          ({"after":float("nan")},"UNKNOWN"),
          ({"after":True},"UNKNOWN"),
          ({"unrecognized":True},"UNKNOWN"),
          ({"declared_label":[]},"UNKNOWN"),
          ({"composition":"invalid"},"UNKNOWN"),
          ({"before":10**10000},"UNKNOWN"),
        ]
        for patch,want in cases:
            with self.subTest(fields=tuple(patch)):
                self.assertEqual(verdict({**BASE,**patch})[0],want)
        self.assertNotEqual(DRIFT,REF)
    def test_payload(self):
        p=payload()
        self.assertEqual(p["mode"],"SYNTHETIC")
        self.assertFalse(p["production_authority"])
        self.assertEqual(sum(p["counts"].values()),len(p["observations"]))
        self.assertTrue(all(x["evidence_label"]=="Synthetic" for x in p["observations"]))
        self.assertEqual(len({x["id"] for x in p["observations"]}),len(p["observations"]))
        self.assertEqual(p["receipt_sha256"],digest({k:v for k,v in p.items() if k!="receipt_sha256"}))
        self.assertEqual(payload(),p)
    def test_http(self):
        with ThreadingHTTPServer(("127.0.0.1",0),Handler) as s:
            t=threading.Thread(target=s.serve_forever,daemon=True);t.start()
            url=f"http://127.0.0.1:{s.server_port}"
            try:
                with urllib.request.urlopen(url+"/api/observations",timeout=3) as r:
                    self.assertEqual(json.load(r),payload())
                    self.assertEqual(r.headers["Cache-Control"],"no-store")
                with urllib.request.urlopen(url+"/",timeout=3) as r:
                    text=r.read().decode()
                    self.assertEqual(text,DEMO.with_name("index.html").read_text())
                    self.assertIn("/api/observations",text)
                for route,method,status in [("/unknown","GET",404),("/api/observations","POST",405),("/api/observations","DELETE",405)]:
                    with self.subTest(route=route,method=method):
                        with self.assertRaises(urllib.error.HTTPError) as err:
                            urllib.request.urlopen(urllib.request.Request(url+route,method=method),timeout=3)
                        self.assertEqual(err.exception.code,status)
            finally:
                s.shutdown();t.join()
if __name__=="__main__":
    unittest.main()
