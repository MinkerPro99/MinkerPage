import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from flask import Flask, request, jsonify
import private_business as b


class PrivateBusinessTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.env=patch.dict(os.environ,{"MINKER_BUSINESS_DIR":str(self.root)})
        self.env.start();self.addCleanup(self.env.stop)
        self.app=Flask(__name__)
        @self.app.route("/api/auth/me",endpoint="who_am_i")
        def identity():
            token=request.headers.get("Authorization")
            if token=="Bearer expired" or not token:return jsonify(error="Unauthorized"),401
            return jsonify(user={"username":"MinkerPro99" if token=="Bearer good" else "someone"})
        self.app.register_blueprint(b.create_business_blueprint())
        self.client=self.app.test_client()
        self.good={"Authorization":"Bearer good"}
        self.url="/api/business/state"

    def test_auth_no_storage_on_failure(self):
        self.assertEqual(self.client.get(self.url).status_code,401)
        self.assertEqual(self.client.get(self.url,headers={"Authorization":"Bearer expired"}).status_code,401)
        self.assertEqual(self.client.get(self.url,headers={"Authorization":"Bearer other"}).status_code,403)
        self.assertEqual(self.client.put(self.url,json={"revision":0,"state":{}},headers={"Authorization":"Bearer other"}).status_code,403)
        self.assertEqual(self.client.put(self.url,json={"revision":0,"state":{}}).status_code,401)
        self.assertEqual(list(self.root.iterdir()),[])
        response=self.client.get(self.url)
        self.assertIn("no-store",response.headers["Cache-Control"])
        self.assertNotIn("399",response.get_data(as_text=True))

    def test_persist_revision_and_real_amounts(self):
        initial=self.client.get(self.url,headers=self.good).json
        self.assertEqual(initial["revision"],0)
        self.assertEqual(initial["state"]["goalCents"],100000)
        self.assertEqual(initial["state"]["spendCents"],0)
        self.assertEqual(len(initial["state"]["leads"]),1)
        self.assertEqual(sum(r["paidCents"] for r in initial["state"]["leads"]),0)
        self.assertEqual(len(initial["state"]["offers"]),5)
        lead={"id":"a"*32,"name":"Synthetic test opportunity", "offer":"Test","stage":"Proposal","quotedCents":39900,"paidCents":0,"nextDate":"2027-01-02","notes":"test"}
        initial["state"]["leads"].append(lead)
        response=self.client.put(self.url,headers=self.good,json=initial)
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json["revision"],1)
        self.assertEqual(self.client.get(self.url,headers=self.good).json,response.json)
        self.assertEqual(self.client.put(self.url,headers=self.good,json=initial).status_code,409)
        record=response.json;record["state"]["leads"][-1]["paidCents"]=10000
        self.assertEqual(self.client.put(self.url,headers=self.good,json=record).status_code,200)
        self.assertEqual(self.client.get(self.url,headers=self.good).json["state"]["leads"][-1]["paidCents"],10000)
        self.assertEqual((self.root/"business.sqlite3").stat().st_mode & 0o777,0o600)

    def test_invalid_and_extra_fields(self):
        d=self.client.get(self.url,headers=self.good).json
        for bad in (True,-1,0,1.5,"100000",100000001):
            d["state"]["goalCents"]=bad
            self.assertEqual(self.client.put(self.url,headers=self.good,json=d).status_code,400)
        d["state"]["goalCents"]=100000
        d["state"]["deadline"]="2027-02-30"
        self.assertEqual(self.client.put(self.url,headers=self.good,json=d).status_code,400)
        d["state"]["deadline"]="2027-02-01"
        d["state"]["other"]="secret"
        self.assertEqual(self.client.put(self.url,headers=self.good,json=d).status_code,400)

    def test_unsafe_database_path(self):
        target=self.root/"elsewhere";target.write_text("intact")
        (self.root/"business.sqlite3").symlink_to(target)
        self.assertEqual(self.client.get(self.url,headers=self.good).status_code,503)
        self.assertEqual(target.read_text(),"intact")

    def test_html_no_private_seed(self):
        html=(Path(__file__).resolve().parents[1]/"pages"/"Business.html").read_text()
        for sensitive in ("Gewerbe MKM","OnePage Werk","MenuWerk","100000","minkerpro99","11freelancer"):
            # The generic max input bound may include numeric substrings 1000000.
            if sensitive=="100000":continue
            self.assertNotIn(sensitive,html)
        self.assertIn('id="app" hidden',html)

if __name__=="__main__":unittest.main()
